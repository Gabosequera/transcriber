"""El flujo «Preparar episodio»: qué falta, reanudar, fallar, cancelar y repetir solo lo que cambió."""
import copy
import json
import queue
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import episode_flow as flow
import episode_flow_ui
from agent_process import LoginRequired
from editorial_io import read_json

STEPS = list(flow.STEPS)
WORK = ("import", "transcript", "pauses", "proposal", "cameras")  # Los pasos que lanzan un trabajo.


def pista(name, offset=0.0):
    return {"idx": 0, "source_path": f"/medios/{name}", "source_index": 0, "offset": offset, "scale": 1.0}


class Root:
    """El reloj de Tk, a mano."""

    def __init__(self):
        self.calls, self.last, self.reported = {}, 0, []

    def after(self, _ms, action):
        self.last += 1
        self.calls[self.last] = action
        return self.last

    def after_cancel(self, key):
        self.calls.pop(key, None)

    def _root(self):
        return self

    winfo_toplevel = _root

    def report_callback_exception(self, *error):
        self.reported.append(error)


class Angles:
    def __init__(self, workspace):
        self.w, self.doc, self.voices = workspace, None, [{"id": "A"}, {"id": "B"}]

    @property
    def available(self):
        return self.w.layers.store is not None and len(self.w.pictures) > 1

    @property
    def cameras(self):
        return self.w.info["videos"]

    def ensure(self):
        return {"cameras": [[] for _ in self.cameras], "pace": "balanced"}

    def change(self, _label, document):
        self.doc = document


class Workspace:
    """Lo que el flujo usa de la app. Los trabajos quedan en `task` hasta que `turn` los ejecuta."""

    def __init__(self, folder):
        self.f, self.events, self.listeners = Root(), queue.Queue(), {}
        self.cancel, self.processing, self.task, self.worker = threading.Event(), False, None, None
        self.fail, self.calls, self.finished, self.log = {}, [], [], []
        self.sure, self.sound, self.pictures = True, ["a.wav", "b.wav"], ["c.mov", "d.mov"]
        self.chosen, self.model, self.transcripts = [0, 1], "large-v3-turbo", 0
        self.info = self.fingerprint = self.trims = None
        self.drafts, self.work = [], []
        label = types.SimpleNamespace(configure=lambda **k: None, cget=lambda _k: "No se pudo empezar.")
        self.pipeline_title = label
        self.editor = types.SimpleNamespace(status=self.log.append, lbl_status=label)
        self.timing = types.SimpleNamespace(busy=lambda: self.processing)
        self.projects = types.SimpleNamespace(current=types.SimpleNamespace(root=Path(folder)), pending=None,
                                              keep=mock.Mock())
        self.activity = types.SimpleNamespace(request_cancel=lambda: self.cancel.set())
        self.mics = types.SimpleNamespace(embeddings=True)
        self.sources = types.SimpleNamespace(import_episode=self.import_episode, on_ready=None,
                                             cameras=types.SimpleNamespace(available=False, show=mock.Mock()))
        self.layers = types.SimpleNamespace(store=None)
        self.voices = types.SimpleNamespace(master=None)
        self.review_list = types.SimpleNamespace(count=7, refresh=lambda: self.calls.append("review"), open=mock.Mock())
        self.angles = Angles(self)
        self.codex = types.SimpleNamespace(
            win=None, store=None, busy=False, signed_out=set(), propose=self.propose, recheck=self.recheck,
            catalogs={"codex": {"modelo-a": ["Auto", "high"], "modelo-b": ["high"]}},
            ready=lambda: self.layers.store is not None and self.trims is not None,
            archive=lambda: types.SimpleNamespace(list_recent=lambda: self.drafts),
            review=types.SimpleNamespace(pending=False, current=None))

    def _append_log(self, text):
        self.log.append(text)

    # ---- lo que hace la app ----
    def media(self, moved=0.0, **program):
        paths = [*self.sound, *self.pictures]
        rows = ([{"kind": "audio", "path": f"/medios/{n}", "stream": 0, "offset": moved} for n in self.sound]
                + [{"kind": "video", "path": f"/medios/{n}", "stream": 0} for n in self.pictures])
        self.info = {
            "path": "/proyecto/Secuencia.tseq", "videos": [{"parts": [{"path": f"/medios/{n}"}]} for n in self.pictures],
            "pistas": [pista(n, moved) for n in self.sound], "sequence": {"tracks": rows, **program},
            "_sources": {f"/medios/{n}": ({}, {"size": len(n), "hash_muestreado": n, "inventario_sha256": n})
                         for n in paths}}

    def transcribed(self):
        self.transcripts += 1
        master = {"media": {"duration": 3600.0}, "tracks": {str(i): {"stream_index": i} for i in self.chosen},
                  "said": self.transcripts}
        self.layers.store = types.SimpleNamespace(master=master, root=self.projects.current.root / "editorial")
        self.voices.master, self.trims = master, {"cuts": [], "target_seconds": None}
        self.sources.cameras.available = True

    def session(self, *, empty=False, **program):
        """Otra sesión del proyecto, sin transcripción ni borradores, como al quitar un micro y volver a ponerlo."""
        before = self.layers.store, self.voices.master, self.trims, self.drafts, self.angles.doc, self.info
        self.layers.store = self.trims = self.angles.doc = self.info = None
        self.drafts, self.sources.cameras.available, self.codex.review.pending = [], False, False
        self.work, self.voices.master = [], {}  # El contexto del medio, sin nada dicho.
        if not empty:
            self.media(**program)
        return before

    def back(self, before):
        self.layers.store, self.voices.master, self.trims, self.drafts, self.angles.doc, self.info = before
        self.sources.cameras.available = True

    def _master_path(self):
        return self.projects.current.root / "editorial/m.json" if self.layers.store else None

    def _session_dir(self):
        return "sesión"

    def _selected_tracks(self):
        return [{"stream_index": i, "focus": True, "sample": None, "protected": []} for i in self.chosen]

    def _run_options(self):
        return {"model": self.model}

    # ---- trabajos ----
    def _background(self, work, *, label):
        assert not self.processing and self.task is None, "Se lanzó un trabajo con otro en marcha"
        self.cancel, self.processing = threading.Event(), True

        def guarded():
            try:
                work()
            except Exception as error:
                self.events.put({"tipo": "ui_error", "error": str(error)})
        self.task = guarded

    def _background_done(self):
        self.processing = False

    def _problem(self, step):
        if self.cancel.is_set():
            raise InterruptedError("Cancelado")
        if step in self.fail:
            raise ValueError(self.fail[step])

    def import_episode(self, files=()):
        def work():
            self.calls.append("import" if files else "sync")
            self.imported = [Path(f).name for f in files]
            self._problem("import")
            self.events.put({"tipo": "imported"})
        self._background(work, label="media")
        return True

    def process(self):
        def work():
            self.calls.append("transcript")
            self.work.append("extract_A")
            for step in ("extract_A", "focus", "whisper_A", "master"):
                self.events.put({"tipo": "step", "step": step, "label": step, "status": "running"})
            self._problem("transcript")
            self.events.put({"tipo": "ui_done"})
        self._background(work, label="pipeline")

    def _ask(self, name, done, draft):
        def work():
            self.calls.append(name)
            try:
                self._problem("proposal")
                answer = draft, None
            except (ValueError, InterruptedError) as error:
                answer = None, str(error)
            self.events.put({"tipo": "answer", "done": done, "answer": answer})
        self._background(work, label="codex")
        self.codex.busy = True

    def propose(self, options, *, agent, model, effort, pauses=None, on_done):
        self.asked = dict(options, agent=agent, model=model, effort=effort, measured=pauses)
        self._ask("proposal", on_done, {"status": "approved", "note": "Sin avisos."})

    def recheck(self, draft, on_done):
        self._ask("recheck", on_done, dict(draft, status="approved"))

    # ---- el bucle ----
    def turn(self):
        if self.task:
            task, self.task = self.task, None
            task()
        while not self.events.empty():
            event = self.events.get()
            kind = event["tipo"]
            if kind.startswith("flow:"):
                if kind == "flow:finished":
                    self.finished.append(event)
                self.listeners["flow"](event)
            elif kind == "imported":
                self.processing = False
                self.media(program=3600.0)
                self.sources.on_ready({"operation": "episode", "sync": [], "ignored": ["notas.txt"], "cameras": [],
                                       "voices": [], "outsiders": [{"path": "/x", "label": "otro.mov", "reason": "r"}]})
            elif kind == "answer":
                self.codex.busy = self.processing = False
                draft = event["answer"][0]
                if draft:
                    self.codex.review.pending, self.codex.review.current = True, draft
                    self.drafts.append(draft)
                event["done"](*event["answer"])
            else:
                if kind in ("ui_done", "ui_error"):
                    self.processing = False
                self.flow.observe(event)
                if kind == "ui_done":
                    self.transcribed()
                    self.flow.observe({"tipo": "trims_loaded"})
        calls, self.f.calls = self.f.calls, {}
        for action in calls.values():
            action()

    def run(self, until=lambda: False, limit=200):
        for _ in range(limit):
            if until() or not self.flow.running and self.task is None and self.events.empty():
                return
            self.turn()
        raise AssertionError(f"El flujo no termina: {self.flow.snapshot()}")


class LogicTests(unittest.TestCase):
    def test_only_what_changed_is_repeated_and_earlier_work_is_recognised(self):
        doc = flow.begin(flow.new("lively"))
        facts = {step: flow.Fact("k1") for step in STEPS} | {"review": flow.Fact()}
        self.assertEqual(flow.following(doc, facts.get), "import")
        for step in STEPS[:-1]:
            self.assertEqual(flow.following(doc, facts.get), step)
            flow.start(doc, step)
            flow.close(doc, step, "done", key="k1")
        self.assertEqual(flow.following(doc, facts.get), "review")
        facts["transcript"] = flow.Fact("k2", found=True)  # Hay una transcripción, pero de otras voces.
        self.assertEqual(flow.following(doc, facts.get), "transcript")
        flow.start(doc, "transcript")
        flow.close(doc, "transcript", "failed", message="Sin espacio")
        self.assertEqual(flow.following(flow.begin(doc), facts.get), "transcript")
        # Lo hecho a mano antes de este flujo cuenta, y lo que no hace falta se anota.
        doc = flow.begin(flow.new())
        facts.update(cameras=flow.Fact(skip="Una sola cámara"),
                     **{s: flow.Fact("k2", found=True) for s in STEPS[:-2]})
        self.assertEqual(flow.following(doc, facts.get), "review")
        self.assertEqual(doc["steps"]["cameras"]["state"], "skipped")

    def test_another_session_without_the_results_asks_for_them_again(self):
        doc = flow.begin(flow.new())
        for step in STEPS:
            flow.close(doc, step, "done", key=None if step == "review" else "k")
        ended = doc["finished_at"]
        facts = {step: flow.Fact("k") for step in STEPS} | {"transcript": flow.Fact("k", gone=True)}
        self.assertTrue(flow.compare(doc, facts.get))
        self.assertEqual((flow.missing(doc), doc["finished_at"], flow.following(doc, facts.get)),
                         ("transcript", None, "transcript"))
        self.assertFalse(flow.compare(doc, facts.get))
        facts["transcript"] = flow.Fact("k")  # La versión que sí la tenía.
        self.assertTrue(flow.compare(doc, facts.get))
        self.assertEqual((flow.missing(doc), doc["finished_at"]), ("review", ended))

    def test_saved_state_survives_a_crash_and_a_damaged_file_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "AI" / flow.FILE
            self.assertIsNone(flow.load(path))
            doc = flow.begin(flow.new(), ["/medios/a.wav"], {"target_seconds": 1800})
            flow.start(doc, "import")
            flow.save(path, doc)
            back = flow.load(path)
            self.assertEqual((back["steps"]["import"]["state"], back["error"]["step"]), ("cancelled", "import"))
            self.assertEqual(back["files"], ["/medios/a.wav"])
            for damage in ('{"schema": "episode-flow/1"}', '{"schema": "otro"}', "[]", "{"):
                path.write_text(damage)
                with self.assertRaises(ValueError):
                    flow.load(path)
        for bad in ({"pace": "rápido"}, {"ai": "sí"}, {"target_seconds": -1}, {"idioma": "es"}):
            with self.assertRaises(ValueError):
                flow.options(bad)

    def test_keys_ignore_paths_and_clocks(self):
        fp = {"size": 1}
        voice = {"focus": True, "sample": [12.0, 16.0], "protected": [[20.0, 21.0]]}
        moved = {"focus": True, "sample": [15.0, 19.0], "protected": [[23.0, 24.0]]}
        self.assertEqual(flow.voices_key([(fp, 0, 0.0, 1.0, voice)], True), flow.voices_key([(fp, 0, 3.0, 1.0, moved)], True))
        self.assertNotEqual(flow.voices_key([(fp, 0, 0.0, 1.0, voice)], True),
                            flow.voices_key([(fp, 0, 0.0, 1.0, dict(voice, focus=False))], True))
        self.assertEqual(flow.media_key([1, 2]), flow.media_key([2, 1]))
        self.assertEqual((flow.target(3600.0), flow.target(3600.0, None, 1500), flow.target(50.0)), (2160.0, 1500, 30.0))
        self.assertEqual(flow.choice({"a": ["Auto", "high"]}, None, None), ("a", "Auto"))
        with self.assertRaisesRegex(ValueError, "ya no ofrece"):
            flow.choice({"a": ["high"]}, "b", "high")


class FlowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.files = [str(self.root / n) for n in ("a.wav", "b.wav", "c.mov", "d.mov")]
        for file in self.files:
            Path(file).write_bytes(b"x")
        self.saved, self.windows, self.prefs = {}, [], {}
        window = types.SimpleNamespace

        def question(_parent, _info, _voices, guess, on_answer):
            self.windows.append(window(guess=guess, answer=on_answer, destroy=mock.Mock(), lift=mock.Mock()))
            return self.windows[-1]

        def measure(master, _audio, *, pace, **_k):
            self.w.calls.append("pauses")
            self.w._problem("pauses")
            return {"pace": pace, "speech": master["said"], "pauses": [1, 2]}

        def deduce(*_a, **_k):
            self.w.calls.append("cameras")
            self.w._problem("cameras")
            return {"cameras": [["A"], ["B"]], "sure": self.w.sure, "why": "Se mueven al hablar.", "evidence": []}

        def load(_path, master):
            found = self.saved.get("pauses")
            return found if found and found["speech"] == master["said"] else None

        for target, value in {
            "episode_flow_ui.Strip": mock.Mock(), "episode_flow_ui.app_paths.STATE_DIR": self.root / "estado",
            "pause_analysis.load": load, "pause_analysis.measure": measure,
            "pause_analysis.save": lambda _p, analysis: self.saved.update(pauses=analysis),
            "pause_analysis.retime": lambda analysis, pace: dict(analysis, pace=pace),
            "pause_analysis.fingerprint": lambda master: f"dicho {master['said']}",
            "codex_podcast.speech": lambda master: f"dicho {master['said']}",
            "editorial_pipeline.completed_work": lambda _session: self.w.work,
            "camera_people.deduce": deduce, "camera_people_ui.CameraQuestion": question,
            "codex_ui.settings": lambda _s: Path("no"), "codex_ui.chat_origin": lambda _s: "origen",
            "codex_ui.load": lambda _p, _d: self.prefs,
        }.items():
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.w = self.open(Workspace(self.root / "proyecto"))

    def open(self, w):
        """Abrir el proyecto: un flujo nuevo que lee lo guardado."""
        (w.projects.current.root / "AI").mkdir(parents=True, exist_ok=True)
        w.flow = episode_flow_ui.Flow(w)
        w.flow.load()
        return w

    def reopen(self):
        self.w.f.calls, self.w.events, self.w.finished, self.w.calls = {}, queue.Queue(), [], []
        self.w.task, self.w.processing, self.w.codex.busy = None, False, False
        return self.open(self.w).flow

    def doc(self):
        return read_json(self.w.projects.current.root / "AI" / flow.FILE)

    def states(self):
        return {k: v["state"] for k, v in self.doc()["steps"].items()}

    def check_clean(self):
        self.assertEqual(self.w.f.reported, [])

    def test_from_the_files_to_the_review(self):
        w = self.w
        with self.assertRaisesRegex(ValueError, "Elige los micros"):
            w.flow.start()
        with self.assertRaisesRegex(ValueError, "No se encuentra"):
            w.flow.start(["/no/existe.wav"])
        self.prefs.update(model="modelo-b", effort="high", target_seconds=1800)
        w.flow.start(self.files)
        json.dumps(w.flow.snapshot())
        with self.assertRaisesRegex(ValueError, "ya se está"):
            w.flow.start()
        w.run()
        self.assertEqual(w.calls, ["import", "transcript", "pauses", "proposal", "cameras", "review"])
        self.assertEqual([e["step"] for e in w.finished], STEPS)
        self.assertEqual({e["state"] for e in w.finished}, {"done"})
        self.assertEqual(len({e["id"] for e in w.finished}), len(STEPS))
        self.assertEqual({k: w.asked[k] for k in ("agent", "model", "effort", "pauses", "target_seconds")},
                         {"agent": "codex", "model": "modelo-b", "effort": "high", "pauses": "balanced",
                          "target_seconds": 1800})
        self.assertEqual(w.asked["measured"], self.saved["pauses"])
        self.assertEqual((w.angles.doc["cameras"], w.angles.doc["active"]), ([["A"], ["B"]], True))
        self.assertEqual(w.trims["cuts"], [])
        self.assertEqual(self.doc()["import"]["ignored"], ["notas.txt"])
        found = w.flow.snapshot()
        self.assertEqual((found["state"], found["pending"]["review"], len(found["outsiders"])), ("done", 7, 1))
        self.assertIn("7 cosas", w.flow.message()[0])
        json.dumps(found)
        w.flow.show_outsiders()
        self.assertEqual(w.sources.cameras.show.call_args[0][0]["operation"], "episode")
        self.check_clean()

    def test_each_step_can_fail_and_be_retried_without_losing_the_others(self):
        for step in WORK:
            with self.subTest(step):
                self.setUp()
                w = self.w
                w.fail[step] = "Falta espacio en el disco."
                w.flow.start(self.files)
                w.run()
                before = list(w.calls)
                self.assertEqual(before[-1], step)
                self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("failed", step))
                self.assertIn("Falta espacio", w.flow.message()[0])
                self.assertEqual([e["state"] for e in w.finished if e["step"] == step], ["failed"])
                w.fail.clear()
                w.flow.retry()
                w.run()
                self.assertEqual(w.flow.state["state"], "done")
                again = w.calls[len(before):]
                self.assertEqual(again[0], step)
                self.assertFalse(set(before[:-1]) & set(again))
                with self.assertRaisesRegex(ValueError, "ningún paso"):
                    w.flow.retry()
                self.check_clean()

    def test_cancel_and_resume_from_each_step_also_after_closing_the_app(self):
        for step in WORK:
            for closing in (False, True):
                with self.subTest(step=step, closing=closing):
                    self.setUp()
                    w = self.w
                    w.flow.start(self.files)
                    w.run(until=lambda s=step: w.task is not None and w.flow.state["steps"][
                        "voices" if s == "transcript" else s] == "running")
                    if closing:
                        w.flow.close()
                        self.assertFalse(w.flow.running)
                    else:
                        w.flow.cancel()
                        self.assertTrue(w.flow.stopping)
                        w.run()
                        self.assertEqual(w.finished[-1]["state"], "cancelled")
                    self.assertEqual(self.doc()["error"]["state"], "cancelled")
                    done = [s for s, state in self.states().items() if state == "done"]
                    resumed = self.reopen()
                    self.assertFalse(resumed.running)
                    self.assertIn("Detenido", resumed.message()[0])
                    resumed.resume()
                    w.run()
                    self.assertEqual(resumed.state["state"], "done")
                    self.assertFalse(set(done) & {e["step"] for e in w.finished})
                    self.assertEqual(w.calls[0], step)
                    self.check_clean()

    def test_a_result_that_arrives_after_cancelling_is_kept_and_nothing_else_starts(self):
        w = self.w
        w.flow.start(self.files)
        w.task, task = None, w.task
        task()  # El trabajo ya había terminado bien cuando se pulsó Cancelar.
        w.flow.cancel()
        w.run()
        self.assertEqual(w.flow.state["state"], "cancelled")
        self.assertEqual((self.states()["import"], self.states()["sync"], w.calls), ("done", "done", ["import"]))

    def test_a_second_run_only_repeats_what_changed(self):
        w = self.w
        w.flow.start(self.files)
        w.run()

        def again():
            w.calls.clear()
            w.flow.start()
            w.run()
            self.assertEqual(w.flow.state["state"], "done")
            return w.calls

        self.assertEqual(again(), ["review"])
        w.media(moved=2.0)  # Un micro ajustado a mano no obliga a transcribir.
        self.assertEqual(again(), ["review"])
        w.model = "large-v3"
        w.codex.review.pending = False
        self.assertEqual(again(), ["transcript", "pauses", "proposal", "review"])
        w.pictures.append("e.mov")
        w.media()
        self.assertEqual(again(), ["review"])  # Las cámaras ya estaban decididas.

    def test_an_episode_transcribed_by_hand_goes_on_from_the_pauses(self):
        w = self.w
        w.media()
        w.transcribed()
        w.pictures[1:] = []
        w.media()
        w.flow.start()
        w.run()
        self.assertEqual(w.calls, ["pauses", "proposal", "review"])
        self.assertEqual(self.states()["cameras"], "skipped")
        self.assertEqual([e["step"] for e in w.finished], ["pauses", "proposal", "review"])

    def test_a_session_without_the_transcript_is_noticed_and_done_again(self):
        w = self.w
        w.flow.start(self.files)
        w.run()
        # Quitar un micro y volver a ponerlo: las mismas voces en una sesión sin transcripción ni propuesta.
        cameras, whole = w.angles.doc, w.session(program=3600.0)
        w.angles.doc = cameras
        w.sources.on_ready({})
        self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("pending", "voices"))
        self.assertIn("Falta «Voces»", w.flow.message()[0])
        # Recuperar la versión completa no obliga a repetir nada.
        blank = w.info
        w.back(whole)
        w.flow.observe({"tipo": "trims_loaded"})
        self.assertEqual(w.flow.state["state"], "done")
        w.session(program=3600.0)
        w.info, w.angles.doc, w.transcripts = blank, cameras, 0  # Se dirá lo mismo.
        w.sources.on_ready({})
        # Reabrir después de que falle esa segunda transcripción no confunde al flujo ni borra el motivo.
        w.fail["transcript"] = "Falta memoria."
        w.flow.resume()
        w.run()
        w.fail.clear()
        self.reopen()
        w.sources.on_ready({})
        self.assertIn("«Transcribir» no ha terminado · Falta memoria", w.flow.message()[0])
        self.check_clean()
        w.flow.retry()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls), ("done", ["transcript", "proposal", "review"]))
        # Una versión anterior a la sincronía, y otra vacía.
        w.session()
        w.transcripts = 0
        w.calls.clear()
        w.flow.start()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[:2]), ("done", ["sync", "transcript"]))
        self.assertIn("cameras", w.calls)
        w.session(empty=True)
        w.flow.look()
        self.assertIn("Falta «Importar»", w.flow.message()[0])
        w.projects.ready = lambda: True
        with mock.patch("episode_flow_ui.filedialog.askopenfilenames", return_value=self.files) as asked:
            w.flow.go_on()
        asked.assert_called_once()
        w.run()
        self.assertEqual(w.flow.state["state"], "done")
        self.check_clean()

    def test_a_result_that_never_appears_stops_instead_of_repeating_forever(self):
        w, done = self.w, self.w.transcribed

        def incomplete():
            done()
            del w.layers.store.master["tracks"]["1"]

        w.transcribed = incomplete
        w.flow.start(self.files)
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls), ("failed", ["import", "transcript"]))
        self.assertIn("Su resultado no aparece", w.flow.message()[0])

    def test_cameras_assigned_by_hand_win(self):
        w, by_hand = self.w, {"cameras": [["A", "B"], ["B"]], "active": True}
        w.flow.start(self.files)
        w.run(until=lambda: w.flow.state["steps"]["cameras"] == "running" and w.task)
        w.angles.change("a mano", by_hand)
        w.run()
        self.assertEqual((w.angles.doc, w.flow.state["state"]), (by_hand, "done"))
        # Lo mismo después de dejar la pregunta para más tarde.
        self.setUp()
        w = self.w
        w.sure = False
        w.flow.start(self.files)
        w.run()
        self.windows[0].answer(None)
        w.angles.change("a mano", by_hand)
        self.assertFalse(w.flow.snapshot()["pending"]["cameras"])
        self.assertNotIn("Falta decir", w.flow.message()[0])
        w.turn()  # El repaso de cada segundo.
        w.turn()
        self.assertEqual((w.finished[-1]["step"], w.finished[-1]["state"]), ("cameras", "done"))
        self.assertEqual((self.states()["cameras"], self.doc()["question"]), ("done", None))
        with self.assertRaisesRegex(ValueError, "ninguna pregunta"):
            w.flow.ask()
        self.assertEqual(w.angles.doc, by_hand)
        self.check_clean()

    def test_the_cameras_are_asked_once_and_the_answer_can_wait(self):
        w = self.w
        w.sure = False
        w.flow.start(self.files)
        w.run()
        self.assertEqual(len(self.windows), 1)
        self.assertEqual(w.flow.state["state"], "done")
        self.assertIsNone(w.angles.doc)
        self.windows[0].answer(None)
        self.assertIn("Falta decir quién sale", w.flow.message()[0])
        opened = self.reopen()
        self.assertEqual(len(self.windows), 1)
        self.assertTrue(opened.snapshot()["pending"]["cameras"])
        opened.start()
        w.run()
        self.assertEqual((w.calls, len(self.windows)), (["review"], 1))
        opened.ask()
        for bad in ([["A"]], [["X"], []], [[], []], "A"):
            with self.assertRaises(ValueError):
                opened.answer_cameras(bad)
        self.windows[1].answer([["A"], ["B"]])
        w.turn()
        self.assertEqual((w.angles.doc["cameras"], w.finished[-1]["step"]), ([["A"], ["B"]], "cameras"))
        self.assertFalse(opened.snapshot()["pending"]["cameras"])
        with self.assertRaisesRegex(ValueError, "ninguna pregunta"):
            opened.ask()
        self.check_clean()

    def test_without_an_account_it_waits_and_offers_both_ways_out(self):
        w = self.w
        w.codex.catalogs.clear()
        account = types.SimpleNamespace(login=mock.Mock(), models=mock.Mock(side_effect=LoginRequired("Sin sesión")))

        def settle(until):
            for _ in range(400):
                w.turn()
                if until():
                    return
                threading.Event().wait(0.005)
            raise AssertionError(w.flow.snapshot())

        with mock.patch.dict("ai_agents.TRANSPORTS", codex=account):
            w.flow.start(self.files)
            settle(lambda: not w.flow.running)
            self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("waiting", "proposal"))
            self.assertTrue(w.flow.snapshot()["pending"]["account"])
            self.assertIn("Conecta tu cuenta", w.flow.message()[0])
            self.assertNotIn("proposal", w.calls)
            account.models = mock.Mock(return_value={"modelo-a": ["Auto"]})
            w.flow.connect()
            settle(lambda: not w.flow.running)
        account.login.assert_called_once()
        self.assertEqual((w.flow.state["state"], w.calls.count("proposal")), ("done", 1))

    def test_another_job_while_the_account_answers_is_not_of_the_flow(self):
        def waiting(cancelling):
            self.setUp()
            w = self.w
            w.codex.catalogs.clear()
            w.flow.start(self.files)
            w.run(until=lambda: w.flow.account)
            self.assertFalse(w.processing)
            w._background(lambda: w._problem("export"), label="export:timeline")
            if cancelling:
                w.flow.cancel()
                self.assertFalse(w.cancel.is_set())  # La exportación sigue.
            else:
                w.fail["export"] = "No hay sitio para el XML."
            w.flow.observe({"tipo": "overall", "fraction": 0.5})
            self.assertIsNone(w.flow.fraction)
            job = w.flow.account
            w.turn()
            return w, job

        account = types.SimpleNamespace(login=mock.Mock(), models=lambda: threading.Event().wait(0.2) and {})
        with mock.patch.dict("ai_agents.TRANSPORTS", codex=account):
            w, _job = waiting(True)
            self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("cancelled", "proposal"))
            w, job = waiting(False)
            self.assertTrue(w.flow.running)
            w.flow.event({"tipo": "flow:models", "id": job, "agent": "codex", "catalog": {"modelo-a": ["Auto"]}})
            w.run()
        self.assertEqual((w.flow.state["state"], w.calls.count("proposal")), ("done", 1))

    def test_without_ai_until_someone_asks_for_it(self):
        w = self.w
        w.flow.start(self.files)
        self.assertIn("se envía a Codex", w.flow.message()[0])
        w.flow.skip_ai()
        self.assertNotIn("se envía", w.flow.message()[0])
        w.run()
        w.flow.start()
        w.run()
        self.assertNotIn("proposal", w.calls)
        self.assertTrue(w.flow.without_ai)
        self.assertIn("la transcripción se envía a Codex", w.flow.message()[0])
        w.flow.use_ai()
        self.assertEqual(w.flow.state["step"], "proposal")
        self.assertIn("se envía a Codex", w.flow.message()[0])
        w.flow.cancel()
        w.run()
        self.assertIn("se envía a Codex", w.flow.message()[0])  # «Continuar» la envía.
        w.flow.resume()
        w.run()
        self.assertEqual((w.flow.state["state"], w.flow.without_ai, w.calls.count("proposal")), ("done", False, 2))

    def test_what_is_done_by_hand_in_between_counts(self):
        w = self.w
        w.fail["transcript"] = "Falta memoria."
        w.flow.start(self.files)
        w.run()
        w.fail.clear()
        w.process()  # «Procesar pistas»
        w.turn()
        self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("pending", "pauses"))
        self.assertNotIn("Falta memoria", w.flow.message()[0])
        # Tras cancelar la importación, las pistas añadidas a mano mandan sobre los archivos elegidos antes.
        for go_on in ("start", "resume"):
            with self.subTest(go_on):
                self.setUp()
                w = self.w
                w.flow.start(self.files)
                w.flow.cancel()
                w.run()
                w.sound, w.chosen = ["a.wav"], [0]
                w.media()
                w.sources.on_ready({})
                getattr(w.flow, go_on)()
                w.run()
                self.assertEqual((w.flow.state["state"], w.imported, w.sound), ("done", [], ["a.wav"]))
                self.check_clean()

    def test_a_project_that_cannot_be_saved_fails_without_a_window(self):
        import automatico_ui
        import project_ui

        w = self.w
        projects = project_ui.Projects.__new__(project_ui.Projects)
        projects.w = types.SimpleNamespace(sources=types.SimpleNamespace(loading=False), editor=w.editor)
        projects.current = types.SimpleNamespace(save=mock.Mock(side_effect=OSError("disco lleno")))
        projects.pending, projects.capture = None, dict
        app = types.SimpleNamespace(processing=False, worker=None, projects=projects, _voices_to_process=lambda: [1])
        w.projects.keep = projects.keep
        with mock.patch("project_ui.messagebox.showerror") as shown:
            with self.assertRaisesRegex(ValueError, "No se pudo guardar"):
                automatico_ui.AutomaticWorkspace.process(app)
            w.flow.start(self.files)
        shown.assert_not_called()
        self.assertEqual((w.flow.state["state"], w.flow.state["step"], w.calls), ("failed", "import", []))

    def test_going_on_without_ai_at_any_moment(self):
        for moment in ("before", "during", "failed"):
            with self.subTest(moment):
                self.setUp()
                w = self.w
                if moment == "failed":
                    w.fail["proposal"] = "Sin conexión."
                w.flow.start(self.files)
                if moment == "during":
                    w.run(until=lambda: w.codex.busy)
                elif moment == "failed":
                    w.run()
                w.flow.skip_ai()
                w.run()
                self.assertEqual((w.flow.state["state"], self.states()["proposal"]), ("done", "skipped"))
                self.assertFalse(w.codex.review.pending)
                self.assertIn("Sin propuesta", w.flow.message()[0])
                with self.assertRaises(ValueError):
                    w.flow.skip_ai()
                self.check_clean()

    def test_an_unfinished_continuity_review_does_not_ask_for_the_cuts_again(self):
        w = self.w
        w.flow.start(self.files)
        w.run(until=lambda: w.codex.busy)
        draft = {"status": "failed", "note": "Revisión incompleta", "document": {"cuts": []},
                 "turn": {"options": {"pauses": "balanced"}}}
        w.task = lambda: w.events.put({"tipo": "answer", "answer": (draft, None), "done": self.last_done(w)})
        w.run()
        self.assertEqual(w.flow.state["state"], "failed")
        w.flow.retry()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls.count("recheck"), w.calls.count("proposal")), ("done", 1, 0))
        # Sin IA, la franja no niega los cortes que ya hay.
        w.codex.review.current = draft
        w.flow.doc["steps"]["proposal"].update(state="skipped")
        self.assertIn("no ha revisado la continuidad", w.flow.message()[0])
        self.assertNotIn("Sin propuesta", w.flow.message()[0])
        w.codex.review.current = dict(draft, status="pending")
        self.assertFalse(w.flow.without_ai)

    @staticmethod
    def last_done(w):
        job = w.flow.job
        return lambda draft, error: w.flow._guard(w.flow._proposed, job, draft, error)

    def test_changing_the_pace_reuses_the_measure_and_asks_before_another_proposal(self):
        w = self.w
        with self.assertRaisesRegex(ValueError, "Elige un ritmo"):
            w.flow.set_pace("rapidísimo")
        w.flow.set_pace("Ágil")
        w.flow.start(self.files)
        for step in ("proposal", "cameras"):  # Con otro ritmo, la propuesta se pediría dos veces en la misma marcha.
            w.run(until=lambda s=step: w.flow.state["steps"][s] == "running")
            with self.assertRaisesRegex(ValueError, "Espera a que el episodio esté listo"):
                w.flow.set_pace("calm")
        w.run()
        self.assertEqual((w.calls.count("proposal"), w.asked["pauses"], self.saved["pauses"]["pace"]),
                         (1, "lively", "lively"))
        w.calls.clear()
        w.flow.set_pace("calm")
        self.assertEqual((self.saved["pauses"]["pace"], w.calls), ("calm", []))
        self.assertIn("Pide otra propuesta", w.flow.message()[0])
        w.flow.set_pace("lively")
        self.assertEqual(w.flow.state["state"], "done")
        w.flow.set_pace("none")
        w.flow.resume()
        w.run()
        self.assertEqual(w.calls, ["proposal", "review"])
        self.assertNotIn("pauses", w.asked)
        self.assertIsNone(w.asked["measured"])
        w.projects.current = types.SimpleNamespace(root=self.root / "otro")
        w.flow.reset()
        self.assertEqual(self.open(w).flow.pace, "none")

    def test_leaving_the_project_stops_first_and_ignores_what_arrives_late(self):
        w = self.w
        w.flow.start(self.files)
        w.run(until=lambda: "pauses" in w.flow.state["steps"] and w.flow.state["steps"]["pauses"] == "running" and w.task)
        gone, late = mock.Mock(), copy.copy(w.flow.job)
        w.flow.leave(gone)
        gone.assert_not_called()
        w.run()
        for _ in range(3):
            w.turn()
        gone.assert_called_once()
        old = w.projects.current.root / "AI" / flow.FILE
        before = old.read_bytes()
        w.flow.reset()
        w.projects.current = types.SimpleNamespace(root=self.root / "otro")
        w.flow.load()
        w.flow.event({"tipo": "flow:pauses", "id": late, "master": {}, "analysis": {}})
        self.assertIsNone(w.flow.doc)
        self.assertEqual(old.read_bytes(), before)
        again = mock.Mock()
        w.flow.leave(again)  # El flujo terminó mientras se preguntaba.
        again.assert_called_once()
        self.assertIsNone(w.flow.then)

    def test_an_unexpected_error_stops_the_step_and_not_the_app(self):
        w = self.w
        w.process = mock.Mock(side_effect=KeyError("pista"))
        w.flow.start(self.files)
        w.run()
        self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("failed", "voices"))
        self.assertEqual(len(w.f.reported), 1)
        self.assertIn("Error inesperado", w.flow.message()[0])


if __name__ == "__main__":
    unittest.main()
