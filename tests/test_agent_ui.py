"""El agente dentro de la app, sin ventanas y sin IA: turnos, órdenes, trabajos, permisos, cierres y lo que se ve."""

import json
import os
import queue
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import agent_run
import agent_ui
import ai_agents
import app_paths
import dialogs
import mcp_server
from agent_process import LoginRequired
from agent_session import GONE, Result
from agent_tools import Refused
from editorial_history import HistoryStack
from editorial_io import atomic_write_json, read_json
from mcp_server import Client

AGENT = {"agent": "claude", "model": "claude-opus-5-6", "effort": "high"}
ORDER = {"text": "Prepara el episodio completo", "files": [], "pace": "balanced", "target_seconds": None, "shorts": None}
CATALOG = {"claude-opus-5-6[1m]": ["high", "low"]}
APPLIED = {"datos": {}, "ajeno": None, "trabajo": None, "siguiente": "Sigue.", "cursor": None, "repetida": False}


class Frame:
    """Los temporizadores de Tk los pasa la prueba."""

    def __init__(self):
        self.waiting, self.last, self.grab, self.errors = {}, 0, "", []
        self.tk = SimpleNamespace(call=lambda *_a: self.grab)
        self.bound = {}

    def after(self, _ms, action, *args):
        self.last += 1
        self.waiting[self.last] = lambda: action(*args)
        return self.last

    def after_cancel(self, key):
        self.waiting.pop(key, None)

    def turn(self):
        waiting, self.waiting = self.waiting, {}
        for action in waiting.values():
            action()

    def bind(self, name, action, add=None):
        self.bound[name] = action

    def _root(self):
        return self

    winfo_toplevel = _root

    def report_callback_exception(self, *error):
        self.errors.append(error[1])


class Tools:
    """Lo que hace la parte de las herramientas, con las respuestas que ponga cada prueba."""

    def __init__(self, w, director):
        self.w, self.d = w, director
        self.ran, self.ends, self.recovered, self.seen, self.touched, self.restored = [], {}, None, [], [], []
        self.answer, self.words, self.contents, self.outs, self.last = None, "w1", {}, {}, None

    def run(self, client, name, args):
        self.ran.append((client.id, name))
        answer = self.answer(client, name, args) if self.answer else {}
        return {**APPLIED, **(answer or {}), "datos": dict((answer or {}).get("datos", {}))}

    def media(self):
        return {"session": self.w.session, "words": self.words} if self.w.codex.ready() else None

    def content(self, phase):
        return self.contents.get(phase)

    def exemptions(self):
        return {"camaras": "Una sola cámara"}

    def finished(self, job):
        return self.ends.pop(job["id"], None)

    def recover(self, job):
        return self.recovered or {"result": "interrumpido", "text": "La app se cerró", "read": "estado", "stop": None}

    def changed(self, act, entry):
        return self.touched.pop(0) if self.touched else None

    def exit(self, phase):
        found = self.outs[phase]
        if isinstance(found, Exception):
            raise found
        return found

    def finish(self):
        self.last()

    def observe(self, event):
        self.seen.append(event["tipo"])

    def restore(self, docs):
        self.restored.append(docs)


def lane():
    return SimpleNamespace(drag=None)


class Workspace:
    def __init__(self, folder):
        self.f, self.events, self.listeners, self.log = Frame(), queue.Queue(), {}, []
        self.session, self.info, self._worker_label, self.processing, self._drag_cut = "s1", {"path": "x"}, "", False, None
        self.busy = False
        self.track_widgets = [{}, {}]
        self.layers = SimpleNamespace(history=HistoryStack(), drag=None)
        self.voices = SimpleNamespace(master={"n": 1})
        self.montage, self.timing = lane(), SimpleNamespace(drag=None, busy=lambda: self.busy)
        self.angles = SimpleNamespace(lane=lane(), available=True)
        self.editor = SimpleNamespace(_drag_extra=None, _drag_marca=None, _drag_loop=None, nav=lane(), status=self.log.append)
        self.codex = SimpleNamespace(busy=False, catalogs={}, signed_out=set(), ready=lambda: self.open, prefs={},
                                     review=SimpleNamespace(lane=lane()))
        self.open = True
        self.sources = SimpleNamespace(loading=False)
        self.flow = SimpleNamespace(running=False, opening=False, question=None, assigned=False, covered=False, doc=None,
                                    pace="balanced", cancel=Mock(), strip=Mock())
        self.review_list = Mock()
        self.projects = SimpleNamespace(current=SimpleNamespace(root=Path(folder)), pending=None, create=Mock())

    def _master_path(self):
        return "m.json" if self.open else None

    def _append_log(self, text):
        self.log.append(text)


class Case(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "estado"
        self.state.mkdir()
        self.said, self.turns, self.asked = [], [], []
        self.ends = []  # Lo que contesta cada turno. Sin nada, acaba bien.
        self.release = None  # Con un Event, el turno espera a que se ponga.
        self.models = lambda: CATALOG
        transport = SimpleNamespace(models=lambda: self.models(), login=lambda cancel: self.asked.append("login"))
        for target, name, value in (
                (app_paths, "STATE_DIR", self.state), (agent_ui, "Tools", Tools), (agent_ui, "Strip", Mock()),
                (agent_ui, "notify", self.said.append), (agent_ui.sys, "platform", "linux"),
                (ai_agents, "TRANSPORTS", {"claude": transport, "codex": transport}),
                (agent_ui.agent_session, "turn", self.turn), (agent_ui.agent_session, "sweep", Mock()),
                (mcp_server, "_launch", lambda: {"argv": ["/usr/bin/true"], "cwd": "/", "env": {}})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.w = Workspace(self.root / "Proyecto")
        self.d = self.director()
        self.d.load()

    def director(self):
        d = self.w.agent = agent_ui.Director(self.w)
        self.addCleanup(d.close)
        return d

    def turn(self, agent, session, text, *, cancel, started, alive, **_options):
        self.turns.append(text)
        started(4321, "marca")
        while self.release and not (self.release.is_set() or cancel.is_set()):
            time.sleep(0.002)
        end = self.ends.pop(0) if self.ends else "hecho"
        return Result("cancelado" if cancel.is_set() else end, "sesión", 100, 100, "Mensaje del programa")

    # ---- lo que haría Tk ----
    def pump(self):
        while True:
            try:
                event = self.w.events.get_nowait()
            except queue.Empty:
                return
            self.w.listeners["*"](event)
            self.w.listeners["agent"](event) if event["tipo"].startswith("agent:") else None

    def until(self, ready, seconds=5):
        end = time.monotonic() + seconds
        while not ready():
            self.pump()
            self.assertLess(time.monotonic(), end, "No llegó a pasar")
            time.sleep(0.002)

    def quiet(self):
        """Deja acabar los hilos y atiende lo que dejaron."""
        self.until(lambda: not (self.d.turn and self.d.turn.thread.is_alive()) and not self.d.checking)
        self.pump()

    def begin(self, *, gates=(), notices=False, **options):
        """Un encargo en marcha. Sin `notices` ya no debe nada, y no abre un turno por su cuenta."""
        self.d.start(dict(ORDER), dict(AGENT), **options)
        self.until(lambda: not self.d.checking)
        doc = self.d.doc
        for phase in gates:
            agent_run.close_gate(doc, phase, None if phase == "preparar" else f"{phase}-1", "", [])
        if not notices:
            agent_run.settle(doc, "antes", bool(agent_run.take(doc, "antes")))
        doc["media"] = self.d.tools.media()
        return doc

    def ask(self, client, name, args=None, *, attend=True):
        """Una orden desde otro hilo, como las del servidor."""
        box = []
        thread = threading.Thread(target=lambda: box.append(self.d.call(client, name, args or {})), daemon=True)
        thread.start()
        if attend:
            self.until(lambda: self.w.f.turn() or box)
            return box[0]
        return thread, box

    def own(self):
        """El cliente del turno en marcha."""
        return Client("turno", "propio", "claude", self.d.doc["turn"]["n"])

    @contextmanager
    def thinking(self):
        """Un turno abierto que no acaba hasta salir de aquí."""
        self.release = threading.Event()
        try:
            self.d._open()
            self.until(lambda: self.d.doc["turn"] and self.d.doc["turn"]["pid"])
            yield self.own()
        finally:
            self.release.set()
            self.quiet()
            self.release = None

    def kinds(self):
        return [row["kind"] for row in self.d.doc["notices"]]

    def diary(self, kind):
        return [row["data"] for row in agent_run.tail(self.d.folder, 200) if row["type"] == kind]


OUT = Client("fuera-1", "externo", "claude-code", None)
ELSE = Client("fuera-2", "externo", "codex", None)


class StartTests(Case):
    def test_starts_with_the_exact_model_and_opens_a_turn(self):
        doc = self.begin(notices=True)
        self.assertEqual(doc["agent"]["model"], "claude-opus-5-6[1m]")
        self.d.tick()
        self.until(lambda: self.turns)
        self.assertIn("CONVERSACIÓN NUEVA", self.turns[0])
        self.quiet()
        self.assertIsNone(self.d.doc["turn"])
        self.assertEqual(self.diary("turno")[0]["end"], "hecho")
        self.assertEqual(self.d.server._keys, {})  # La clave del turno no le sobrevive.

    def test_nothing_is_created_when_the_account_does_not_fit(self):
        self.w.projects.current = None
        self.models = lambda: {"otro": ["high"]}
        self.d.folder = None
        self.d.start(dict(ORDER), dict(AGENT), folder="/nuevo")
        self.assertIn("Comprobando", self.d.message()[0])
        self.quiet()
        self.w.projects.create.assert_not_called()
        self.assertIsNone(self.d.doc)
        self.assertIn("no ofrece claude-opus-5-6", self.d.trouble)

    def test_what_is_missing_is_said_before_asking_the_account(self):
        self.models = Mock(side_effect=AssertionError)
        for fault, order, options in (
                ("Escribe qué quieres", {"text": " "}, {}), ("agentes externos", {}, {"driver": "externo"}),
                ("Elige un ritmo", {"pace": "otro"}, {}),
                ("cantidad de shorts", {"shorts": {"min_seconds": 9, "max_seconds": 2, "minimum": 1, "maximum": 2,
                                                   "vertical": True}}, {})):
            with self.subTest(fault), self.assertRaisesRegex(ValueError, fault):
                self.d.start({**ORDER, **order}, dict(AGENT), **options)
        self.w.info = None
        with self.assertRaisesRegex(ValueError, "Elige los micros"):
            self.d.start(dict(ORDER), dict(AGENT))
        self.w.flow.running = True
        with self.assertRaisesRegex(ValueError, "Espera"):
            self.d.start(dict(ORDER), dict(AGENT))

    def test_signing_in_is_offered_and_continues(self):
        self.begin()
        self.models = Mock(side_effect=[LoginRequired("Inicia sesión en Claude."), LoginRequired(""), CATALOG])
        self.w.codex.catalogs.clear()
        self.d.resume()
        self.quiet()
        self.assertEqual((self.d.doc["status"], self.d.doc["why"]), ("pausado", "Inicia sesión en Claude."))
        self.assertTrue(self.d.visible()["connect"] and not self.d.visible()["resume"])
        self.d.resume(sign_in=True)
        self.quiet()
        self.assertEqual((self.asked, self.d.doc["status"]), (["login"], "activo"))

    def test_another_order_archives_the_last_one(self):
        first = self.begin()["id"]
        with self.assertRaisesRegex(ValueError, "ya está trabajando"):
            self.d.start(dict(ORDER), dict(AGENT))
        self.d.pause()
        self.assertNotEqual(self.begin()["id"], first)
        self.assertEqual(len(list((self.d.folder / "anteriores").iterdir())), 1)

    def test_continuing_waits_for_the_episode_to_open(self):
        self.begin()
        self.d.pause()
        self.w.open, self.w.sources.loading = False, True
        self.d.resume()
        self.assertIn("Abriendo", self.d.message()[0])
        self.d.tick()
        self.assertEqual(self.d.doc["status"], "pausado")
        self.w.open, self.w.sources.loading = True, False
        self.d.tick()
        self.quiet()
        self.assertEqual(self.d.doc["status"], "activo")
        self.assertIn("encargo", [row["kind"] for row in self.d.doc["notices"] if row["state"] == "pendiente"])

    def test_a_model_that_is_gone_keeps_it_stopped(self):
        self.begin()
        self.d.pause()
        self.w.codex.catalogs.clear()
        self.models = lambda: {"otro": ["high"]}
        self.d.resume()
        self.quiet()
        self.assertEqual(self.d.doc["status"], "pausado")
        self.assertIn("no ofrece", self.d.doc["why"])


class PermissionTests(Case):
    def test_only_who_directs_writes(self):
        reply = self.ask(OUT, "pedir_shorts")
        self.assertEqual((reply["error"], self.d.tools.ran), ("sin_permiso", []))
        self.assertTrue(self.ask(OUT, "leer_guion")["ok"])  # Leer y mover la vista se puede siempre.
        self.assertTrue(self.ask(OUT, "ir_a")["ok"])
        self.begin(gates=["preparar"])
        self.assertIn("Dirige el agente de la app", self.ask(OUT, "exportar")["mensaje"])
        with self.thinking() as own:
            self.assertTrue(self.ask(own, "exportar")["ok"])
            self.assertEqual(self.ask(own._replace(turn=99), "estado")["error"], "pausado")

    def test_the_first_outsider_that_orders_directs_until_it_goes_quiet(self):
        self.d.allow(True)
        self.begin(gates=["preparar"], notices=True, driver="externo")
        first = self.ask(ELSE, "estado")
        self.assertIn("guia", first["datos"])
        self.assertNotIn("guia", self.ask(ELSE, "estado")["datos"])
        self.assertEqual([row["tipo"] for row in first["avisos"]], ["encargo"])
        self.assertEqual(self.d.doc["notices"][0]["state"], "pendiente")  # Mirar no los gasta.
        order = self.ask(OUT, "pedir_propuesta")
        self.assertEqual([row["tipo"] for row in order["avisos"]], ["encargo"])
        self.assertEqual(self.d.doc["notices"][0]["state"], "asignado")
        self.assertIn("15 min", self.ask(ELSE, "pedir_propuesta")["mensaje"])
        self.assertEqual(self.d.doc["notices"][0]["state"], "asignado")
        self.assertEqual(self.ask(OUT, "leer_guion")["avisos"], [])  # Su orden siguiente dice que los recibió.
        self.assertEqual(self.d.doc["notices"][0]["state"], "entregado")
        with patch.object(agent_ui, "ALONE", 0):
            self.assertTrue(self.ask(ELSE, "pedir_propuesta")["ok"])
        self.assertEqual(self.d.leader[0], ELSE)

    def test_the_app_agent_takes_over_and_the_outsider_loses_the_pen(self):
        self.d.allow(True)
        self.begin(gates=["preparar"], notices=True, driver="externo")
        self.ask(OUT, "pedir_propuesta")
        self.assertTrue(self.d.visible()["takeover"])
        self.d.resume(driver="propio")
        self.quiet()
        self.assertEqual({row["state"] for row in self.d.doc["notices"]}, {"pendiente"})
        self.assertEqual(self.ask(OUT, "juzgar", {"juicios": []})["error"], "sin_permiso")

    def test_a_stopped_order_reads_but_does_not_write(self):
        self.begin(gates=["preparar"])
        with self.thinking() as own:
            self.d.doc["status"] = "pregunta"
            self.assertIn("espera una respuesta", self.ask(own, "exportar")["mensaje"])
            self.assertTrue(self.ask(own, "estado")["ok"])
            self.d.doc["status"] = "activo"

    def test_an_order_of_the_last_project_is_not_run_in_this_one(self):
        self.begin(gates=["preparar"])
        with self.thinking() as own:
            thread, box = self.ask(own, "exportar", attend=False)
            time.sleep(0.05)
            self.d.reset()
            self.d.load()
            self.until(lambda: self.w.f.turn() or box)
        self.assertEqual((box[0]["error"], self.d.tools.ran), ("pausado", []))

    def test_access_is_published_only_if_the_person_allowed_it(self):
        access = self.state / mcp_server.ACCESS
        self.w.f.turn()
        self.assertFalse(access.exists())
        self.assertIsNone(self.d.server.url)  # Sin permiso ni turno no hay ningún puerto abierto.
        self.d.allow(True)
        first = read_json(access)["server"]
        self.assertEqual((first["pid"], first["url"]), (os.getpid(), self.d.server.url))
        atomic_write_json(access, {**read_json(access), "server": None})  # La otra copia de la app se cerró.
        self.w.f.bound["<FocusIn>"](SimpleNamespace(widget=self.w.f))
        self.assertEqual(read_json(access)["server"], first)
        self.d.allow(False)
        self.assertEqual((access.exists(), self.d.server._keys, self.d.outsiders), (False, {}, False))
        self.w.f.bound["<FocusIn>"](SimpleNamespace(widget=self.w.f))
        self.assertFalse(access.exists())


class CallTests(Case):
    def setUp(self):
        super().setUp()
        self.begin(gates=["preparar"])

    def test_waits_while_the_person_moves_something(self):
        with self.thinking() as own:
            for where, name in ((self.w.layers, "drag"), (self.w.editor, "_drag_loop"), (self.w.codex.review.lane, "drag"),
                                (self.w.f, "grab")):
                setattr(where, name, ("algo",))
                thread, box = self.ask(own, "exportar", attend=False)
                time.sleep(0.02)
                self.pump()
                self.w.f.turn()
                self.assertEqual((box, self.d.tools.ran), ([], []))
                self.assertTrue(self.ask(own, "leer_guion")["ok"])  # Leer no molesta.
                setattr(where, name, None if where is not self.w.f else "")
                self.until(lambda: self.w.f.turn() or box)
                self.assertTrue(box[0]["ok"])
                self.d.tools.ran.clear()

    def test_gives_up_when_the_person_does_not_let_go(self):
        with self.thinking() as own, patch.object(agent_ui, "HANDS", 0), patch.object(dialogs, "_open", 1):
            self.assertEqual(self.ask(own, "exportar")["error"], "persona_editando")
        self.assertEqual(self.d.tools.ran, [])

    def test_an_order_that_tk_never_saw_is_not_run_later(self):
        with self.thinking() as own, patch.object(agent_ui, "PATIENCE", 0.05):
            reply = self.d._ask(own, "exportar", {}, 0.05)
            self.assertEqual(reply["error"], "persona_editando")
            self.pump()
        self.assertEqual(self.d.tools.ran, [])

    def test_an_order_that_tk_had_begun_still_answers(self):
        """El plazo vence con la orden a medias: no se retira, se espera a su respuesta."""
        begun = threading.Event()

        def slow(*_a):
            begun.set()
            time.sleep(0.2)
            return {"datos": {"hecho": True}}

        self.d.tools.answer = slow
        with self.thinking() as own:
            box = []
            thread = threading.Thread(target=lambda: box.append(self.d._ask(own, "exportar", {}, 0.1)), daemon=True)
            thread.start()
            self.until(begun.is_set)
            thread.join(2)
            self.assertEqual(box[0]["datos"], {"hecho": True})
            with patch.object(agent_ui, "LATE", 0.01):
                begun.clear()
                box.clear()
                thread = threading.Thread(target=lambda: box.append(self.d._ask(own, "exportar", {}, 0.1)), daemon=True)
                thread.start()
                self.until(begun.is_set)
                thread.join(2)
            self.assertEqual(box[0]["error"], "respuesta_perdida")

    def test_a_rejection_says_what_is_missing(self):
        def refuse(*_a):
            raise Refused("faltan_criterios", "Falta algo.", missing=[{"codigo": "sin_leer"}], next="Lee.")

        self.d.tools.answer = refuse
        with self.thinking() as own:
            reply = self.ask(own, "aprobar", {"fase": "cortes", "resumen": "x"})
        self.assertEqual((reply["ok"], reply["error"], reply["faltan"], reply["siguiente"]),
                         (False, "faltan_criterios", [{"codigo": "sin_leer"}], "Lee."))

    def test_a_failure_inside_does_not_leave_the_agent_waiting(self):
        self.d.tools.answer = Mock(side_effect=RuntimeError("roto"))
        with self.thinking() as own:
            self.assertEqual(self.ask(own, "exportar")["error"], "interno")
        self.assertEqual(str(self.w.f.errors[0]), "roto")

    def test_a_short_job_answers_with_its_result(self):
        def rectify(_client, _name, _args):
            job = self.d.launch("rectificacion", "h", {}, lambda _id: {"draft": "d1"}, quick=True)
            return {"trabajo": {"id": job, "tipo": "rectificacion", "estado": "en_marcha", "texto": ""}}

        self.d.tools.answer = rectify
        with self.thinking() as own:
            thread, box = self.ask(own, "rectificar", {"cortes": []}, attend=False)
            self.until(lambda: self.d.doc["jobs"]["main"])
            job = self.d.doc["jobs"]["main"]
            self.assertEqual(job["before"], {"draft": "d1"})
            time.sleep(0.05)
            self.assertEqual(box, [])
            self.d.tools.ends[job["id"]] = {"result": "terminado", "text": "61 cortes", "read": "leer_cortes", "stop": None}
            self.d.tick()
            self.until(lambda: box)
            self.assertEqual((box[0]["trabajo"]["estado"], box[0]["trabajo"]["texto"]), ("terminado", "61 cortes"))
            self.assertEqual([row["tipo"] for row in box[0]["avisos"]], ["rectificacion"])
            self.assertNotIn("corto", box[0])

    def test_an_order_that_works_forgets_the_empty_turns(self):
        self.d.doc.update(idle=2, wanted=5)
        with self.thinking() as own:
            self.ask(own, "leer_guion")
            self.assertEqual(self.d.doc["idle"], 2)
            self.d.tools.answer = lambda *_a: {"repetida": True}
            self.ask(own, "juzgar", {"juicios": []})
            self.assertEqual(self.d.doc["idle"], 2)
            self.d.tools.answer = None
            self.ask(own, "juzgar", {"juicios": []})
            self.assertEqual((self.d.doc["idle"], self.d.doc["wanted"]), (0, 0))


class WaitTests(Case):
    def setUp(self):
        super().setUp()
        self.d.allow(True)
        self.begin(gates=["preparar"], driver="externo")
        self.ask(OUT, "pedir_propuesta")

    def wait(self, since, seconds, client=OUT):
        return self.ask(client, "esperar_aviso", {"desde": since, "segundos": seconds})

    def job(self):
        self.d.launch("propuesta", "h", {}, lambda _id: None)

    def test_says_when_there_is_nothing_to_wait_for(self):
        self.d.tick()
        self.assertEqual(self.wait(9, 5)["datos"], {"estado": "sin_trabajo"})

    def test_respects_the_seconds_and_tells_each_one_what_to_do(self):
        self.job()
        start = time.monotonic()
        reply = self.wait(9, 0.1)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(reply["datos"], {"estado": "sigue_en_curso"})
        self.assertIn("otra vez", reply["siguiente"])
        self.assertIn("Termina tu turno", self.wait(9, 0, ELSE)["siguiente"])

    def test_wakes_up_with_the_notice_and_can_repeat_it(self):
        self.job()
        job = self.d.doc["jobs"]["main"]["id"]
        thread, box = self.ask(OUT, "esperar_aviso", {"desde": 1, "segundos": 5}, attend=False)
        time.sleep(0.05)
        self.said.clear()
        self.d.tools.ends[job] = {"result": "terminado", "text": "62 cortes", "read": "leer_cortes", "stop": None}
        self.d.tick()
        self.until(lambda: box)
        self.assertEqual([(row["tipo"], row["leer"]) for row in box[0]["avisos"]], [("propuesta", "leer_cortes")])
        self.assertEqual(self.said, [])  # Ya lo sabe: no hace falta llamar a la persona.
        self.assertEqual(len(self.wait(1, 0)["avisos"]), 1)  # Por si la respuesta se perdió.
        self.assertEqual(self.wait(9, 0)["avisos"], [])

    def test_the_person_is_told_when_nobody_waits(self):
        self.job()
        self.d.tools.ends[self.d.doc["jobs"]["main"]["id"]] = {"result": "terminado", "text": "", "read": "", "stop": None}
        self.said.clear()
        self.d.tick()
        self.assertEqual(self.said, [agent_ui.NOTES["externo"]])

    def test_while_the_person_decides_it_keeps_waiting(self):
        self.d.pause()
        self.assertEqual(self.wait(9, 0.05)["datos"], {"estado": "sigue_en_curso"})


class JobTests(Case):
    def end(self, result="terminado", text="Hecho", stop=None, slot="main"):
        self.d.tools.ends[self.d.doc["jobs"][slot]["id"]] = {"result": result, "text": text, "read": "estado", "stop": stop}

    def test_the_job_is_on_disk_before_it_starts(self):
        self.begin(gates=["preparar"])
        seen = []
        self.d.launch("propuesta", "h", {"a": 1},
                      lambda name: seen.append(read_json(self.d.folder / "encargo.json")["jobs"]["main"]["id"] == name))
        self.assertEqual(seen, [True])

    def test_a_job_that_cannot_start_leaves_nothing_behind(self):
        self.begin(gates=["preparar"])
        with self.assertRaises(ValueError):
            self.d.launch("propuesta", "h", {}, Mock(side_effect=ValueError("No se puede.")))
        self.assertIsNone(read_json(self.d.folder / "encargo.json")["jobs"]["main"])

    def test_the_notice_waits_until_the_app_is_free(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        self.end()
        self.w.codex.busy = True
        self.d.tick()
        self.assertTrue(self.d.doc["jobs"]["main"])
        self.w.codex.busy = False
        self.d.tick()
        self.assertIsNone(self.d.doc["jobs"]["main"])
        self.assertIn("propuesta", self.kinds())
        self.quiet()

    def test_preparing_closes_its_phase_and_the_ones_it_does_not_need(self):
        self.begin()
        self.w.flow.doc = {"run": "r1", "steps": {"transcript": {"state": "running"}}}
        self.d.launch("preparacion", "h", {"run": "r1", "transcript": False}, lambda _id: None, slot="prep")
        self.d.observe({"tipo": "step", "step": "whisper_B", "status": "reused"})
        self.d.observe({"tipo": "step", "step": "whisper_A", "status": "ok"})
        self.d.observe({"tipo": "step", "step": "voices_A", "status": "ok"})
        self.assertEqual(self.d.milestones, ["Voz 2 transcrita", "Voz 1 transcrita"])
        self.w.flow.running = True
        self.w.flow.doc["steps"]["transcript"]["state"] = "done"
        self.w.flow.opening = True
        self.d.tick()
        self.assertNotIn("transcripcion", self.kinds())  # El texto aún no está abierto.
        self.w.flow.opening = False
        self.d.tick()
        self.d.tick()
        self.assertEqual(self.kinds().count("transcripcion"), 1)
        self.quiet()
        self.assertEqual(len(self.turns), 1)  # Despierta con la preparación en marcha.
        self.end(slot="prep")
        self.w.flow.running = False
        self.d.tick()
        self.assertEqual(self.d.doc["gates"]["camaras"], {"exempt": "Una sola cámara"})
        self.assertIn("preparar", self.d.doc["gates"])
        self.quiet()

    def test_cancelling_from_the_header_pauses(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        self.end("cancelado")
        self.d.tick()
        self.assertEqual((self.d.doc["status"], self.d.doc["why"]), ("pausado", "Cancelaste el trabajo."))
        self.assertEqual(self.said, [])  # Lo hizo ella: no hay que avisarla.

    def test_cancelling_from_the_agent_does_not(self):
        self.begin(gates=["preparar"])
        with self.thinking() as own:
            self.d.launch("propuesta", "h", {}, lambda _id: None)
            self.ask(own, "cancelar_trabajo")
            self.end("cancelado")
            self.d.tick()
            self.assertEqual(self.d.doc["status"], "activo")

    def test_the_strip_button_cancels_and_pauses(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        self.d.call_off()
        self.assertEqual(self.d.tools.ran, [("app", "cancelar_trabajo")])
        self.assertEqual(self.d.doc["status"], "pausado")
        self.end("cancelado")
        self.d.tick()  # Pausado también se cierra.
        self.assertIsNone(self.d.doc["jobs"]["main"])

    def test_a_job_of_the_person_makes_it_wait_without_spending(self):
        self.begin(gates=["preparar"], notices=True)
        self.w.busy, self.w.processing, self.w._worker_label = True, True, "export:timeline"
        for _ in range(5):
            self.d.tick()
        self.assertEqual((self.turns, self.d.doc["idle"]), ([], 0))
        self.assertIn("Espera a que termine tu exportación", self.d.message()[0])
        with patch.object(dialogs, "_open", 1):
            self.assertIn("cierres la ventana", self.d.message()[0])

    def test_each_question_to_the_ai_counts_once(self):
        self.begin(gates=["preparar"])
        started, other = SimpleNamespace(kind="started"), SimpleNamespace(kind="text")
        self.d.observe({"tipo": "codex_progress", "update": started})  # La pidió la persona.
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        for kind, update in (("codex_progress", started), ("codex_progress", other), ("agent:reading", started),
                             ("shorts:progress", started)):
            self.d.observe({"tipo": kind, "update": update})
        self.assertEqual(self.d.doc["spent"]["calls"], 3)

    def test_a_job_that_goes_quiet_is_told_once_and_not_cancelled(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        self.d._signal -= agent_ui.MUTE + 1
        self.d.tick()
        self.d.tick()
        self.assertEqual(self.said, [agent_ui.NOTES["mudo"]])
        self.assertIn("sin dar señales", self.d.message()[0])
        self.d.observe({"tipo": "progress", "n": 1})
        self.assertFalse(self.d.mute)

    def test_the_app_closes_a_phase_at_once_or_with_a_job(self):
        doc = self.begin(gates=["preparar"])
        item = {"ref": "w1-2", "first": 1, "last": 2, "title": "Corte devuelto", "reason": "No convencía"}
        self.d.tools.outs["cortes"] = {"text": "Devolví 1 corte", "read": "leer_cortes", "items": [item]}
        self.d.exit("cortes")
        self.assertEqual([(row["phase"], row["items"]) for row in doc["exits"]], [("cortes", [item])])
        self.assertEqual(self.kinds()[-1], "salida")
        self.d.tools.outs["pausas"] = None
        self.d.tools.outs["shorts"] = ValueError("No hay propuesta que cerrar.")
        self.d.launch("salida", "h", {"phase": "pausas", "items": []}, lambda _id: None, by="app")
        self.d.exit("pausas")
        self.assertEqual(len(doc["exits"]), 1)
        self.end()
        with patch.object(agent_run, "step", return_value=None):
            self.d.tick()
        self.assertEqual([row["phase"] for row in doc["exits"]], ["cortes", "pausas"])
        self.d.exit("shorts")
        self.assertEqual((doc["status"], doc["why"]), ("pausado", "No hay propuesta que cerrar."))

    def test_exporting_what_is_applied_survives_a_close_between_the_two_files(self):
        doc = self.begin(gates=["preparar"])
        doc.update(status="pregunta", question={"kind": "tope", "cap": "calls", "text": "", "options": []})
        wanted = ["episodio", "shorts"]

        def finish():
            if wanted:
                self.d.launch("exportacion", wanted[0], {}, lambda _id: None, by="app")
            else:
                agent_run.done(self.d.doc)

        self.d.tools.last = finish
        self.d.answer("exportar")
        self.d.tick()
        self.assertEqual(self.d.doc["jobs"]["main"]["digest"], "episodio")
        self.d.close()  # La app se cierra con el primero escrito.
        self.d = self.director()
        self.d.tools.last = finish
        self.d.tools.recovered = {"result": "terminado", "text": "XML escrito", "read": "estado", "stop": None}
        self.d.load()
        self.assertEqual((self.d.doc["status"], self.d.doc["closing"]), ("pausado", False))
        self.d.tick()
        wanted.pop(0)
        self.assertIsNone(self.d.doc["jobs"]["main"])
        self.d.resume()
        self.quiet()
        self.d.doc.update(status="pregunta", question={"kind": "tope", "cap": "calls", "text": "", "options": []})
        self.d.answer("exportar")
        self.d.tick()
        self.assertEqual(self.d.doc["jobs"]["main"]["digest"], "shorts")
        self.end()
        wanted.pop(0)
        self.d.tick()
        self.assertEqual(self.d.doc["status"], "terminado")
        self.assertEqual(self.said[-1], agent_ui.NOTES["terminado"])


class PersonTests(Case):
    def touch(self, act="hecho", **row):
        """La persona cambia algo: el historial avisa a mitad y se mira después."""
        self.d.tools.touched.append({"text": "Cambió recortes.", "read": "leer_cortes", "pause": None, **row})
        self.w.layers.history.listener(act, object())

    def test_what_the_person_changes_reopens_the_phase_and_is_told(self):
        doc = self.begin(gates=["preparar", "cortes", "pausas"])
        self.d.tools.contents = {"cortes": "otro", "pausas": "pausas-1"}
        self.touch()
        self.assertNotIn("persona", self.kinds())
        self.d.tick()
        self.assertNotIn("cortes", doc["gates"])
        self.assertIn("pausas", doc["gates"])
        notice = doc["notices"][-1]
        self.assertEqual((notice["text"], notice["read"]), ("Cambió recortes. Se reabre cortes.", "leer_cortes"))
        self.assertEqual(self.turns, [])  # Puede seguir tocando: se espera a que pare.

    def test_it_is_seen_before_the_next_order(self):
        doc = self.begin(gates=["preparar", "cortes"])
        self.d.tools.contents = {"cortes": "otro"}
        with self.thinking() as own:
            self.touch()
            reply = self.ask(own, "exportar")
            self.assertNotIn("cortes", doc["gates"])
            self.assertEqual([row["tipo"] for row in reply["avisos"]], ["persona"])

    def test_undoing_the_agent_pauses_and_refuses_its_order(self):
        self.begin(gates=["preparar"])
        with self.thinking() as own:
            self.touch("deshecho", pause="Has deshecho un cambio del agente")
            reply = self.ask(own, "exportar")
            self.assertEqual((reply["error"], self.d.tools.ran), ("pausado", []))
            self.assertIn("Has deshecho un cambio del agente", reply["mensaje"])

    def test_other_words_forget_what_was_read(self):
        doc = self.begin(gates=["preparar", "cortes"])
        doc["judgements"] = {"w1-2": {}}
        self.w.voices.master, self.d.tools.words = {"n": 2}, "w2"
        self.touch(text="Cambió voces.")
        self.d.tick()
        self.assertEqual((doc["judgements"], doc["status"], doc["media"]["words"]), ({}, "activo", "w2"))
        self.assertNotIn("cortes", doc["gates"])

    def test_another_version_of_the_project_stops_it(self):
        doc = self.begin(gates=["preparar", "cortes"])
        self.w.voices.master, self.w.session = {"n": 2}, "s2"
        self.d.tick()
        self.assertEqual((doc["status"], doc["why"]), ("pausado", "Se abrió otra versión del episodio."))

    def test_saying_who_is_in_each_camera_wakes_it(self):
        doc = self.begin(gates=["preparar"])
        self.w.flow.question = {"cameras": []}
        with patch.object(agent_run, "step", return_value=None):
            self.d.tick()
            self.assertTrue(doc["waiting"] and self.d.visible()["cameras"])
            doc.update(status="pregunta", question={"kind": "camaras", "text": "Falta que digas quién sale.", "options": []})
            self.w.flow.question, self.w.flow.assigned = None, True
            self.d.tick()
        self.assertEqual((doc["status"], doc["waiting"], self.kinds()[-1]), ("activo", False, "respuesta"))

    def test_undoing_everything_respects_what_the_person_did(self):
        doc = self.begin(gates=["preparar"])
        atomic_write_json(self.d.folder / "antes.json", {
            "session": "s1", "words": "w1", "docs": {"trims": {}, "voices": {}, "angles": None, "shorts": None, "draft": {}}})
        self.assertIn("Pausa", self.d.stuck)
        self.d.pause()
        self.assertEqual(self.d.stuck, "")
        doc["person"] = {"recortes": []}
        with patch("project_ui.Question") as question:
            question.return_value.ask.return_value = True
            self.d.undo_all()
        self.assertIn("cambiaste los cortes", question.call_args.args[3])
        self.assertEqual(self.d.tools.restored, [["voices", "angles", "shorts", "draft"]])
        self.assertEqual(self.d.stuck, "Ya está deshecho.")
        self.d._undone = None
        self.w.voices.master, self.w.session = {"n": 2}, "s2"
        self.assertIn("ya no es el mismo", self.d.stuck)


class ProjectTests(Case):
    def test_opening_never_spends_by_itself(self):
        self.begin(gates=["preparar"], notices=True)
        self.d.doc["turn"] = {"n": 1, "pid": 1, "mark": "x"}
        self.d.save()
        self.d._timer = 0
        other = self.director()
        other.load()
        self.assertEqual((other.doc["status"], other.doc["why"], other.doc["turn"]), ("pausado", "La app se cerró.", None))
        agent_ui.agent_session.sweep.assert_called_with({"n": 1, "pid": 1, "mark": "x"})
        other.tick()
        self.assertEqual((self.turns, self.said), ([], []))
        self.assertTrue(other.visible()["resume"])

    def test_a_job_of_another_start_is_looked_up_on_disk(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        other = self.director()
        other.load()
        self.w.sources.loading = True
        other.tick()
        self.assertTrue(other.doc["jobs"]["main"])  # El episodio todavía se está abriendo.
        self.w.sources.loading = False
        other.tick()
        self.assertEqual((other.doc["jobs"]["main"], other.doc["notices"][-1]["result"]), (None, "interrumpido"))

    def test_another_project_cuts_the_turn_and_keeps_its_notices(self):
        self.begin(gates=["preparar"], notices=True)
        self.release = threading.Event()
        self.d.tick()
        self.until(lambda: self.turns)
        folder, turn = self.d.folder, self.d.turn
        self.d.reset()
        self.assertIsNone(self.d.doc)
        saved = agent_run.load(folder)
        self.assertEqual((saved["turn"], [row["state"] for row in saved["notices"]]), (None, ["pendiente"]))
        turn.thread.join(2)
        self.assertFalse(turn.thread.is_alive())
        self.w.projects.current = SimpleNamespace(root=self.root / "Otro")
        self.d.load()
        self.release = None
        doc = self.begin(gates=["preparar"])
        self.pump()  # El final atrasado del otro turno no se cuela en este encargo.
        self.assertEqual(self.diary("turno"), [])
        self.assertIsNotNone(doc)

    def test_leaving_waits_for_the_job_to_end(self):
        self.begin(gates=["preparar"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        then = Mock()
        self.w.codex.busy = True
        self.d.leave(then)
        self.assertEqual(self.d.doc["status"], "pausado")
        self.w.f.turn()
        then.assert_not_called()
        self.w.codex.busy = False
        self.d.tools.ends[self.d.doc["jobs"]["main"]["id"]] = {"result": "cancelado", "text": "", "read": "", "stop": None}
        self.w.f.turn()
        then.assert_called_once()

    def test_a_damaged_order_does_not_stop_the_project(self):
        (self.d.folder / "encargo.json").parent.mkdir(parents=True, exist_ok=True)
        (self.d.folder / "encargo.json").write_text("{")
        self.d.load()
        self.assertIsNone(self.d.doc)
        self.assertTrue(self.w.log)

    def test_a_disk_that_fails_pauses_and_does_not_loop(self):
        self.begin(gates=["preparar"], notices=True)
        with patch.object(agent_run, "save", side_effect=OSError(28, "lleno", "encargo.json")):
            self.d._guard(self.d.tick)
            self.d._guard(self.d.tick)
        self.assertEqual(self.d.doc["status"], "pausado")
        self.assertEqual(self.turns, [])


class CloseTests(Case):
    def test_closing_answers_everyone_and_leaves_nothing_running(self):
        self.d.allow(True)
        self.begin(gates=["preparar"], notices=True)
        self.release = threading.Event()
        self.d.tick()
        self.until(lambda: self.turns and self.d.doc["turn"]["pid"])
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        order = self.ask(self.own(), "juzgar", {"juicios": []}, attend=False)
        wait = self.ask(OUT, "esperar_aviso", {"desde": 9, "segundos": 45}, attend=False)
        time.sleep(0.05)
        start = time.monotonic()
        self.d.close()
        self.assertLess(time.monotonic() - start, 3)
        for thread, box in (order, wait):
            thread.join(2)
            self.assertEqual(box[0]["error"], "app_cerrada")
        self.assertFalse(self.d.turn.thread.is_alive())
        saved = agent_run.load(self.d.folder)
        self.assertEqual((saved["turn"], saved["notices"][0]["state"]), (None, "pendiente"))
        self.assertTrue(saved["jobs"]["main"])  # Al abrir se mira si acabó.
        self.assertIsNone(read_json(self.state / mcp_server.ACCESS)["server"])
        self.assertEqual(self.d.call(OUT, "estado", {})["error"], "app_cerrada")

    def test_a_step_that_fails_does_not_stop_the_rest(self):
        self.begin()
        self.d.server = Mock(stop=Mock(side_effect=OSError))
        with patch.object(agent_run, "save", side_effect=OSError):
            self.d.close()
        self.assertEqual(len(self.w.f.errors), 2)


class SeenTests(Case):
    def shows(self, text, *buttons, **changes):
        """El texto de la franja y justo esos botones."""
        doc = self.d.doc
        doc.update(changes)
        visible = self.d.visible()
        self.assertIn(text, self.d.message()[0])
        self.assertEqual({name for name, on in visible.items() if on}, set(buttons))

    def test_each_state_says_what_happens_and_what_can_be_done(self):
        doc = self.begin(gates=["preparar"])
        doc["rounds"]["cortes"], doc["spent"]["calls"] = 2, 31
        self.shows("Agente · Cortes · corrección 2 de 3 · Claude va a seguir · 31 de 90 consultas", "pause")
        self.d.launch("propuesta", "h", {}, lambda _id: None)
        self.shows("Claude propone los cortes", "pause", "cancel")
        self.shows("Falta decir quién sale en cada cámara", "pause", "cancel", "cameras", waiting=True)
        doc["jobs"]["main"], doc["waiting"] = None, False
        self.shows("Esperando a que empiece tu agente", "pause", "takeover", driver="externo")
        doc["driver"] = "propio"
        until = time.mktime(time.localtime()[:3] + (23, 58, 0, 0, 0, -1))
        self.w.codex.catalogs["codex"] = {"modelo-a": ["high"]}
        self.shows("Límite de uso de Claude. Sigue solo a las 23:58", "pause", "other", status="limite", limit={"until": until})
        self.assertEqual(self.d.other, {"agent": "codex", "model": "modelo-a", "effort": "high"})
        options = [{"id": "ampliar", "text": "Ampliar 30 consultas"}]
        self.shows("ha usado 90", "more", "export", "stop", status="pregunta",
                   question={"kind": "tope", "text": "El encargo ha usado 90.", "options": options})
        self.shows("quién sale", "stop", "cameras", waiting=True,
                   question={"kind": "camaras", "text": "Falta que digas quién sale en cada cámara.", "options": []})
        self.shows("En pausa. La app se cerró.", "resume", "hide", status="pausado", why="La app se cerró.", waiting=False)
        for why in (GONE["claude"], "Inicia sesión en Claude para usar tu cuenta desde Transcriptor."):  # Del turno o de un trabajo.
            self.shows("En pausa", "connect", "hide", why=why)
        atomic_write_json(self.d.folder / "antes.json", {"session": "s1", "words": "w1", "docs": {}})
        self.shows("Terminado", "hide", "undo", status="terminado", why="")
        doc["exports"]["episodio"] = {"path": "/x.xml"}
        self.shows("Exportado", "hide", "undo", "finder")

    def test_hiding_it_only_works_when_it_has_stopped(self):
        doc = self.begin()
        doc["seen"] = True
        self.assertTrue(self.d.shown)
        self.d.pause()
        self.d.hide()
        self.assertFalse(self.d.shown)
        self.assertTrue(agent_run.load(self.d.folder)["seen"])

    def test_the_points_to_listen_to_have_their_place(self):
        doc = self.begin(gates=["preparar"])
        item = {"ref": "w2-3", "first": 2, "last": 3, "title": "Corte", "reason": "Suena justo."}
        agent_run.close_gate(doc, "cortes", "c", "", [item])
        doc["exits"].append({"phase": "pausas", "items": [{**item, "ref": "P1", "first": 90, "last": 91}]})
        words = [{"t_ini": float(n), "t_fin": n + 0.5} for n in range(4)]
        with patch.object(agent_ui.premiere_json, "words", return_value=words) as read:
            self.assertEqual(self.d.points(), [{"ref": "w2-3", "t": 1.0, "end": 2.5, "title": "Corte", "detail": "Suena justo."}])
            self.d.points()
            read.assert_called_once()
        self.d.tick()
        self.w.review_list.refresh.assert_called_once()

    def test_the_person_is_called_when_she_is_needed(self):
        doc = self.begin(gates=["preparar"])
        with patch.object(agent_run, "step", return_value=None):
            for status in ("pregunta", "pausado", "terminado"):
                doc.update(status=status, question={"kind": "tope", "text": "", "options": []})
                self.d.tick()
                self.d.tick()
        self.assertEqual(self.said, [agent_ui.NOTES[k] for k in ("pregunta", "pausado", "terminado")])

    def test_the_diary_reads_as_sentences(self):
        rows = (
            ("orquestador", "orden", {"tool": "pedir_correccion", "job": "t-1", "text": "Recupera la\npregunta"},
             "Pide una corrección: «Recupera la pregunta»"),
            ("orquestador", "juicio", {"ref": "w1-2", "verdict": "mal", "reason": "Falta la pregunta"},
             "No le convence w1-2: Falta la pregunta"),
            ("orquestador", "juicio", {"ref": "w1-2", "verdict": "bien", "reason": "Sobra"}, ""),
            ("app", "puerta", {"pass": False, "faults": ["sin_juicio", "sin_leer"]},
             "Devuelta: quedan cortes sin juzgar y queda episodio por leer."),
            ("app", "puerta", {"pass": True, "faults": []}, "Cortes: aprobado."),
            ("app", "aviso", {"kind": "propuesta", "result": "terminado", "text": "62 cortes"}, "62 cortes."),
            ("app", "turno", {"n": 5, "end": "red", "tokens": 9120, "agent": "claude", "model": "m"},
             "Turno 5 de Claude · sin conexión · 9.120 tokens."),
            ("persona", "pregunta", {"answer": "ampliar"}, "Ampliaste el tope."),
            ("app", "salida", {"phase": "cortes", "items": 2}, "La app cierra cortes. 2 puntos para escuchar."),
            ("persona", "cambio", {"docs": ["trims"], "undone": True, "reopened": []}, "Se deshizo lo del agente."),
        )
        for who, kind, data, text in rows:
            self.assertEqual(agent_ui.phrase({"who": who, "type": kind, "phase": "cortes", "data": data}), text)

    def test_every_rule_of_the_gates_has_its_words(self):
        from agent_gates import RULES
        from mcp_catalog import TOOLS

        self.assertEqual(set(agent_ui.MISSING), set(RULES))
        self.assertEqual(set(agent_ui.ORDERS), {name for name, tool in TOOLS.items() if tool.kind in "TE"})

    def test_what_is_copied_points_to_the_launcher_of_this_app(self):
        path = str(self.state / mcp_server.COMMAND)
        claude, codex, desktop = (row[2] for row in agent_ui.commands())
        self.assertEqual(claude, f'claude mcp add --scope user transcriptor -- "{path}"')
        self.assertEqual(codex, f'codex mcp add transcriptor -- "{path}"')
        self.assertEqual(json.loads(desktop)["mcpServers"]["transcriptor"]["command"], path)


if __name__ == "__main__":
    unittest.main()
