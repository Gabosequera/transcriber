"""El flujo «Preparar episodio»: qué falta, reanudar, fallar, cancelar y repetir solo lo que cambió."""
import copy
import json
import queue
import random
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
STRIP = episode_flow_ui.Strip
WORK = ("import", "transcript", "pauses", "proposal", "cameras")  # Los pasos que lanzan un trabajo.


def pista(name, offset=0.0):
    return {"idx": 0, "source_path": f"/medios/{name}", "source_index": 0, "offset": offset, "scale": 1.0, "duracion": 60.0}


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
        return copy.deepcopy(self.doc) or {"cameras": [[] for _ in self.cameras], "pace": "balanced"}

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
        self.lost = ()  # Los micros que la sincronía no sabe dónde van.
        self.gone = ""  # Lo que se queda fuera al cambiar el principio.
        self.heard = {}  # {archivo: lo que además se midió de él}
        label = types.SimpleNamespace(configure=lambda **k: None, cget=lambda _k: "No se pudo empezar.")
        self.pipeline_title = label
        self.editor = types.SimpleNamespace(status=self.log.append, lbl_status=label)
        self.timing = types.SimpleNamespace(busy=lambda: self.processing)
        self.projects = types.SimpleNamespace(current=types.SimpleNamespace(root=Path(folder)), pending=None,
                                              keep=mock.Mock())
        self.activity = types.SimpleNamespace(request_cancel=lambda: self.cancel.set(), update_progress=mock.Mock())
        self.mics = types.SimpleNamespace(embeddings=True)
        self.run_button = types.SimpleNamespace(configure=lambda command: setattr(self, "press_process", command))
        self._process_tracks = lambda: self.process()
        self.alone = None  # La pista que marcó «＋ Importar» en un video con otras que nadie ha mirado.
        self.sources = types.SimpleNamespace(import_episode=self.import_episode, on_ready=None, loading=False,
                                             unheard=lambda: self.alone, hear=self.hear, heard=self.mark, loose=self.loose,
                                             cameras=types.SimpleNamespace(available=False, show=mock.Mock()))
        self.layers = types.SimpleNamespace(store=None)
        self.voices = types.SimpleNamespace(master=None)
        self.review_list = types.SimpleNamespace(count=7, refresh=lambda: self.calls.append("review"), open=mock.Mock())
        self.angles = Angles(self)
        self.codex = types.SimpleNamespace(
            win=None, store=None, busy=False, signed_out=set(), propose=self.propose, recheck=self.recheck,
            catalogs={"codex": {"modelo-a": ["Auto", "high"], "modelo-b": ["high"]}},
            ready=lambda: self.layers.store is not None and self.trims is not None,
            archive=lambda: types.SimpleNamespace(
                list_recent=lambda: self.drafts, load=lambda i: next(d for d in self.drafts if d["id"] == i)),
            compatible=lambda draft: draft.get("fits", True),
            review=types.SimpleNamespace(pending=False, current=None, report=None, accept=self.accept))

    def _append_log(self, text):
        self.log.append(text)

    def draft(self, status="approved", **options):
        """Una propuesta de la IA, pedida aquí o en Podcast."""
        found = {"id": f"d{len(self.drafts)}", "status": status, "note": "Sin avisos.", "turn": {"options": options},
                 "document": {"cuts": [{"codex": True}]}}
        self.drafts.insert(0, found)
        self.codex.review.pending, self.codex.review.current = True, found
        return found

    def accept(self):
        review = self.codex.review
        pace, revision = review.current["turn"]["options"].get("pauses"), self.trims.get("revision", 0) + 1
        self.trims = dict(self.trims, cuts=[{"codex": True, "enabled": True, "t_ini": 100.0, "t_fin": 200.0}],
                          revision=revision, **{"pauses": {"pace": pace}} if pace else {})
        review.current["applied"] = {"revision": revision}
        self.hide("accepted")

    def hide(self, status=None):
        """El borrador deja de verse: porque se archiva o porque ya no encaja."""
        draft = self.codex.review.current
        draft.update({"status": status} if status else {"fits": False})
        self.codex.review.pending = False

    def buttons(self):
        """Lo que ofrece la franja, sin lo que siempre está."""
        found = STRIP.visible(types.SimpleNamespace(flow=self.flow))
        return [name for name, on in found.items() if on and name not in ("outsiders", "hide")]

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

    def report(self, names):
        return [{"path": f"/medios/{n}", "label": n, "role": "mic", "status": "unplaced" if n in self.lost else "same",
                 "offset": 0.0, **self.heard.get(n, {})} for n in names]

    def transcribed(self):
        self.transcripts += 1
        master = {"media": {"duration": 3600.0}, "tracks": {str(i): {"stream_index": i} for i in self.chosen},
                  "said": self.transcripts}
        self.layers.store = types.SimpleNamespace(master=master, root=self.projects.current.root / "editorial")
        self.voices.master, self.trims = master, {"cuts": [], "target_seconds": None}
        self.sources.cameras.available = True

    def session(self, *, empty=False, **program):
        """Otra sesión del proyecto, sin transcripción ni borradores, como al quitar un micro y volver a ponerlo."""
        before = (self.layers.store, self.voices.master, self.trims, self.drafts, self.angles.doc, self.info,
                  self.codex.review.pending)
        self.layers.store = self.trims = self.angles.doc = self.info = None
        self.drafts, self.sources.cameras.available, self.codex.review.pending = [], False, False
        self.work, self.voices.master = [], {}  # El contexto del medio, sin nada dicho.
        if not empty:
            self.media(**program)
        return before

    def back(self, before):
        (self.layers.store, self.voices.master, self.trims, self.drafts, self.angles.doc, self.info,
         self.codex.review.pending) = before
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
        if self.sources.cameras.available and not files:  # Ya transcrito, coloca lo que nadie ha colocado.
            return bool(self.loose() or self.flow.adrift) and self.place()

        def work():
            self.calls.append("import" if files else "sync")
            self.imported = [Path(f).name for f in files]
            self._problem("import")
            self.events.put({"tipo": "imported"})
        self._background(work, label="media")
        return True

    def loose(self):
        sequence = self.info["sequence"]
        return len({row["path"] for row in sequence["tracks"]}) > 1 and "program" not in sequence and not any(
            row.get("offset") for row in sequence["tracks"])

    def place(self):
        def work():
            self.calls.append("sync")
            self._problem("sync")
            self.events.put({"tipo": "already_synced", "skipped": [Path(name).stem for name in self.lost]})
        self._background(work, label="sync")
        self.sources.loading = True
        return True

    def hear(self, row):
        self.calls.append("hear")
        self._problem("hear")
        return [0, 1], []

    def mark(self, row, streams, repeats):
        self.alone, self.chosen = None, streams

    def process(self):
        def work():
            self.calls.append("transcript")
            self.work.append("extract_A")
            for step in ("extract_A", "focus", "whisper_A", "master"):
                self.events.put({"tipo": "step", "step": step, "label": step, "status": "running"})
            self._problem("transcript")
            self.events.put({"tipo": "ui_done"})
        self._background(work, label="pipeline")

    def _ask(self, name, done, options):
        def work():
            self.calls.append(name)
            try:
                self._problem("proposal")
                answer = self.draft(**options), None
            except (ValueError, InterruptedError) as error:
                answer = None, str(error)
            self.events.put({"tipo": "answer", "done": done, "answer": answer})
        self._background(work, label="codex")
        self.codex.busy = True

    def propose(self, options, *, agent, model, effort, pauses=None, on_done):
        self.asked = dict(options, agent=agent, model=model, effort=effort, measured=pauses)
        self._ask("proposal", on_done, options)

    def recheck(self, draft, on_done, **chosen):
        self.asked = chosen
        self._ask("recheck", on_done, draft["turn"]["options"])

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
                self.sources.on_ready({"operation": "episode", "sync": self.report(self.sound), "ignored": ["notas.txt"], "cameras": [],
                                       "voices": [], "outsiders": [{"path": "/x", "label": "otro.mov", "reason": "r"}],
                                       "gone": self.gone})
            elif kind == "answer":
                self.codex.busy = self.processing = False
                event["done"](*event["answer"])
            else:
                if kind in ("ui_done", "ui_error", "already_synced"):
                    self.processing = self.sources.loading = False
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
        # Un micro sin sitio sigue contado aunque la transcripción tarde en abrirse.
        flow.start(doc, "sync")
        flow.close(doc, "sync", "waiting", message="No se sabe dónde va «b».")
        flow.compare(doc, dict(facts, transcript=flow.Fact("k", gone=True)).get)
        self.assertEqual((flow.missing(doc), doc["error"]["message"]), ("sync", "No se sabe dónde va «b»."))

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
        self.assertEqual((flow.least(3600.0), flow.least(50.0)), (2160.0, 30.0))
        self.assertEqual(flow.chosen(3600.0, 1200.0, None, 2160.0, 1200.0, 7200, 1500), 1500)  # Las otras son de la app.
        self.assertIsNone(flow.chosen(3600.0, None, None, 2160.0))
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

    def test_what_stayed_out_is_still_told_after_adding_a_forgotten_microphone(self):
        w = self.w
        w.flow.start(self.files)
        w.run()
        roto = copy.deepcopy(w.flow.outsiders)
        lejos = {"path": "/medios/lejos.mov", "label": "lejos.mov", "reason": "r"}
        w.flow.doc["import"]["outsiders"].append(lejos)
        w.flow.doc["import"]["sync"].append({"path": "/medios/lejos.mov", "label": "lejos.mov", "status": "failed"})
        again = {"operation": "episode", "sync": w.report(["a.wav", "b.wav"]), "outsiders": []}

        def told(**more):
            w.flow._note({**again, "before": [{"path": "a.wav"}], **more})
            return w.flow.outsiders, [entry["path"] for entry in w.flow.doc["import"]["sync"]]

        measured = [entry["path"] for entry in again["sync"]]
        self.assertEqual(told(), ([*roto, lejos], [*measured, "/medios/lejos.mov"]))  # Su medida decide el consejo que se lee.
        w.pictures.append("lejos.mov")
        w.media(program=3600.0)
        self.assertEqual(told(), (roto, measured))  # Se trajo a mano.
        self.assertEqual(told(before=[]), ([], measured))  # Se eligió todo otra vez.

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
        w.hide()
        self.assertEqual(again(), ["transcript", "pauses", "proposal", "review"])

    def test_an_episode_transcribed_by_hand_goes_on_from_the_pauses(self):
        w = self.w
        w.media()
        w.transcribed()
        w.pictures[1:] = []
        w.media(moved=2.0)
        w.flow.start()
        w.run()
        self.assertEqual(w.calls, ["pauses", "proposal", "review"])
        self.assertEqual(self.states()["cameras"], "skipped")
        self.assertEqual([e["step"] for e in w.finished], ["pauses", "proposal", "review"])

    def test_an_episode_transcribed_by_hand_without_syncing_is_synced_first(self):
        """«Procesar pistas» no coloca nada: con todo donde cayó, el episodio saldría descuadrado."""
        w = self.w
        w.media()
        w.transcribed()
        w.flow.start()
        w.run()
        self.assertEqual(w.calls[:2], ["sync", "pauses"])  # Sin repetir la transcripción.
        w.calls.clear()
        w.flow.start()
        w.run()
        self.assertNotIn("sync", w.calls)  # Aunque todo siga en 0, ya se ha comparado.
        self.assertEqual(self.states()["sync"], "done")

    def test_the_tracks_of_an_imported_video_are_heard_before_transcribing(self):
        """«＋ Importar» solo marca la primera. Con un archivo, o con todo ya en su sitio, no hay nada que sincronizar."""
        for name, moved in (("un solo archivo", 0.0), ("ya sincronizados", 3.5)):
            with self.subTest(name):
                self.setUp()
                w = self.w
                w.sound, w.pictures, w.chosen = ["obs.mkv", "obs.mkv"], ["c.mov"] if moved else [], [0]
                w.alone = {"path": "/medios/obs.mkv", "stream": 0}
                w.media(moved=moved)
                w.fail["hear"] = "Se desconectó el disco."
                w.flow.start()
                w.run()
                self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("failed", "voices"))
                w.fail.clear()
                w.flow.retry()
                w.run(until=lambda w=w: w.task is not None)
                w.flow.cancel()
                w.run()
                self.assertEqual((w.flow.state["state"], w.chosen, w.transcripts), ("cancelled", [0], 0))
                w.flow.resume()
                w.run()
                self.assertEqual(w.flow.state["state"], "done")
                self.assertEqual([c for c in w.calls if c in ("import", "sync", "hear", "transcript")],
                                 ["hear", "hear", "hear", "transcript"])
                self.assertEqual([t["stream_index"] for t in w.layers.store.master["tracks"].values()], [0, 1])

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
            self.assertEqual(w.buttons(), ["skip", "connect"])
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

    def test_processing_with_files_added_after_the_last_sync_offers_to_sync_them_first(self):
        def stopped(*pictures, here=False):
            """Se detiene al transcribir y llegan dos micros más, donde caen todos. Lo primero puede estar ya importado."""
            self.setUp()
            w = self.w
            w.sound, w.chosen, w.pictures = [], [], list(pictures)
            w.fail["transcript"] = "Falta memoria."
            if here:
                w.media()
            w.flow.start([] if here else self.files[4 - len(pictures):])
            w.run()
            w.fail.clear()
            w.sound, w.chosen = ["a.wav", "b.wav"], [0, 1]
            w.media(program=3600.0)
            w.sources.on_ready({"operation": None})
            return self.open(w)  # Y con la app cerrada entre medias.

        def asked(w, answer=None):
            with mock.patch("project_ui.Question") as question:
                question.return_value.ask.return_value = answer
                w.press_process()
            return question.call_args and question.call_args.args[1:]

        # Una sola cámara no llegó a sincronizarse con nada.
        for pictures, here in ((("c.mov", "d.mov"), False), (("d.mov",), False), (("d.mov",), True)):
            with self.subTest(pictures, here=here):
                w = stopped(*pictures, here=here)
                calls = list(w.calls)
                title, heading, text, answers = asked(w)
                self.assertEqual((title, heading), ("Procesar pistas", "Falta sincronizar 2 archivos"))
                self.assertIn("«a» y «b» llegaron después de la última sincronía y siguen al principio", text)
                self.assertIn("se envía a Codex", text)
                self.assertEqual([label for label, _ in answers], ["Sincronizar antes", "Procesar así"])
                w.run()
                self.assertEqual(w.calls, calls)  # Cancelar no empieza nada.
                asked(w, "sync")
                w.run()
                self.assertEqual((w.flow.state["state"], w.calls[len(calls):][:2]), ("done", ["sync", "transcript"]))
                self.assertEqual(w.flow.late, [])
                w = stopped(*pictures, here=here)
                asked(w, "process")
                self.assertTrue(w.processing)
                w.fail["transcript"] = "Falta memoria."
                w.turn()
                self.assertIsNone(asked(w))  # Ya dijo que están bien.
                w.fail.clear()
                w.turn()
                self.assertEqual((w.calls[-1], w.flow.state["state"]), ("transcript", "pending"))
        # Quien los ha colocado, los ha sincronizado aparte, los ha quitado o no usa este flujo no ve nada.
        for case in ("a mano", "aparte", "ya estaban en su sitio", "quitados", "sin flujo"):
            with self.subTest(case):
                w = stopped("c.mov", "d.mov")
                if case == "a mano":
                    w.media(moved=2.0, program=3600.0)
                elif case == "aparte":
                    w.sources.on_ready({"operation": "sync", "sync": w.report(w.sound)})
                elif case == "ya estaban en su sitio":
                    w.flow.observe({"tipo": "already_synced", "skipped": []})
                elif case == "quitados":
                    w.sound, w.chosen = [], []
                    w.media(program=3600.0)
                else:
                    w.flow.doc = None
                self.assertIsNone(asked(w))
                self.assertTrue(w.processing)
        w = stopped("c.mov", "d.mov")  # Añadir y sincronizar otra cámara no dice nada de los micros.
        w.pictures.append("e.mov")
        w.media(program=3600.0)
        w.sources.on_ready({"operation": "cameras", "sync": w.report(["e.mov"])})
        self.assertEqual(w.flow.late, ["a", "b"])
        self.assertEqual([Path(path).name for path in w.flow.arrived], w.sound)
        w.sources.cameras.available = True  # Con transcripción, lo que se añade se sincroniza solo.
        self.assertEqual(w.flow.late, [])
        w.sources.cameras.available = False
        w.sound, w.pictures = ["a.wav"], []
        w.media(program=3600.0)
        self.assertEqual(w.flow.late, [])  # Uno solo no tiene con qué compararse.
        # «Sincronizar» no mueve los micros de un episodio preparado: el que no iba en 0 sigue sin sitio.
        for event in ({"tipo": "already_synced", "skipped": ["b"]}, None):
            with self.subTest(event):
                w = stopped("c.mov", "d.mov")
                if event:
                    w.flow.observe(event)
                else:
                    w.sources.on_ready({"operation": "sync", "sync": w.report(["a.wav", "c.mov"]), "skipped": ["b"]})
                self.assertEqual((w.flow.late, asked(w)[1]), (["b"], "Falta sincronizar 1 archivo"))

    def test_processing_microphones_nobody_has_synced_asks_first(self):
        """Una vez transcritas donde no van, las voces solo se arreglan transcribiendo otra vez."""
        def asked(w, answer=None):
            with mock.patch("project_ui.Question") as question:
                question.return_value.ask.return_value = answer
                w.press_process()
            return question.call_args and question.call_args.args[1:]

        w = self.w
        w.media()
        w.info["pistas"][1]["duracion"] = 48.0
        title, heading, text, answers = asked(w)  # Sin haber usado nunca «Preparar episodio».
        self.assertEqual((title, heading), ("Procesar pistas", "Falta sincronizar 2 archivos"))
        self.assertIn("«a» y «b» siguen al principio del timeline y no duran lo mismo", text)
        self.assertIn("se envía a Codex", text)
        self.assertEqual((w.processing, w.calls), (False, []))
        asked(w, "process")
        self.assertTrue(w.processing)
        w.turn()
        self.assertIsNone(asked(w))
        self.setUp()
        w = self.w
        w.media()
        w.info["pistas"][1]["duracion"] = 48.0
        asked(w, "sync")
        w.run()
        self.assertEqual((w.calls[:2], w.flow.state["state"]), (["sync", "transcript"], "done"))
        for case in ("una grabadora", "colocados", "una voz", "transcritos"):
            with self.subTest(case):
                self.setUp()
                w = self.w
                w.media(moved=2.0 if case == "colocados" else 0.0)
                w.info["pistas"][1]["duracion"] = 60.0 if case == "una grabadora" else 48.0
                if case == "una voz":
                    w.chosen = [0]
                elif case == "transcritos":
                    w.transcribed()
                self.assertIsNone(asked(w))
                self.assertTrue(w.processing)

    def test_a_transcribed_microphone_out_of_place_is_told_until_someone_moves_it(self):
        w = self.w
        w.media()
        w.transcribed()
        w.flow.start()
        w.run()
        self.assertEqual(w.flow.apart, [])
        entry = {"path": "/medios/b.wav", "label": "b", "status": "mismatch", "offset": -11.7, "at": 0.0}
        w.sources.on_ready({"operation": "sync", "sync": [entry], "skipped": ["b"]})
        self.assertIn("b está 11,7 s fuera de su sitio", w.flow.message()[0])
        self.assertTrue(STRIP.visible(types.SimpleNamespace(flow=w.flow))["outsiders"])
        w.info["sequence"]["tracks"][1]["offset"] = 11.7
        self.assertEqual(w.flow.apart, [])
        w.info["sequence"]["tracks"][1]["offset"] = 0.0
        entry.update(offset=0.05)  # Casi en su sitio: la voz no se oye dos veces.
        w.sources.on_ready({"operation": "sync", "sync": [entry], "skipped": ["b"]})
        self.assertEqual(w.flow.apart, [])

    def test_a_file_that_is_taken_away_and_comes_back_has_to_be_synced_again(self):
        """Vuelve al principio, aunque ya se hubiera sincronizado y las pistas sean otra vez las mismas."""
        for transcribed in (False, True):
            with self.subTest(transcribed=transcribed):
                self.setUp()
                w = self.w
                if not transcribed:
                    w.fail["transcript"] = "Falta memoria."
                w.flow.start(self.files)
                w.run()
                w.fail.clear()
                for sound in (["a.wav"], ["a.wav", "b.wav"]):
                    w.sound, w.chosen = sound, list(range(len(sound)))
                    w.session(program=3600.0)  # Sin una voz ya transcrita, la sesión nueva no tiene transcripción.
                    w.sources.on_ready({"operation": None})
                self.assertEqual(w.flow.late, ["b"])
                row = w.flow.doc["steps"]["sync"]
                self.assertEqual((row["state"], row["note"]), ("pending", "«b» llegó después de la última sincronía"))
                w.media(moved=2.0, program=3600.0)  # Quien lo coloca a mano no tiene que sincronizar.
                w.flow.look()
                self.assertEqual((w.flow.late, row["state"]), ([], "done"))
                w.media(program=3600.0)
                w.calls.clear()
                with mock.patch("project_ui.Question") as question:
                    question.return_value.ask.return_value = "sync"
                    w.press_process()
                w.run()
                self.assertEqual((w.flow.state["state"], w.calls[:2], w.flow.late), ("done", ["sync", "transcript"], []))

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
        draft = w.draft("failed", pauses="balanced")
        draft["note"] = "Revisión incompleta"
        w.task = lambda: w.events.put({"tipo": "answer", "answer": (draft, None), "done": self.last_done(w)})
        w.run()
        self.assertEqual(w.flow.state["state"], "failed")
        self.prefs["agent"] = "claude"  # Sin uso en una cuenta, se elige la otra en IA → Podcast.
        w.codex.catalogs["claude"] = {"opus": ["medium"]}
        self.assertIn("se envía a Claude", w.flow.message()[0])
        w.flow.retry()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls.count("recheck"), w.calls.count("proposal")), ("done", 1, 0))
        self.assertEqual(w.asked, {"agent": "claude", "model": "opus", "effort": "medium"})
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
        w.accept()
        w.flow.set_pace("none")
        w.flow.resume()
        w.run()
        self.assertEqual(w.calls, ["proposal", "review"])
        self.assertEqual((w.asked["pauses"], w.asked["measured"]), ("none", None))
        w.accept()  # Los de antes se aplicaron con otro ritmo. Con estos, la franja ya no pide otra propuesta.
        w.turn()
        self.assertEqual((w.flow.outpaced, w.flow.used, w.flow.state["state"]), (False, "none", "done"))
        w.projects.current = types.SimpleNamespace(root=self.root / "otro")
        w.flow.reset()
        self.assertEqual(self.open(w).flow.pace, "none")

    def test_the_minimum_of_the_app_counts_what_the_person_leaves(self):
        """Con más del 40 % cortado a mano, el 60 % del episodio no lo cumpliría ninguna propuesta."""
        w = self.prepared()
        self.assertEqual(w.asked["target_seconds"], 2160)  # 60 % de una hora.
        self.prefs["target_seconds"] = 2160  # IA → Podcast recuerda lo último que se pidió.
        cut = lambda a, b, **more: {"t_ini": a, "t_fin": b, "enabled": True, "origin": "user", **more}

        def again(cuts, applied=None):
            w.trims = {"cuts": cuts, "target_seconds": applied}
            w.flow.set_pace("calm" if w.flow.pace == "lively" else "lively")
            w.flow.resume()
            w.run()
            self.prefs["target_seconds"] = w.asked["target_seconds"]
            return w.asked["target_seconds"]

        self.assertEqual(again([cut(100, 1900), cut(3000, 3600, codex=True)]), 1080)  # Lo de la IA se decide otra vez.
        self.assertEqual(again([cut(100, 1900), cut(1900, 2600)], applied=1080), 660)
        self.assertEqual(again([]), 2160)
        self.prefs["target_seconds"] = 1500  # Una mínima elegida se respeta aunque ya no quepa.
        self.assertEqual(again([cut(100, 2600)]), 1500)
        self.assertEqual(again([], applied=1800), 1500)  # Y si se eligió después de aplicar otra.
        self.check_clean()

    def prepared(self):
        """Un episodio listo para revisar."""
        self.setUp()
        self.w.flow.start(self.files)
        self.w.run()
        self.w.calls.clear()
        return self.w

    def test_the_pace_is_the_one_of_the_cuts_there_are(self):
        w = self.w
        w.media(moved=2.0)
        w.transcribed()
        w.draft(pauses="calm")  # Pedida en Podcast antes de usar este flujo.
        w.flow.start()
        w.run()
        self.assertEqual((w.calls, w.flow.pace, w.buttons()), (["pauses", "cameras", "review"], "calm", ["review"]))
        for step in ("propuestos", "aplicados"):
            with self.subTest(step):
                w.flow.set_pace("lively")
                self.assertIn("El ritmo ahora es Ágil. Pide otra propuesta", w.flow.message()[0])
                self.assertEqual((w.buttons(), w.flow.again), (["resume", "review"], True))
                w.flow.set_pace("calm")
                self.assertEqual((w.flow.state["state"], w.buttons()), ("done", ["review"]))
            w.accept()
            w.turn()
        # Otra pedida en Podcast con el ritmo elegido aquí es la que faltaba.
        w.flow.set_pace("lively")
        w.draft(pauses="lively")
        w.turn()
        self.assertEqual((w.flow.state["state"], w.calls.count("proposal")), ("done", 0))
        # Y con otro distinto, falta la del ritmo elegido.
        w.draft(pauses="balanced")
        w.turn()
        self.assertTrue(w.flow.outpaced)
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.asked["pauses"]), ("done", "lively"))
        # Sin tocar pausas también es un ritmo. Elegirlo aquí no la vuelve a pedir.
        w.calls.clear()
        w.draft()
        w.turn()
        self.assertTrue(w.flow.outpaced)
        w.flow.set_pace("none")
        self.assertEqual((w.flow.state["state"], w.buttons(), w.calls), ("done", ["review"], []))
        self.check_clean()

    def test_the_pace_sent_from_the_window_is_the_one_of_the_episode(self):
        w = self.prepared()

        def send(**options):
            w.draft(**{k: v for k, v in options.items() if v})
            w.flow.sent(options)
            return w.flow.pace, w.flow.outpaced, w.buttons()

        self.assertEqual(send(pauses="calm"), ("calm", False, ["review"]))
        self.assertEqual(self.reopen().pace, "calm")
        self.assertEqual(send(pauses="lively", region=[5.0, 60.0])[0], "calm")  # Solo es de esa zona.
        self.assertEqual(send(pauses=""), ("none", False, ["review"]))
        self.assertEqual(send(pauses="lively"), ("lively", False, ["review"]))
        w.accept()
        w.flow.look()
        self.assertEqual(send(pauses="")[0], "lively")  # Las pausas ya cortadas siguen como están.
        self.assertEqual(send(editorial_pass="Muletillas")[0], "lively")  # Sin medir, la ventana no pregunta el ritmo.
        self.assertFalse((self.root / "estado").exists(), "El próximo episodio no lo hereda.")
        self.check_clean()

    def test_a_proposal_for_a_part_does_not_change_the_pace_of_the_episode(self):
        for applied in (False, True):
            for options in ({}, {"pauses": "lively"}):
                with self.subTest(applied=applied, options=options):
                    w = self.prepared()
                    if applied:
                        w.accept()
                    w.draft(region=[5.0, 60.0], **options)
                    w.turn()
                    self.assertEqual((w.flow.state["state"], w.flow.pace, w.buttons()),
                                     ("done", "balanced", ["review"]))

    def test_cuts_removed_by_hand_are_not_asked_again(self):
        w = self.w
        w.flow.set_pace("none")
        w.flow.start(self.files)
        w.run()
        w.calls.clear()
        w.accept()
        w.turn()
        # Con el ritmo anotado, los recortes lo recuerdan aunque no quede ninguno. Los de versiones anteriores no lo llevan.
        before = {k: v for k, v in w.trims.items() if k != "pauses"}
        w.trims = dict(before, cuts=[], revision=before["revision"] + 1)
        w.turn()
        self.assertEqual((w.flow.state["state"], w.buttons()), ("done", ["review"]))
        w.flow.start()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls), ("done", ["review"]))
        w.trims = dict(before, cuts=[], revision=before["revision"] - 1)  # Una versión de antes de aplicarlos.
        w.turn()
        self.assertIn("Los cortes que aplicaste no están en esta versión", w.flow.message()[0])
        self.check_clean()

    def test_without_ai_another_pace_is_not_an_unread_proposal(self):
        w = self.prepared()
        w.accept()
        w.flow.set_pace("lively")
        w.flow.skip_ai()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls), ("done", ["review"]))
        self.assertIn("El ritmo ahora es Ágil. Pide otra propuesta para usarlo. Si la pides", w.flow.message()[0])
        self.assertNotIn("continuidad", w.flow.message()[0])
        self.assertIn("ai", w.buttons())
        w.flow.use_ai()
        w.run()
        self.assertEqual((w.asked["pauses"], w.buttons()), ("lively", ["review"]))

    def test_with_everything_reviewed_it_says_how_to_go_on(self):
        w = self.prepared()
        w.codex.review.report = types.SimpleNamespace(
            document={"cuts": []}, pieces=[{"enabled": True, "type": "content"}],
            pauses=[{"covered": False, "action": a, "seconds": 2.0, "left": 1.0} for a in ("cut", "keep")])
        self.assertEqual((w.buttons(), w.flow.snapshot()["pending"]["cuts"]), (["review"], 2))
        w.review_list.count = 0
        self.assertEqual((w.flow.message()[0], w.buttons()),
                         ("Todo revisado. Faltan por aplicar 2 cortes", ["apply"]))
        w.flow.apply()
        self.assertEqual((w.flow.message()[0], w.buttons()), ("Todo revisado. Para exportar, abre Salida", []))
        w.processing = True
        with self.assertRaisesRegex(ValueError, "Espera"):
            w.flow.apply()
        w.trims = None  # Mientras se abre no se sabe qué queda.
        self.assertEqual(w.flow.message()[0], "Listo para revisar")

    def test_after_stopping_the_ai_the_header_ends_well(self):
        w = self.w
        w.fail["proposal"] = "Sin conexión."
        w.flow.start(self.files)
        w.run()
        w.pipeline_title.configure = mock.Mock()
        w.flow.skip_ai()
        w.run()
        self.assertEqual(w.pipeline_title.configure.call_args[1]["text"], "Episodio listo para revisar")

    def test_while_it_stops_there_is_nothing_else_to_press(self):
        w = self.w
        w.flow.start(self.files)
        w.run(until=lambda: w.codex.busy)
        self.assertEqual(w.buttons(), ["skip", "cancel"])
        w.flow.cancel()
        self.assertEqual(w.buttons(), ["cancel"])
        with self.assertRaisesRegex(ValueError, "Espera"):
            w.flow.skip_ai()
        w.run()
        self.assertEqual((w.flow.state["state"], w.buttons()), ("cancelled", ["skip", "resume"]))

    def test_a_microphone_without_a_place_stops_the_synchrony(self):
        for way in ("continue", "move", "camera", "move and camera"):
            with self.subTest(way):
                self.setUp()
                w = self.w
                w.lost = ["b.wav"]
                w.flow.start(self.files)
                w.run()
                found = w.flow.snapshot()
                self.assertEqual((found["state"], found["step"], found["pending"]["microphones"]),
                                 ("waiting", "sync", ["b"]))
                self.assertFalse(found["pending"]["account"])
                self.assertIn("No se sabe dónde va «b»", w.flow.message()[0])
                self.assertEqual((w.calls, w.buttons()), (["import"], ["resume"]))
                self.reopen()
                self.assertIn("«b»", w.flow.message()[0])
                if "camera" in way:  # Ahora se sabe por ella. Y ella también necesita su sitio.
                    w.pictures.append("e.mov")
                    w.lost = ()
                    w.media(program=3600.0)
                    w.sources.on_ready({"operation": "cameras", "sync": []})
                if "move" in way:
                    w.info["pistas"][1]["offset"] = 1800.0
                    w.lost = ()  # Un micro puesto a mano conserva su sitio.
                w.flow.go_on()
                w.run()
                self.assertEqual((w.flow.state["state"], w.calls[0]),
                                 ("done", "transcript" if way == "continue" else "sync"))
                w.calls.clear()
                w.flow.start()
                w.run()
                self.assertEqual(w.calls, ["review"])
                self.check_clean()

    def test_a_microphone_added_later_is_not_taken_for_synchronised(self):
        def added(lost=()):
            w = self.prepared()
            w.sound.append("n.wav")
            w.chosen, w.lost = [0, 1, 2], lost
            w.media()
            w.sources.on_ready({"operation": "cameras", "sync": w.report(lost)})
            w.flow.observe({"tipo": "trims_loaded"})
            self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("pending", "sync"))
            self.assertIn("«n» no tiene su sitio", w.flow.message()[0])
            w.flow.go_on()
            return w

        w = added()  # De la misma grabadora: ya estaba donde va.
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[:2]), ("done", ["sync", "transcript"]))
        w = added(["n.wav"])
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls, w.buttons()), ("waiting", ["sync"], ["resume"]))
        w.info["pistas"][2]["offset"] = 12.0
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[:2]), ("done", ["sync", "transcript"]))
        # Nada se parece a nada. La persona puede decir que está bien así.
        w = added(["n.wav"])
        w.fail["sync"] = "Sin coincidencias fiables."
        w.run()
        self.assertIn("Sin coincidencias fiables. No se sabe dónde va «n»", w.flow.message()[0])
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls.count("sync")), ("done", 1))
        self.check_clean()

    def test_a_clock_that_drifts_is_told_and_does_not_stop(self):
        w = self.w
        w.heard = {"b.wav": {"drift": 0.123}}
        w.flow.start(self.files)
        w.run()
        self.assertEqual((w.flow.state["state"], self.doc()["steps"]["sync"]["note"]),
                         ("done", "1 archivo apartado\nEl reloj de b.wav se separa 0,12 s"))
        self.assertIn("El reloj de b.wav se separa 0,12 s a lo largo de la toma. Revisa el principio y el final. "
                      "Si se nota, ajusta la velocidad de esa pista en Premiere.", w.log)
        self.assertIn("b.wav no va a la vez toda la toma", w.flow.message()[0])
        w.flow.doc["import"]["outsiders"] = []
        self.assertTrue(STRIP.visible(types.SimpleNamespace(flow=w.flow))["outsiders"])  # «Ver sincronía».
        w.sound.remove("b.wav")
        w.chosen = [0]
        w.media()
        self.assertEqual(w.flow.drifting, [])
        self.check_clean()

    def test_a_microphone_without_battery_is_told_and_does_not_stop(self):
        w = self.w
        w.heard = {"b.wav": {"offset": 1.0, "stops": 2709.3}}
        w.flow.start(self.files)
        w.run()
        self.assertEqual((w.flow.state["state"], self.doc()["steps"]["sync"]["note"]),
                         ("done", "1 archivo apartado\nb.wav deja de oírse en 45:10"))
        self.assertIn("b.wav deja de oírse en 45:10 y no vuelve. Desde ahí faltan sus palabras. "
                      "Si tienes otra grabación de esa voz, añádela.", w.log)
        self.assertIn("b.wav deja de oírse en 45:10", w.flow.message()[0])
        w.flow.doc["import"]["outsiders"] = []
        self.assertTrue(STRIP.visible(types.SimpleNamespace(flow=w.flow))["outsiders"])  # «Ver sincronía».
        self.check_clean()

    def blend(self, *parts, name="z.wav"):
        """Otro micro que parece sumar los de esos archivos."""
        w = self.w
        w.sound.append(name)
        w.chosen = [*range(len(w.sound))]
        w.heard[name] = {"parts": [{"path": f"/medios/{n}", "label": n[0].upper()} for n in parts]}

    def test_what_looks_like_a_mix_is_asked_only_once(self):
        w = self.w
        self.blend("a.wav", "b.wav")
        w.flow.start(self.files)
        w.run()
        asked = "«z.wav» parece la mezcla de «A» y «B». Quítala en «Pistas», o pulsa «Continuar» si es otra voz."
        found = w.flow.snapshot()
        self.assertEqual((found["state"], found["step"], found["pending"]["mixes"], w.calls, w.buttons()),
                         ("waiting", "sync", ["z.wav"], ["import"], ["resume"]))
        self.assertEqual(w.flow.message()[0], asked)
        self.reopen()
        self.assertEqual(w.flow.message()[0], asked)
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[0], w.flow.snapshot()["pending"]["mixes"]),
                         ("done", "transcript", []))
        self.assertEqual(self.doc()["steps"]["sync"]["note"], "1 archivo apartado")
        self.reopen()  # Ya contestó. Ni al abrir otra vez ni con más pistas se vuelve a preguntar.
        w.sound.append("n.wav")
        w.chosen = [0, 1, 2, 3]
        w.media()
        w.sources.on_ready({"operation": "cameras", "sync": w.report(["n.wav"])})
        w.flow.observe({"tipo": "trims_loaded"})
        w.flow.go_on()
        w.run()
        self.assertEqual(w.flow.state["state"], "done")
        self.check_clean()

    def test_removing_the_mix_answers_the_question(self):
        w = self.w
        self.blend("a.wav")
        w.flow.start(self.files)
        w.run()
        self.assertIn("«z.wav» suena casi igual que «A». Quítala", w.flow.message()[0])
        w.sound.remove("z.wav")
        w.chosen = [0, 1]
        w.media()
        w.flow.look()
        self.assertNotIn("z.wav", w.flow.message()[0])
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[-1]), ("done", "review"))
        self.assertFalse(self.doc()["kept"])  # Si vuelve a añadirla, se pregunta.
        self.check_clean()

    def test_a_mix_and_a_microphone_without_a_place_are_asked_together(self):
        w = self.w
        self.blend("a.wav", "b.wav")
        w.lost = ["b.wav"]
        w.flow.start(self.files)
        w.run()
        said = w.flow.message()[0]
        self.assertIn("No se sabe dónde va «b»", said)
        self.assertIn("«z.wav» parece la mezcla de «A» y «B»", said)
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls), ("done", ["import", "transcript", "pauses", "proposal", "cameras",
                                                                     "review"]))
        self.check_clean()

    def test_the_question_only_names_what_is_still_to_be_answered(self):
        w = self.w
        self.blend("a.wav", "b.wav")
        w.lost = ["b.wav"]
        w.flow.start(self.files)
        w.run()
        both = w.flow.message()[0]
        w.chosen = [0, 1]  # Sin la casilla VOZ ya no es una voz, y nadie avisa de ese cambio.
        w.turn()
        self.assertEqual(w.flow.message()[0], episode_flow_ui.unplaced(["b"]))
        w.chosen = [0, 1, 2]
        w.turn()
        self.assertEqual(w.flow.message()[0], both)
        w.info["pistas"][1]["offset"] = 12.0  # Movido, falta que la persona diga que está bien.
        w.turn()
        self.assertEqual(w.flow.message()[0], both)
        w.chosen = [0, 2]
        w.lost = ()
        w.turn()
        self.assertEqual((w.flow.message()[0], self.doc()["steps"]["sync"]["note"]),
                         ("Falta «Voces». Lo anterior se conserva.", "1 archivo apartado"))
        w.flow.go_on()
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[1]), ("done", "transcript"))
        self.check_clean()

    def test_what_the_new_start_leaves_out_is_noted(self):
        w = self.w
        w.gone = "En el rato que desaparece había 1 short."
        w.flow.start(self.files)
        w.run()
        self.assertEqual(self.doc()["steps"]["sync"]["note"], "1 archivo apartado\n" + w.gone)
        w.sources.on_ready({"operation": "cameras", "sync": []})  # Lo que llega después no lo repite.
        self.assertNotIn(w.gone, w.flow._remarks())
        w.sources.on_ready({"operation": None, "gone": "1 plano corregido usaba una cámara que ya no está."})  # «Quitar».
        self.assertEqual(self.doc()["steps"]["sync"]["note"],
                         "1 archivo apartado\n1 plano corregido usaba una cámara que ya no está.")
        self.check_clean()

    def test_a_mix_added_to_a_transcribed_episode_is_asked_without_comparing_again(self):
        w = self.prepared()
        self.blend("a.wav", "b.wav")
        w.media()
        w.sources.on_ready({"operation": "cameras", "sync": w.report(["z.wav"])})
        w.flow.observe({"tipo": "trims_loaded"})
        self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("pending", "sync"))
        self.assertIn("«z.wav» parece la mezcla de «A» y «B»", w.flow.message()[0])
        w.flow.go_on()  # Continuar ya es la respuesta.
        w.run()
        self.assertEqual((w.flow.state["state"], w.calls[0]), ("done", "transcript"))
        self.check_clean()

    def test_a_damaged_transcript_is_not_ready_to_review(self):
        w = self.prepared()
        self.assertEqual(w.flow.state["state"], "done")
        w.layers.store = None
        w.flow.observe({"tipo": "ui_error", "error": "La transcripción guardada está dañada."})
        self.assertEqual((w.flow.state["state"], w.flow.state["step"]), ("failed", "review"))
        self.assertIn("dañada", w.flow.message()[0])

    def test_a_new_camera_is_asked_and_an_empty_one_is_respected(self):
        w = self.prepared()
        w.angles.change("a mano", {"cameras": [["A", "B"], []], "active": False, "pace": "calm"})
        w.turn()
        self.assertEqual((w.flow.state["state"], w.flow.assigned), ("done", True))  # Vacía a propósito.
        w.pictures.append("e.mov")
        w.media()
        w.angles.doc = dict(w.angles.doc, cameras=[["A", "B"], [], []])  # Así la deja «＋ Video».
        w.turn()
        self.assertIn("Falta «Cámaras». Hay una cámara nueva", w.flow.message()[0])
        w.flow.go_on()
        with mock.patch("camera_people.deduce", lambda *_a, **_k: {
                "cameras": [["B"], ["A"], ["B"]], "sure": True, "why": "", "evidence": []}):
            w.run()
        self.assertEqual((w.angles.doc["cameras"], w.angles.doc["active"], w.angles.doc["pace"]),
                         ([["A", "B"], [], ["B"]], False, "calm"))
        self.assertEqual((w.flow.state["state"], w.calls), ("done", ["review"]))
        # Un proyecto anterior, sin esa anotación, ya lo tenía decidido.
        w.angles.doc["cameras"][2] = []
        w.flow.doc["looked"] = None
        w.flow._save()
        self.reopen().look()
        self.assertEqual((w.flow.state["state"], w.flow.unseen), ("done", []))
        self.check_clean()

    def test_a_question_about_other_cameras_is_not_kept(self):
        w = self.w
        w.sure = False
        w.flow.start(self.files)
        w.run()
        w.pictures.append("e.mov")
        w.media()
        w.flow.look()
        self.assertEqual((w.flow.state["step"], w.buttons()), ("cameras", ["resume"]))
        self.windows[0].destroy.assert_called_once()
        w.flow.go_on()
        w.run()
        self.assertEqual((len(self.windows), w.buttons()), (2, ["cameras", "review"]))

    def test_a_proposal_that_is_not_there_is_told_apart_from_a_discarded_one(self):
        cases = (("dismissed", None), ("accepted", "Los cortes que aplicaste no están en esta versión"),
                 (None, "La última propuesta ya no encaja con el episodio"))
        for status, why in cases:
            with self.subTest(status):
                w = self.prepared()
                w.hide(status)
                w.turn()
                if not why:
                    self.assertEqual((w.flow.state["state"], w.flow.again), ("done", False))
                    w.flow.start()
                    w.run()
                    self.assertNotIn("proposal", w.calls)  # Solo se pide otra con su botón.
                    self.assertIn("Sin propuesta de cortes de la IA. Si la pides, la transcripción se envía",
                                  w.flow.message()[0])
                    self.assertIn("ai", w.buttons())
                    w.flow.use_ai()
                    w.run()
                    self.assertEqual((w.flow.state["state"], w.calls.count("proposal")), ("done", 1))
                    self.assertNotIn("ai", w.buttons())
                    w.hide("dismissed")
                    w.turn()
                    self.assertIn("ai", w.buttons())
                    w.codex.review.current["status"], w.codex.review.pending = "approved", True  # ⌘Z.
                    w.turn()
                    self.assertNotIn("ai", w.buttons())
                    self.check_clean()
                    continue
                self.assertIn(f"Falta «Cortes». {why}. Lo anterior se conserva.", w.flow.message()[0])
                self.assertEqual((w.buttons(), w.flow.again), (["skip", "resume"], True))
                w.back(w.session(program=3600.0))
                w.flow.go_on()
                w.run()
                self.assertEqual((w.flow.state["state"], w.calls), ("done", ["proposal", "review"]))
                # Deshacer lo que la escondió también la da por buena.
                w.hide()
                w.turn()
                w.codex.review.current["fits"] = w.codex.review.pending = True
                w.turn()
                self.assertEqual((w.flow.state["state"], w.buttons()), ("done", ["review"]))
                self.check_clean()

    def test_the_transcription_moves_forward_inside_each_track(self):
        w, seen = self.w, []
        w.flow.start(self.files)
        w.run(until=lambda: w.task and w.flow.state["steps"]["voices"] == "running")

        def said(kind, **event):
            w.flow.observe({"tipo": kind, **event})
            seen.append(w.flow.snapshot()["progress"] or 0)

        said("progress", step="extract_A", fraction=0.5)
        for done, step in ((0.1, "extract_B"), (0.2, "whisper_A"), (0.3, "whisper_B"), (0.4, "master")):
            said("overall", fraction=done)
            said("step", step=step, label=step, status="running")
            for part in (0.0, 0.5, 0.2, 1.0):
                said("progress", step=step, fraction=part)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual((round(seen[1], 3), round(seen[10], 3), round(seen[-1], 3)), (0.1, 0.25, 0.5))
        self.assertIn("50 %", w.flow.message()[0])

    def test_the_second_click_of_a_double_click_is_for_nobody(self):
        strip, clock, one, other = object.__new__(STRIP), mock.Mock(return_value=10.0), mock.Mock(), mock.Mock()
        strip.flow, strip._clicked = types.SimpleNamespace(press=lambda action: action()), -1.0
        one.side_effect = lambda: setattr(clock, "return_value", 13.0)  # Lo que tarda la acción no cuenta.
        with mock.patch("episode_flow_ui.time.monotonic", clock):
            strip._click(one)
            clock.return_value = 13.3
            strip._click(other)
            other.assert_not_called()
            clock.return_value = 13.6
            strip._click(other)
        one.assert_called_once_with()
        other.assert_called_once_with()

    def test_the_strip_always_offers_a_way_to_go_on(self):
        for seed in range(30):
            with self.subTest(seed=seed):
                self.setUp()
                self.wander(random.Random(seed))

    def wander(self, chance, steps=14):
        """Pulsa y cambia cosas al azar. Con el flujo parado, cada botón hace algo y solo faltan si está todo hecho."""
        w, trail, versions = self.w, [], []
        w.codex.review.report = types.SimpleNamespace(
            document={"cuts": []}, pauses=[], pieces=[{"enabled": True, "type": "content"}])
        w.flow.start(self.files)
        for _ in range(steps):
            w.fail = {step: "Falla." for step in WORK if chance.random() < 0.12}
            w.sure, w.review_list.count = chance.random() < 0.6, chance.choice((0, 3))
            w.lost = chance.choice(((), (), ("b.wav",)))
            for _ in range(chance.randrange(12)):
                w.turn()
            if w.flow.running and chance.random() < 0.4:
                {"cancel": w.flow.cancel, "skip": w.flow.skip_ai}[chance.choice(w.buttons())]()
            w.run()
            w.turn()
            on, text, state = w.buttons(), w.flow.message()[0], w.flow.state["state"]
            trail.append((state, w.flow.state["step"], text, on))
            if not on:
                self.assertTrue(text.startswith("Todo revisado"), trail)
                self.assertFalse(w.flow.unapplied, trail)
            what = chance.choice([*on, *on, "pace", "draft", "misfit", "discard", "undo", "start", "reopen", "version"])
            trail.append(what)
            review = w.codex.review
            if what in on:
                {"cameras": w.flow.ask, "skip": w.flow.skip_ai, "connect": w.flow.connect, "retry": w.flow.retry,
                 "resume": w.flow.go_on, "ai": w.flow.use_ai, "review": w.review_list.open,
                 "apply": w.flow.apply}[what]()
                if what == "cameras":
                    self.windows[-1].answer(chance.choice((None, [["A"], ["B"]])))
                elif what not in ("review", "apply"):
                    self.assertTrue(w.flow.running or w.flow.state["state"] in ("done", "failed", "waiting"), trail)
            elif what == "pace":
                w.flow.set_pace(chance.choice(list(flow.PACES)))
            elif what == "start":
                w.flow.start(options=chance.choice((None, {"ai": True}, {"pace": "calm"})))
            elif what == "reopen":
                self.reopen()
                w.flow.look()
            elif what == "version" and w.info:
                versions.append(w.session(program=3600.0))
                if len(versions) > 1 and versions[-2][0]:
                    w.back(versions[-2])
                w.sources.on_ready({})
                w.flow.look()
            elif w.codex.ready() and what == "draft":
                w.draft(chance.choice(("approved", "failed")), pauses=chance.choice(("calm", "lively", None)))
            elif w.codex.ready() and what == "undo":
                w.trims = {"cuts": [], "target_seconds": None}
            elif review.pending and what in ("misfit", "discard"):
                w.hide("dismissed" if what == "discard" else None)
        self.check_clean()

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
