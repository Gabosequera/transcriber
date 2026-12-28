"""Los shorts en la app, sin ventanas: pedirlos, decidir, ajustarlos y exportarlos con un episodio inventado."""

import copy
import json
import queue
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from test_editorial_shorts import FP, episode
from test_editorial_shorts import document as shorts_document
from test_editorial_shorts import short
from test_shorts_director import LIMITS, Agent, idea

import editorial_angles as angles
import editorial_montaje as montaje
import editorial_shorts as shorts
import editorial_trims as trims
import hardware
import shorts_ui
from agent_process import LoginRequired
from editorial_history import HistoryStack

MODELS = {"claude-opus-5-6": ["low", "medium", "high"], "claude-sonnet-5": ["low", "high"]}
FPS = 25


class Layers:
    """El historial de la app con lo que usan los shorts: registrar, anotar y deshacer por el camino del dueño."""

    def __init__(self, store):
        self.store, self.documents = store, {}
        self.history, self.origins, self.undoing = HistoryStack(), [], False

    def register(self, name, read, restore):
        self.documents[name] = read, restore

    def transact(self, label, names, run):
        self.undoing = False
        read = self.documents[names[0]][0]
        before = copy.deepcopy(read())
        run()
        self.history.record(label, {names[0]: before}, {names[0]: copy.deepcopy(read())}, {})
        self.origins.append(self.history.origin)

    def undo(self, redo=False):
        entry = self.history.redo({}) if redo else self.history.undo({})
        self.undoing = not redo
        for name, snapshot in (entry.after if redo else entry.before).items():
            self.documents[name][1](copy.deepcopy(snapshot))

    def all(self):
        return [{"layer_id": "autor", "items": []}]


class Montage:
    """El préstamo de un documento, como en Montaje: guarda por el dueño y se queda con lo guardado."""

    def __init__(self, w):
        self.w, self.mode, self.loan, self.shown = w, "source", None, []

    @property
    def external(self):
        return self.loan and self.loan["key"]

    def open_document(self, doc, **loan):
        self.loan, self.mode = dict(loan, doc=doc), "montage"
        self.w.program.on = False

    def refresh_document(self, doc):
        self.loan["doc"] = doc
        self.shown.append(doc)

    def close_document(self):
        self.loan, self.mode = None, "source"

    def edit(self, doc):
        """Lo que hace un gesto de la persona sobre el short abierto."""
        def write():
            self.loan["save"](doc)
            self.loan["doc"] = doc
        self.w.layers.transact("montaje", [self.loan["history"]], write)


def sequence(length=600.0):
    """Dos cámaras y dos micros, como los deja media_sequence.compose."""
    video = {"fps": "25", "display_width": 1920, "display_height": 1080}
    rows, cameras, sources = [], [], {}
    for name, offset in (("Cam A", 0.0), ("Cam B", -2.0), ("Mic A", 0.0), ("Mic B", 0.0)):
        path, picture = f"/medios/{name}.mov", name.startswith("Cam")
        rows.append({"path": path, "kind": "video" if picture else "audio", "label": name, "stream": 0,
                     "offset": offset, "scale": 1.0})
        sources[path] = ({"video": video if picture else None, "duracion": length - offset,
                          "frame_rate": "25" if picture else None, "pistas": [{"canales": 1}]}, None)
        if picture:
            part = {"path": path, "label": name, "offset": offset, "scale": 1.0, "duration": length - offset}
            cameras.append(dict(part, parts=[part]))
    return {"path": "/medios/Episodio.mov", "video": video, "frame_rate": "25", "duracion": length, "videos": cameras,
            "pistas": [{"delta": 0, "duracion": length}] * 2, "_sources": sources,
            "sequence": {"camera": 0, "program": length, "tracks": rows}}


class Workspace:
    """Lo que Shorts usa del workspace, con el mismo reparto entre el hilo de Tk y el trabajador."""

    def __init__(self, root):
        master = episode(1200)
        master["media"]["path"] = "/medios/Episodio.mov"
        self.root = root
        self.layers = Layers(SimpleNamespace(root=root / "editorial", master=master, source_digest="d" * 64))
        self.voices = SimpleNamespace(master=master, review=SimpleNamespace(edits={}))
        self.info, self.trims = sequence(), trims.new_document(FP, 600)
        self.sources = SimpleNamespace(loading=False)
        self.projects = SimpleNamespace(current=SimpleNamespace(root=root), exports=lambda name: root / "Exports" / name)
        self.codex = SimpleNamespace(ready=lambda: True, catalogs={}, review=SimpleNamespace(pending=False))
        self.angles = SimpleNamespace(doc=None, activity=None, voices=None)
        self.inspector = SimpleNamespace(export=MagicMock())
        self.program = SimpleNamespace(on=False, set=lambda on: setattr(self.program, "on", on))
        self.activity = SimpleNamespace(request_cancel=lambda: self.cancel.set(), update_progress=MagicMock())
        self.montage = Montage(self)
        self.editor, self.pipeline_title, self.log = MagicMock(info=self.info), MagicMock(), []
        self.f = SimpleNamespace(after_idle=lambda run: run())
        self.listeners, self.events, self.cancel = {}, queue.Queue(), threading.Event()
        self.worker, self.processing, self._worker_label = None, False, ""

    def _append_log(self, text):
        self.log.append(text)

    def _background(self, work, *, label):
        self.cancel, self.processing, self._worker_label = threading.Event(), True, label
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _background_done(self):
        self.processing = False

    def pump(self):
        self.worker.join(20)
        while not self.events.empty():
            event = self.events.get()
            self.listeners[event["tipo"].partition(":")[0]](event)

    def cut(self, a, b):
        self.trims = copy.deepcopy(self.trims)
        trims.add_cut(self.trims, a, b)


class ShortsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.multiple(hardware, _CONFIG=Path(folder.name) / "config.json", _cache=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.w = Workspace(Path(folder.name))
        self.s = shorts_ui.Shorts(self.w)
        self.agent = Agent([idea((1 + i * 100, 60 + i * 100)) for i in range(5)])
        self.models, self.asked = MODELS, []
        transport = SimpleNamespace(models=self.catalog, ask=self.ask)
        patcher = patch.dict(shorts_ui.ai_agents.TRANSPORTS, {"claude": transport, "codex": transport})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.s.load()

    def catalog(self):
        if isinstance(self.models, Exception):
            raise self.models
        return self.models

    def ask(self, folder, prompt, schema, model, effort, cancel, progress=None):
        self.assertTrue(Path(folder).is_dir())
        self.asked.append((model, effort))
        return self.agent(prompt, schema)

    def search(self, **fields):
        self.s.request(limits=LIMITS, **fields)
        self.w.pump()

    def with_shorts(self, *rows, **fields):
        document = shorts_document(*rows, duration=600, **fields)
        shorts.save(self.s.path, document)
        self.s.load()
        return document

    def notices(self):
        """Los avisos de la ventana, como (principio del texto, botón)."""
        return [(text[:20], action and action[0]) for text, action in shorts_ui.notices(self.s)]

    def run_file(self):
        return list((self.w.root / "AI" / "shorts").glob("d*.json"))

    def test_a_search_uses_the_applied_cuts_and_never_writes_them(self):
        self.w.cut(20, 30)
        self.w.codex.review.pending = True
        before = copy.deepcopy(self.w.trims)
        started = self.s.request(limits=LIMITS, instruction="Que sean ágiles", vertical=True)
        self.assertEqual((started["state"], started["draft"], started["progress"]["steps"]), ("searching", True, 5))
        with self.assertRaisesRegex(ValueError, "Ya se están buscando"):
            self.s.request()
        self.w.pump()
        state = self.s.snapshot()
        self.assertEqual(json.loads(json.dumps(state)), state)
        self.assertEqual((state["state"], state["error"], state["resumable"], state["vertical"]), ("idle", "", False, True))
        self.assertEqual(set(self.asked), {("claude-opus-5-6", "high")})
        self.assertEqual(len(state["shorts"]), 5)
        crossing = next(s for s in state["shorts"] if s["segments"][0]["t_ini"] == 0)
        self.assertEqual([p[:2] for p in crossing["pieces"]], [[0, 20], [30, 39.95]])
        self.assertAlmostEqual(crossing["seconds"], 29.95)
        self.assertEqual(self.w.trims, before)
        self.assertFalse(self.run_file(), "Una búsqueda terminada no deja nada que continuar.")
        self.assertFalse(self.w.processing)
        # Lo que se lee al abrir el proyecto otra vez es lo mismo, con lo que se pidió.
        self.s.reset()
        self.assertIsNone(self.s.document)
        self.s.load()
        self.assertEqual(self.s.snapshot()["shorts"], state["shorts"])
        self.assertEqual((self.s.instruction, self.s.vertical, self.s.limits["minimum"]), ("Que sean ágiles", True, 3))
        self.w.layers.undo()
        self.assertIsNone(self.s.document)
        self.assertFalse(self.s.path.exists())
        self.w.layers.undo(redo=True)
        self.assertEqual(self.s.snapshot()["shorts"], state["shorts"])

    def test_the_model_is_never_changed_in_silence(self):
        self.models = {"claude-sonnet-5": ["low", "high"]}
        self.search()  # Aún no se conoce la cuenta: lo descubre el trabajador.
        self.assertIn("no ofrece claude-opus-5-6", self.s.error)
        self.assertEqual((self.asked, self.s.document, self.s.choice["model"]), ([], None, "claude-opus-5-6"))
        with self.assertRaisesRegex(ValueError, "no ofrece claude-opus-5-6"):
            self.s.request(limits=LIMITS)
        self.assertTrue(self.s.problem())
        self.s.choose(model="claude-sonnet-5")
        self.search()
        self.assertEqual(set(self.asked), {("claude-sonnet-5", "high")})
        self.assertEqual(len(self.s.document["shorts"]), 5)
        # Sin sesión iniciada se dice y se puede entrar.
        self.s.catalogs.clear()
        self.models = LoginRequired("Inicia sesión.")
        self.search(again=True)
        self.assertEqual((self.s.error, self.s.signed_out), ("Inicia sesión.", {"claude"}))
        self.assertEqual(len(self.s.document["shorts"]), 5)

    def test_a_search_of_the_agent(self):
        before = copy.deepcopy((self.s.choice, self.s.limits, self.s.instruction, self.s.vertical))
        choice = {"agent": "claude", "model": "claude-sonnet-5", "effort": "low"}
        self.s.request(choice, LIMITS, "Ágiles", True, origin="agente")
        self.assertEqual(self.w.layers.history.origin, "persona", "La orden ya acabó y el trabajo sigue.")
        self.w.pump()
        self.assertEqual(self.s.last["result"], "done")
        self.assertEqual(self.w.layers.origins, ["agente"])
        self.assertEqual((self.s.choice, self.s.limits, self.s.instruction), before[:3], "Lo que tenía elegido la persona.")
        self.search(again=True)
        self.assertEqual(self.w.layers.origins, ["agente", "persona"])

    def test_the_rows_to_read_the_file_again(self):
        self.with_shorts(short((0, 25, "Historia"), short_id="short-001"),
                         short((100, 130, "Historia"), short_id="short-002", state="disabled"))
        sequences, fine, _ = shorts_ui.arranged(*self.s.frozen())
        self.assertEqual([s["short_id"] for s in fine], ["short-001"])
        row, = shorts_ui.expected(sequences)
        self.assertEqual(set(row), {"name", "pieces", "cameras", "shots"})
        self.assertEqual(len(row["pieces"]), len(row["cameras"]))

    def test_cancel_and_failure_keep_what_was_answered(self):
        explore = self.agent.explore
        self.agent.answers["explore"] = lambda p: (self.w.cancel.set(), explore(p))[1]
        self.search(instruction="Ágiles")
        state = self.s.snapshot()
        self.assertEqual((state["state"], state["resumable"], self.s.document), ("idle", True, None))
        self.assertEqual((state["error"], state["last"]), (
            "", {"job": "search", "result": "cancelled", "text": "Búsqueda cancelada. Puedes continuarla."}))
        self.assertEqual(self.notices(), [("La última búsqueda s", "Continuar")])
        saved, = self.run_file()
        self.assertTrue(json.loads(saved.read_text())["checkpoint"]["answers"])
        # Se continúa después de cerrar la app, y lo respondido no se pide otra vez.
        self.s.reset()
        self.s.load()
        self.assertTrue(self.s.resumable)

        def broken(_):
            raise ValueError("Límite de uso")

        self.agent.answers = {"select": broken}
        self.agent.log.clear()
        self.s.resume()
        self.w.pump()
        self.assertEqual([kind for kind, _ in self.agent.log][0], "critic")
        self.assertTrue(self.s.document["notice"], "Lo encontrado se entrega aunque falte la última pasada.")
        self.assertTrue(self.s.resumable)
        # Lo que se decide mientras tanto se respeta al terminar.
        chosen = self.s.document["shorts"][0]
        self.s.set_state(chosen["short_id"], "accepted")
        self.assertEqual(self.notices(), [("La elección final no", "Continuar")])
        self.agent.answers = {}
        self.agent.log.clear()
        self.s.resume()
        self.w.pump()
        self.assertEqual([kind for kind, _ in self.agent.log], ["select"])
        self.assertEqual((self.s.document["notice"], self.s.resumable, self.run_file()), ("", False, []))
        kept = shorts.by_id(self.s.document, chosen["short_id"])
        self.assertEqual((kept["state"], kept["segments"]), ("accepted", chosen["segments"]))
        spans = [span for s in self.s.document["shorts"] for span in shorts.resolve(s, self.s.document["program"])]
        self.assertFalse(any(a < y and x < b for i, (a, b, _) in enumerate(spans) for x, y, _ in spans[:i]))
        # Con otros cortes ya no se puede continuar.
        self.agent.answers["critic"] = broken
        self.s.saved = {"media": FP, "program": "otro"}
        with self.assertRaisesRegex(ValueError, "El episodio cambió"):
            self.s.resume()
        # Sin nada respondido no hay nada que continuar, y un fallo no se confunde con una cancelación.
        self.s.saved = None
        with patch.object(self, "agent", side_effect=InterruptedError("Cancelado")):
            self.search(again=True)
        self.assertEqual((self.s.last["result"], self.s.last["text"]), ("cancelled", "Búsqueda cancelada."))
        self.assertEqual(self.notices(), [])
        self.agent.answers["explore"] = broken
        self.search(again=True)
        self.assertEqual((self.s.last["result"], self.s.error), ("failed", "Límite de uso"))
        self.assertEqual(self.notices(), [("Límite de uso", "Cerrar")])
        self.s.dismiss()
        self.assertEqual((self.notices(), self.s.snapshot()["error"]), ([], "Límite de uso"))
        with patch.object(self, "agent", side_effect=OSError(28, "No space left on device", "/x/prompt.txt")):
            self.search(again=True)
        self.assertEqual(self.s.error, "No queda espacio en el disco.")

    def test_a_search_that_stops_keeps_the_reviewed_shorts(self):
        def broken(_):
            raise ValueError("Límite de uso")

        self.agent.answers = {"critic": broken}
        self.search()
        self.assertEqual((self.s.last["result"], self.s.last["text"]), ("failed", "Búsqueda detenida · 5 sin revisar."))
        self.assertTrue(all(shorts.unread(s) for s in self.s.document["shorts"]))
        self.assertEqual(self.notices(), [("La búsqueda se detuv", "Continuar")])
        self.agent.answers = {}
        self.s.resume()
        self.w.pump()
        self.assertEqual((self.s.last["result"], self.s.resumable), ("done", False))
        self.assertFalse(any(shorts.unread(s) for s in self.s.document["shorts"]))
        reviewed = copy.deepcopy(self.s.document)
        for stage in ("critic", "select"):
            self.agent.ideas = [idea((201 + i * 100, 270 + i * 100)) for i in range(5)]
            self.agent.answers = {stage: broken}
            self.search(again=True)
            self.assertEqual(self.s.document, reviewed)
            self.assertEqual(self.s.last["result"], "failed")
            self.assertIn("se conservan los shorts que ya tenías", self.s.error)
            self.assertNotIn("Se ordenan por", self.s.error)
            self.assertEqual([action for _, action in self.notices()], ["Cerrar", "Continuar"])
        self.s.reset()
        self.s.load()
        self.agent.answers = {}
        self.s.resume()
        self.w.pump()
        self.assertEqual((self.s.last["result"], self.s.resumable), ("done", False))
        self.assertEqual({s["segments"][0]["t_ini"] for s in self.s.document["shorts"]}, {99.95 + 50 * i for i in range(5)})

    def test_shorts_nobody_read_give_way_to_the_ones_that_were_read(self):
        def broken(_):
            raise ValueError("Límite de uso")

        self.agent.answers = {"critic": broken}
        self.search()
        self.assertTrue(all(shorts.unread(s) for s in self.s.document["shorts"]))
        self.agent.answers = {"select": broken}
        self.search(again=True)
        self.assertEqual((self.s.last["result"], self.s.resumable), ("failed", True))
        self.assertFalse(any(shorts.unread(s) for s in self.s.document["shorts"]))

    def test_the_search_listens_to_the_microphones(self):
        import numpy as np
        import soundfile as sf

        self.search()
        end = self.s.document["shorts"][0]["segments"][0]["t_fin"]
        self.assertTrue(any("No se pudieron escuchar los micros" in line for line in self.w.log))
        master = self.w.voices.master
        for track in master["tracks"].values():
            track["words"] = [w for w in track["words"] if not 30 <= w["t_ini"] < 32]
        rate, noise = 8000, np.random.default_rng(1)
        for tid, track in master["tracks"].items():
            audio = noise.normal(0, 1e-4, 600 * rate).astype("float32")
            for w in track["words"]:
                audio[int(w["t_ini"] * rate):int(w["t_fin"] * rate)] += 0.2 * np.sin(np.arange(round(0.4 * rate)) * 0.3)[
                    :int(w["t_fin"] * rate) - int(w["t_ini"] * rate)]
            if tid == "B":  # Lo que sigue a voz59 sin que Whisper lo escribiera.
                audio[int(29.9 * rate):int(30.8 * rate)] += 0.2 * np.sin(np.arange(int(30.8 * rate) - int(29.9 * rate)) * 0.3)
            folder = self.w.layers.store.root / "tracks" / tid
            folder.mkdir(parents=True)
            sf.write(folder / "audio.flac", audio, rate)
        self.w.log.clear()
        self.search(again=True)
        first = next(s for s in self.s.document["shorts"] if s["segments"][0]["t_ini"] == 0)
        self.assertEqual(end, 29.95)
        self.assertAlmostEqual(first["segments"][0]["t_fin"], 30.8 + 0.25, delta=0.06)
        self.assertFalse(any("No se pudieron" in line for line in self.w.log))

    def test_the_format_on_screen_is_the_one_that_is_exported(self):
        explore, gate = self.agent.explore, threading.Event()
        self.addCleanup(gate.set)
        self.agent.answers["explore"] = lambda p: (gate.wait(10), explore(p))[1]
        self.s.request(limits=LIMITS)
        self.s.set_vertical(True)  # Mientras se busca, sin documento todavía.
        gate.set()
        self.w.pump()
        self.assertEqual((self.s.vertical, self.s.document["vertical"]), (True, True))
        gate.clear()
        self.s.request(limits=LIMITS, again=True)
        self.s.set_vertical(False)  # Y con uno a la vista.
        gate.set()
        self.w.pump()
        self.assertEqual((self.s.vertical, self.s.document["vertical"]), (False, False))
        self.w.inspector.export.show_view.reset_mock()
        self.s.set_vertical(True)
        self.w.inspector.export.show_view.assert_called_once_with()  # «Salida» avisa de que ella no lo hace vertical.
        self.w.layers.undo()
        self.assertEqual((self.s.vertical, self.s.document["vertical"], self.s.snapshot()["vertical"]), (False,) * 3)
        self.w.layers.undo(redo=True)
        self.assertEqual((self.s.vertical, self.s.document["vertical"]), (True, True))
        # Lo que se cambia con la búsqueda parada vale al continuarla, también después de cerrar la app.
        self.w.layers.documents["shorts"][1](None)
        self.s.set_vertical(False)
        self.agent.answers = {"critic": lambda p: (self.s.w.cancel.set(), self.agent.critic(p))[1]}
        self.s.request(limits=dict(LIMITS, minimum=2), vertical=True)
        self.w.pump()
        self.assertTrue(self.s.resumable and self.s.vertical)
        self.s.reset()
        self.s.load()
        self.assertTrue(self.s.vertical)
        self.s.set_vertical(False)
        self.agent.answers = {}
        self.s.resume()
        self.w.pump()
        self.assertEqual((self.s.vertical, self.s.document["vertical"]), (False, False))

    def test_the_last_format_the_person_chose_is_the_one_of_the_next_episode(self):
        self.assertFalse(self.s.vertical, "De fábrica, el del episodio.")
        self.s.choose_vertical(True)
        hardware._cache = None  # Otro día y otro episodio.
        self.s.reset()
        self.s.load()
        self.assertTrue(self.s.vertical)
        # Una búsqueda usa lo elegido, y lo que se elija después para otro episodio no la cambia.
        self.s.request(limits=LIMITS)
        hardware.set_(shorts_vertical=False)
        self.w.pump()
        self.assertTrue(self.s.document["vertical"])
        # Un proyecto con shorts conserva el suyo.
        self.s.reset()
        self.assertFalse(self.s.vertical)
        self.s.load()
        self.assertTrue(self.s.vertical)
        self.s.choose_vertical(False)
        self.assertEqual((self.s.document["vertical"], hardware.load()["shorts_vertical"]), (False, False))

    def test_the_format_an_agent_asks_for_is_not_remembered(self):
        self.s.request({"agent": "claude"}, LIMITS, "", True, origin="agente")
        self.w.pump()
        self.assertEqual((self.s.vertical, hardware.load()["shorts_vertical"]), (True, False))
        # Lo que pidió se va con su búsqueda: sin shorts manda otra vez lo que eligió la persona, en las dos ventanas.
        self.w.layers.undo()
        self.assertFalse(self.s.vertical)
        hardware.set_(shorts_vertical=True)
        self.assertTrue(self.s.vertical)
        self.w.layers.undo(redo=True)
        self.s.set_vertical(False)
        self.assertEqual((self.s.vertical, hardware.load()["shorts_vertical"]), (False, True))
        # Si se cancela sin nada que continuar, tampoco deja rastro.
        self.w.layers.undo()
        self.w.layers.undo()
        self.agent.answers["explore"] = Mock(side_effect=InterruptedError)
        hardware.set_(shorts_vertical=False)
        self.s.request({"agent": "claude"}, LIMITS, "", True, origin="agente")
        self.assertTrue(self.s.vertical, "Mientras se busca, el formato es el pedido.")
        self.w.pump()
        self.assertEqual((self.s.last["result"], self.s.saved, self.s.vertical), ("cancelled", None, False))

    def test_an_identifier_never_points_to_another_short(self):
        def broken(_):
            raise ValueError("Límite de uso")

        self.agent.ideas = [idea((1 + i * 100, 60 + i * 100), title=f"Idea {i}") for i in range(8)]
        self.agent.answers = {"critic": broken}  # Sin lectura a ciegas se entregan las cinco primeras.
        self.search()
        before = {s["short_id"]: s["title"] for s in self.s.document["shorts"]}
        self.assertEqual(len(before), 5)
        titles = {title: short_id for short_id, title in before.items()}
        self.s.show(titles["Idea 0"])

        def select(prompt):
            answer = self.agent.select(prompt)
            return dict(answer, chosen=answer["chosen"][::-1][:4] + answer["chosen"][:1])

        self.agent.answers = {"select": select}
        self.s.resume()
        self.w.pump()
        after = {s["short_id"]: s["title"] for s in self.s.document["shorts"]}
        self.assertEqual(set(after.values()), {"Idea 0", "Idea 4", "Idea 5", "Idea 6", "Idea 7"})
        self.assertEqual({k: v for k, v in after.items() if k in before}, {k: before[k] for k in after if k in before})
        self.assertEqual((after[titles["Idea 0"]], after[titles["Idea 4"]]), ("Idea 0", "Idea 4"))
        self.assertEqual(self.s.opened, titles["Idea 0"], "El short abierto sigue siendo el mismo.")
        self.assertEqual(self.w.montage.shown, [])
        # Si la búsqueda reemplaza el que está abierto, se cierra y se dice.
        self.s.window = MagicMock()
        self.agent.ideas = [idea((401 + i * 100, 470 + i * 100)) for i in range(4)]
        self.search(again=True)
        self.assertIsNone(self.s.opened)
        self.assertIn("ya no está", self.s.window.say.call_args[0][0])
        self.assertFalse(set(before) & {s["short_id"] for s in self.s.document["shorts"]})

    def test_undoing_the_search_is_not_told_as_a_loss(self):
        window = self.s.window = MagicMock()
        lost, undone = "ya no está y se ha cerrado", "Se ha deshecho la búsqueda de shorts. ⇧⌘Z la recupera."
        self.search()
        self.s.show(self.s.document["shorts"][0]["short_id"])
        self.w.layers.undo()
        self.assertEqual((self.s.opened, window.say.call_args.args[0]), (None, undone))
        self.w.layers.undo(redo=True)
        window.say.assert_called_with("")  # Recuperada, ya no se explica cómo recuperarla.
        window.say.reset_mock()
        # Deshacer una decisión no se lleva ningún short.
        first = self.s.document["shorts"][0]["short_id"]
        self.s.set_state(first, "accepted")
        self.w.layers.undo()
        window.say.assert_not_called()
        # Otra búsqueda reemplaza el short abierto, y rehacerla también: eso sí se dice.
        self.s.show(first)
        self.agent.ideas = [idea((401 + i * 100, 470 + i * 100)) for i in range(4)]
        self.search(again=True)
        self.assertIn(lost, window.say.call_args.args[0])
        self.w.layers.undo()
        self.assertEqual(window.say.call_args.args[0], undone)
        self.s.show(first)
        self.w.layers.undo(redo=True)
        self.assertIn(lost, window.say.call_args.args[0])
        # «Deshacer lo del agente» también se lleva shorts. Con ⌘Z vuelven los suyos y no se ha deshecho ninguna búsqueda.
        document = self.s.document
        self.w.layers.undo()
        before = self.s.document
        self.w.layers.undo(redo=True)
        self.w.layers.transact("deshacer lo del agente", ["shorts"], lambda: self.s._restore(before))
        window.say.reset_mock()
        self.w.layers.undo()
        self.assertEqual({s["short_id"] for s in self.s.document["shorts"]}, {s["short_id"] for s in document["shorts"]})
        self.assertNotIn(undone, [call.args[0] for call in window.say.call_args_list])

    def test_another_project_never_receives_the_result(self):
        self.s.request(limits=LIMITS)
        run = self.s.job["path"]
        self.s.reset()
        self.assertTrue(self.w.cancel.is_set())
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.w.layers.store.root = Path(other.name) / "editorial"
        self.w.projects.current = SimpleNamespace(root=Path(other.name))
        self.s.load()
        self.w.pump()
        self.assertIsNone(self.s.document)
        self.assertEqual([p for p in Path(other.name).rglob("*") if p.is_file()], [])
        self.assertTrue(str(run).startswith(str(self.w.root)))
        self.assertFalse(self.w.processing, "El trabajo ajeno también libera la app.")

    def test_decisions_can_be_undone_and_survive_another_search(self):
        self.search()
        ids = [s["short_id"] for s in self.s.document["shorts"]]
        self.assertEqual(self.s.set_state(ids[0], "accepted")["state"], "accepted")
        self.s.set_state(ids[1], "disabled")
        self.w.layers.undo()
        self.assertEqual(shorts.by_id(self.s.document, ids[1])["state"], "proposed")
        self.w.layers.undo(redo=True)
        self.assertEqual(shorts.load(self.s.path), self.s.document)
        self.assertEqual(shorts.by_id(self.s.document, ids[1])["state"], "disabled")
        for wrong in ((ids[0], "otro"), ("short-999", "accepted")):
            with self.assertRaises(ValueError):
                self.s.set_state(*wrong)
        with self.assertRaisesRegex(ValueError, "Ya hay shorts"):
            self.s.request()
        self.agent.ideas = [idea((1 + i * 100, 60 + i * 100)) for i in (0, 1, 2, 7, 8)]
        self.search(again=True)
        states = {s["short_id"]: s["state"] for s in self.s.document["shorts"]}
        self.assertEqual((states[ids[0]], states[ids[1]]), ("accepted", "disabled"))
        self.assertEqual(states[ids[2]], "proposed", "Lo que se vuelve a encontrar igual es el mismo short.")
        self.assertNotIn(ids[3], states)
        self.w.layers.undo()
        self.assertIn(ids[3], [s["short_id"] for s in self.s.document["shorts"]])

    def test_the_title_tells_what_there_is_after_undoing(self):
        title = self.w.pipeline_title = SimpleNamespace(text="", cget=lambda _: title.text)
        title.configure = lambda **new: vars(title).update(new)
        self.search()
        self.assertEqual(title.text, "Shorts · 5 propuestas listas. Ábrelas en la ventana de shorts.")
        for redo, said in ((False, "Todavía no hay shorts."),
                           (True, "5 propuestas listas. Ábrelas en la ventana de shorts.")):
            self.w.layers.undo(redo=redo)
            self.assertEqual(title.text, "Shorts · " + said)
        for short in self.s.document["shorts"]:
            self.s.set_state(short["short_id"], "accepted")
        for redo, said in ((False, "1 propuesta lista. Ábrela en la ventana de shorts."),
                           (True, "No queda ninguno por decidir.")):
            self.w.layers.undo(redo=redo)
            self.assertEqual(title.text, "Shorts · " + said)
        title.text = "Podcast · Borrador aplicado"
        self.w.layers.undo()
        self.assertEqual(title.text, "Podcast · Borrador aplicado", "Arriba ya se contaba otra cosa.")

    def test_a_short_is_adjusted_in_the_timeline_and_the_person_returns(self):
        self.w.cut(20, 30)
        self.with_shorts(short((0, 40, "Historia")), short((50, 60, "B"), state="disabled"), short((100, 130, "C")),
                         cuts=[(20, 30)])
        self.w.program.on = True
        self.s.show("short-001")
        loan = self.w.montage.loan
        self.assertEqual((self.s.opened, loan["key"], loan["history"], loan["title"]),
                         ("short-001", "shorts:short-001", "shorts", "Una idea"))
        self.assertEqual([(c["source_ini"], c["source_fin"]) for c in loan["doc"]["clips"]], [(0, 20), (30, 40)])
        edited, _ = montaje.trim_edge(loan["doc"], loan["doc"]["clips"][1]["clip_id"], "end", -4)
        self.w.montage.edit(edited)
        row = self.s.snapshot()["shorts"][0]
        self.assertEqual((row["edited"], row["seconds"], row["pieces"][1][:2]), (True, 26, [30, 36]))
        self.assertEqual(self.w.montage.shown, [], "Guardar no debe recargar el timeline.")
        self.w.layers.undo()
        self.assertEqual(self.w.montage.shown[-1]["clips"][1]["source_fin"], 40)
        self.assertEqual(self.s.set_segments("short-001", [{"t_ini": 32, "t_fin": 40}, {"t_ini": 5, "t_fin": 10}])["seconds"], 13)
        self.assertEqual([c["source_ini"] for c in self.w.montage.shown[-1]["clips"]], [32, 5])
        for wrong in ([{"t_ini": 5, "t_fin": 5}], [{"t_ini": 590, "t_fin": 601}], [{"t_ini": 21, "t_fin": 29}], [], None,
                      [None], [{"t_ini": 1}], [{"t_ini": "1", "t_fin": 5}], [{"t_ini": 1, "t_fin": 5, "camera": "A"}],
                      [{"t_ini": 1, "t_fin": 5, "rol": "Gancho"}]):
            with self.assertRaises(ValueError):
                self.s.set_segments("short-001", wrong)
        self.s.next()  # Salta el descartado.
        self.assertEqual(self.s.opened, "short-003")
        with self.assertRaisesRegex(ValueError, "No hay más"):
            self.s.next()
        self.s.previous()
        self.assertEqual(self.s.opened, "short-001")
        self.s.leave()
        self.assertEqual((self.s.opened, self.w.montage.mode, self.w.program.on), (None, "source", True))
        # Se vuelve a lo último que se vio en Fuente, aunque hubiera otro short en espera.
        self.w.program.on = False
        self.s.show("short-001")
        self.w.montage.mode, self.w.program.on = "source", True
        self.s.next()
        self.s.leave()
        self.assertTrue(self.w.program.on)
        # Recargar el proyecto no deja un short sin su barra. Con otro medio lo cierra el propio Montaje.
        self.s.show("short-001")
        self.s.reset()
        self.assertEqual((self.w.montage.external, self.w.montage.mode), (None, "source"))
        self.s.load()
        self.s.show("short-001")
        self.w.editor.info = sequence()
        self.s.reset()
        self.assertEqual(self.w.montage.external, "shorts:short-001")

    def test_a_changed_episode_warns_and_loses_nothing(self):
        self.with_shorts(short((0, 30, "A")), short((40, 60, "B")), short((70, 80, "C")))
        self.assertFalse(self.s.stale)
        self.w.cut(45, 50)
        self.w.cut(65, 90)
        self.assertTrue(self.s.snapshot()["stale"])
        self.s.error = "Límite de uso"
        self.assertEqual([action for _, action in self.notices()], ["Actualizar", "Cerrar"], "Un aviso no tapa a otro.")
        with self.assertRaisesRegex(ValueError, "Actualízalos"):
            self.s.export()
        self.s.show("short-003")
        self.assertEqual(self.s.update(), ["short-002", "short-003"])
        self.assertIsNone(self.s.opened, "Un short que ya no existe no se queda en el timeline.")
        rows = self.s.snapshot()["shorts"]
        self.assertEqual([bool(r["notice"]) for r in rows], [False, True, True])
        self.assertEqual((rows[1]["seconds"], rows[2]["seconds"]), (15, 0))
        with self.assertRaisesRegex(ValueError, "ya no está"):
            self.s.show("short-003")
        self.w.layers.undo()
        self.assertTrue(self.s.stale)

    def test_a_damaged_file_is_kept_aside(self):
        self.s.path.parent.mkdir(parents=True, exist_ok=True)
        self.s.path.write_text("{roto")
        self.s.load()
        self.assertRegex(self.s.snapshot()["error"], "No se pudieron abrir.*dañado.*se conserva aparte")
        self.assertNotIn("Expecting", self.s.damaged)
        self.s.connect()
        self.account()
        self.assertEqual((self.s.problem(), self.notices()), ("", [("No se pudieron abrir", None)]))
        self.assertEqual(self.s.path.read_text(), "{roto")
        self.search()
        self.assertEqual(len(self.s.document["shorts"]), 5)
        aside, = self.s.path.parent.glob("shorts-dañado-*.json")
        self.assertEqual(aside.read_text(), "{roto")

    def account(self):
        """Espera a que acabe de leerse una cuenta, como hace la app al vaciar su cola."""
        self.s.event(self.w.events.get(timeout=10))

    def test_each_agent_keeps_its_own_account_and_choice(self):
        entered = threading.Event()

        def login(cancel):
            entered.set()
            self.assertTrue(cancel.wait(10), "Cambiar de agente no canceló el inicio de sesión.")
            raise LoginRequired("Inicio de sesión cancelado.")

        shorts_ui.ai_agents.TRANSPORTS["claude"].login = login
        shorts_ui.ai_agents.TRANSPORTS["codex"] = SimpleNamespace(models=lambda: {"gpt": ["medium", "high"]}, ask=self.ask)
        self.with_shorts(short((0, 30, "A")))
        self.w.cut(5, 10)
        self.models = LoginRequired("Inicia sesión.")
        self.s.connect()
        self.account()
        self.assertEqual((self.s.problem(), self.s.error), ("Inicia sesión.", ""))
        self.assertEqual(self.notices(), [("El episodio cambió d", "Actualizar")], "La cuenta no tapa los avisos.")
        self.s.connect(sign_in=True)
        entered.wait(10)
        self.s.choose(agent="codex")
        self.assertIsNone(self.s.sign_in)
        self.account()
        self.assertEqual((self.s.connecting, self.s.offline["claude"], self.s.problem()),
                         (set(), "Inicio de sesión cancelado.", ""))
        self.s.choose(agent="claude")
        self.assertEqual(self.s.choice, shorts_ui.director.DEFAULTS)
        # Pedir con otro agente parte de lo suyo, aunque aún no se conozca su cuenta.
        self.search(choice={"agent": "codex"}, again=True)
        self.assertEqual((self.s.error, self.asked[0]), ("", ("gpt", "medium")))
        chosen = {"agent": "codex", "model": "gpt", "effort": "medium"}
        self.assertEqual(self.s.choice, chosen)
        self.s.reset()
        self.s.load()
        self.assertEqual(self.s.choice, chosen)
        for wrong in ({"choice": "codex"}, {"choice": {"agent": "otro"}}, {"choice": {"modelo": "gpt"}},
                      {"choice": {"model": 5}}, {"limits": 12}, {"limits": {"max": 5}}, {"limits": {"minimum": "3"}},
                      {"instruction": None}):
            with self.assertRaises(ValueError):
                self.s.request(again=True, **wrong)
        self.assertEqual((self.s.job, self.s.choice), (None, chosen))

    def test_a_session_that_expires_in_the_middle_offers_to_sign_in(self):
        def expired(_):
            raise LoginRequired("La sesión de Claude ya no es válida. Vuelve a iniciar sesión para continuar.")

        entered, allow = threading.Event(), threading.Event()

        def login(cancel):
            entered.set()
            self.assertTrue(allow.wait(10))

        shorts_ui.ai_agents.TRANSPORTS["claude"].login = login
        self.w.codex.catalogs["claude"] = MODELS
        self.agent.answers["select"] = expired
        self.search()
        self.assertTrue(self.s.resumable)
        self.assertEqual((self.s.signed_out, self.s.catalog()), ({"claude"}, {}))
        self.assertEqual([action for _, action in self.notices()], ["Iniciar sesión"])
        self.s.choose(agent="codex")
        shorts_ui.notices(self.s)[0][1][1]()  # Entra con el agente de la búsqueda, no con el que se ve.
        entered.wait(10)
        self.assertEqual(self.notices(), [("Aprueba el acceso en", "Cancelar")])
        allow.set()
        self.account()
        self.assertEqual([action for _, action in self.notices()], ["Continuar"])
        said = shorts_ui.notices(self.s)[0][0]  # Ya ha entrado, así que no se le vuelve a pedir.
        self.assertIn("se cerró la sesión de la cuenta", said)
        self.assertNotIn("iniciar sesión", said)
        self.agent.answers = {}
        self.s.resume()
        self.w.pump()
        self.assertEqual((self.s.document["notice"], self.s.resumable), ("", False))

    def test_the_second_click_never_reaches_what_took_that_place(self):
        window, done = SimpleNamespace(_clicked=-1.0, _act=lambda action: action()), []
        with patch("shorts_ui.time.monotonic", side_effect=[10.0, 10.1, 10.4, 10.7, 10.8]):
            for name in ("Cancelar", "Continuar", "Continuar"):
                shorts_ui.ShortsWindow._once(window, lambda n=name: done.append(n))
        self.assertEqual(done, ["Cancelar", "Continuar"])

    def test_deciding_goes_to_the_next_one(self):
        class Listed(shorts_ui.ShortsWindow):
            """La lista sin Tk: solo qué short está elegido."""

            def __init__(self, controller, selected):
                self.s, self.selected, self._compact, self._decided, self.rows = controller, selected, False, (None, -1.0), ()

            say = refresh = focus_set = lambda self, *_a, **_k: None

        self.with_shorts(*(short((i * 50, i * 50 + 30, "A")) for i in range(4)))
        ids = [s["short_id"] for s in self.s.document["shorts"]]
        window = Listed(self.s, ids[1])

        def states():
            return [s["state"][0] for s in self.s.document["shorts"]]

        with patch("shorts_ui.time.monotonic", side_effect=[10.0, 10.2, 11.0, 11.0, 11.1]):
            window._click("accepted")
            self.assertEqual((states(), window.selected), (["p", "a", "p", "p"], ids[2]))
            window._click("accepted")  # El segundo clic de un doble clic.
            self.assertEqual(states(), ["p", "a", "p", "p"])
            window._click("accepted")
            window._click("disabled")
        self.assertEqual((states(), window.selected), (["p", "a", "a", "d"], ids[0]), "Vuelve al que quedaba arriba.")
        window.selected = ids[1]
        window._decide("accepted")
        self.assertEqual((states(), window.selected), (["p", "p", "a", "d"], ids[1]), "Quitar una decisión no mueve nada.")
        self.s.show(ids[0])
        window.selected, window._compact = ids[0], True
        window._decide("accepted")
        self.assertEqual((states(), window.selected, self.s.opened), (["a", "p", "a", "d"], ids[0], ids[0]))
        self.s.leave()
        window._compact, window.selected = False, ids[1]
        window._click("disabled")
        window._click("disabled")
        self.assertEqual((states(), window.selected), (["a", "d", "a", "d"], ids[1]),
                         "Con todo decidido se queda donde está, y un doble clic no quita la decisión.")

    def test_the_progress_never_goes_back(self):
        self.w.voices.master = self.w.layers.store.master = episode(6000)
        self.w.trims = trims.new_document(FP, 3000)
        self.agent.ideas = [idea((1 + i * 60, 50 + i * 60)) for i in range(18)]
        self.s.request(limits=dict(LIMITS, maximum=15))
        self.w.pump()
        seen = [call.args[0] for call in self.w.activity.update_progress.call_args_list]
        self.assertGreaterEqual(len(set(seen)), 5, "Hacen falta varios lotes en una pasada.")
        self.assertEqual(seen, sorted(seen))

    def export(self):
        planned = self.s.export()
        self.w.pump()
        self.assertEqual(self.s.error, "")
        return planned, self.s.exported

    def test_export_matches_sound_picture_and_captions(self):
        self.w.cut(20, 30)
        self.w.angles.doc = dict(angles.new_document(FP, 600, 2), cameras=[["A-1"], ["B-1"]], variety=False)
        self.with_shorts(short((100, 124, "Gancho"), (60, 80, "Cierre"), title="¿Qué/pasa: aquí?", reorder_reason="Mejor así"),
                         short((10, 40, "Historia"), title="Cruza un corte"), short((200, 230, "No"), state="disabled"),
                         short((300, 330, "A"), (310, 320, "Repite"), title="Repetido"), cuts=[(20, 30)])
        self.s.set_vertical(True)
        planned, done = self.export()
        folder = self.w.root / "Exports" / "Shorts"
        names = ["01 ¿Qué pasa aquí", "02 Cruza un corte", "04 Repetido"]
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         sorted(["Shorts.xml", "Shorts.podcast-shorts.json", *(n + ".json" for n in names)]))
        self.assertEqual(sorted(map(str, planned)), sorted(done["files"]))
        self.assertEqual(len(done["warnings"]), 1)
        self.assertIn("«Repetido»", done["warnings"][0])
        text, action = shorts_ui.notices(self.s)[0]
        self.assertTrue(text.startswith("3 shorts exportados en Exports/Shorts, 3 por decidir."))
        self.assertTrue("«Repetido»" in text and action[0] == "Cerrar")
        panel = json.loads((folder / "Shorts.podcast-shorts.json").read_text())
        self.assertEqual((panel["schema"], [c["id"] for c in panel["clips"]]), ("podcast-shorts/1", ["short-001", "short-002"]))
        root = ET.parse(folder / "Shorts.xml").getroot()
        sequences = root.findall("./project/children/sequence")
        self.assertEqual([s.findtext("name") for s in sequences], names)
        seen = set()
        for node, name in zip(sequences, names):
            captions = json.loads((folder / (name + ".json")).read_text())
            size = node.find("./media/video/format/samplecharacteristics")
            self.assertEqual((size.findtext("width"), size.findtext("height")), ("1080", "1920"))
            self.assertAlmostEqual(int(node.findtext("duration")) / FPS, captions["duration_seconds"], delta=1.01 / FPS)
            sound = [[int(c.findtext(k)) / FPS for k in ("start", "end", "in")]
                     for c in node.find("./media/audio/track").findall("clipitem")]
            self.assertEqual(len(sound), len(captions["segments"]))
            for (start, end, begin), segment in zip(sound, captions["segments"]):
                for one, two in ((start, "start"), (end, "end"), (begin, "source_start")):
                    self.assertAlmostEqual(one, segment[two], delta=1.01 / FPS)
            for block in captions["blocks"]:
                for word in block["words"]:
                    start, _, begin = next(c for c in reversed(sound) if c[0] <= word["short_start"] + 1.01 / FPS)
                    self.assertAlmostEqual(begin + word["short_start"] - start, word["start"], delta=2.01 / FPS)
            frames = [[] for _ in range(int(node.findtext("duration")))]
            for camera, track in enumerate(node.findall("./media/video/track")):
                for clip in track.findall("clipitem"):
                    if clip.findtext("enabled") == "TRUE":
                        for f in range(int(clip.findtext("start")), int(clip.findtext("end"))):
                            frames[f].append(camera)
            self.assertTrue(all(len(on) == 1 for on in frames), "Un solo plano en cada fotograma.")
            seen |= {on[0] for on in frames}
        self.assertEqual(seen, {0, 1}, "Los planos del director llegan a los shorts.")

        # Repetir lo mismo actualiza su carpeta. Algo distinto, o retocado a mano, no pisa lo que había.
        first = (folder / "Shorts.xml").read_bytes()
        self.assertEqual(self.export()[1]["folder"], str(folder))
        self.s.set_vertical(False)
        planned, done = self.export()
        self.assertEqual((done["folder"], planned[0].parent), (str(folder / "Versión 2"), folder / "Versión 2"))
        self.assertEqual((folder / "Shorts.xml").read_bytes(), first)
        self.s.set_vertical(True)
        self.assertEqual(self.export()[1]["folder"], str(folder))
        (folder / (names[1] + ".json")).write_text("mío")
        self.assertEqual(self.export()[1]["folder"], str(folder / "Versión 3"))
        self.assertEqual((folder / (names[1] + ".json")).read_text(), "mío")

    def test_shorts_with_material_in_common_are_told_when_they_are_exported(self):
        self.with_shorts(short((10, 40, "Uno"), title="Uno"), short((37.3, 70, "Dos"), title="Dos"),
                         short((70, 95, "Tres"), title="Tres"))
        self.assertEqual(self.export()[1]["warnings"], [
            "«Uno» y «Dos» comparten 2,7 s. El panel de Premiere no los monta juntos: hazlo por separado o usa el XML."])

    def test_a_failed_or_cancelled_export_leaves_nothing_half_written(self):
        self.with_shorts(short((10, 40, "Historia")), short((50, 70, "Otra")))
        folder = self.w.root / "Exports" / "Shorts"
        with patch.object(shorts_ui.exchange, "write_many", side_effect=lambda *a, **k: self.w.cancel.set()):
            self.s.export()
            self.w.pump()
        self.assertEqual((self.s.error, self.s.last), (
            "", {"job": "export", "result": "cancelled", "text": "Exportación cancelada."}))
        self.assertEqual(list(folder.iterdir()), [])
        # Una cámara que ya no existe solo aparta a su short.
        rows = copy.deepcopy(self.s.document["shorts"])
        rows[0]["segments"][0]["camera"] = 7
        self.s.document["shorts"] = rows
        done = self.export()[1]
        self.assertIn("«Una idea» no se ha exportado", done["warnings"][0])
        self.assertEqual(len(ET.parse(folder / "Shorts.xml").getroot().findall(".//children/sequence")), 1)
        for row in rows:
            self.s.set_state(row["short_id"], "disabled")
        with self.assertRaisesRegex(ValueError, "descartados"):
            self.s.export()


if __name__ == "__main__":
    unittest.main()
