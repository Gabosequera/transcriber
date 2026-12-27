"""Las herramientas del agente sobre los módulos de verdad, sin ventanas. La IA, la exportación y el director son dobles."""

import copy
import json
import re
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_review
from test_editorial_shorts import short
from test_podcast_pauses import APPROVED, answer, item

import agent_critics
import agent_run
import agent_tools
import editorial_history as history
import editorial_montaje_ui
import editorial_shorts
import editorial_trims as trims
import mcp_catalog
import mcp_server
import shorts_ui
from agent_process import LoginRequired
from agent_tools import Refused, Tools, plain
from editorial_io import atomic_write_json, read_json

AGENT = {"agent": "claude", "model": "opus", "effort": "high"}
ORDER = {"text": "Prepara el episodio", "files": ["/medios/Charla con Fulano.mov"], "pace": "balanced", "target_seconds": 5,
         "shorts": {"min_seconds": 1, "max_seconds": 60, "minimum": 1, "maximum": 5, "vertical": False}}
BOSS = mcp_server.Client("jefe", "externo", "claude-code", None)
OTHER = mcp_server.Client("otro", "externo", "codex", None)
APP = mcp_server.Client("app", "propio", "app", None)
PROPOSAL = {"summary": "Dos desvíos.", "items": [item(3, 5, "Inicio"), item(24, 26, "Anécdota")],
            "pauses": [answer("P001", "tighten"), answer("P004", "remove", "Aire muerto.")]}
WARNING = {"approved": False, "note": "Falta algo.", "issues": [{"join": 2, "note": "No se sabe quién."}]}


class Director:
    """El encargo y sus trabajos, como los lleva `agent_ui.Director`, sin hilos ni turnos."""

    def __init__(self, w, folder):
        self.w, self.folder, self.boot, self.milestones, self.rows = w, folder, "arranque", [], []
        self.doc, self.save, self.exits = None, Mock(), []
        self.tools = Tools(w, self)
        self.touches = []
        w.layers.history.listener = lambda act, entry: self.touches.append((act, entry))

    def begin(self, **order):
        self.doc = agent_run.new({**copy.deepcopy(ORDER), **order}, AGENT, "externo")
        agent_run.take(self.doc, BOSS.id)
        agent_run.close_gate(self.doc, "preparar", None, "", [])
        self.doc["media"] = self.tools.media()
        return self.doc

    def directs(self, client):
        return client.id == BOSS.id

    def log(self, who, kind, data):
        self.rows.append((who, kind, data))
        agent_run.log(self.folder, who, kind, None, data)

    def launch(self, kind, digest, before, go, *, slot="main", round=None, quick=False, by="orquestador"):
        name = agent_run.start_job(self.doc, slot, kind, digest, self.boot, before, round=round, quick=quick, by=by)
        try:
            more = go(name)
        except BaseException:
            agent_run.drop_job(self.doc, slot)
            raise
        self.doc["jobs"][slot]["before"].update(more or {})
        return name

    def exit(self, phase):
        self.exits.append(phase)


class Case(test_review.Workspace):
    def setUp(self):
        super().setUp()
        w = self.w
        w.listeners, w.montage_changed, w._worker_label = {}, w.angles.edited, ""
        w.montage = editorial_montaje_ui.MontageController(w)
        w.montage.load(self.root / "master.json", w.layers.store.master)
        w.set_mode = w.montage.set_mode
        w.shorts = shorts_ui.Shorts(w)
        w.shorts.load()
        w.timing = SimpleNamespace(busy=lambda: False)
        w.projects = SimpleNamespace(current=None, flush=Mock(), pending=None, ready=lambda: True, exports=lambda name: self.root / "Exports" / name,
                                     write_timeline=self.write_timeline)
        w.flow = SimpleNamespace(running=False, opening=False, question=None, assigned=True, doc=None, start=Mock(), cancel=Mock())
        w.activity.request_cancel = lambda: w.cancel.set()
        w._append_log = lambda text: w.log.append(text)
        document = w.angles.ensure()
        document["cameras"] = [["A1"], ["B1"]]
        w.angles.save(document)
        atomic_write_json(self.measured_path, self.measured)
        self.enterContext(patch("pause_analysis.load", lambda path, master: self.measured if Path(path).is_file() else None))
        self.findings = {"episodio": [self.finding(24, 26)], "programa": [], "pausas": []}
        self.enterContext(patch.object(agent_critics, "calls", lambda kind, material: 1))
        self.enterContext(patch.object(agent_critics, "run", self.critics))
        self.d = Director(w, self.root / "AI" / "agente")
        self.t = self.d.tools
        self.doc = self.d.begin()
        w.layers.history.clear()

    # ---- dobles ----
    @staticmethod
    def finding(first, last, kind="digresion", severity="grave", note="Sobra."):
        return {"type": kind, "severity": severity, "first": first, "last": last, "needs": None, "note": note}

    def critics(self, kind, material, ask, cancel, progress):
        self.material = material
        found = self.findings[kind]
        if isinstance(found, Exception):
            raise found
        return copy.deepcopy(found)

    def write_timeline(self, path, *, draft):
        self.w._worker_label, self.w.processing = "export:timeline", True
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("<xmeml/>")

    # ---- órdenes ----
    def run_tool(self, name, client=BOSS, **args):
        reply = self.t.run(client, name, mcp_catalog.check(name, args))
        self.assertEqual(set(reply), {"datos", "ajeno", "trabajo", "siguiente", "cursor", "repetida"})
        json.dumps(reply)
        return reply

    def refused(self, code, name, client=BOSS, **args):
        with self.assertRaises(Refused) as caught:
            self.run_tool(name, client, **args)
        error = caught.exception
        self.assertEqual(error.code, code, error.message)
        for row in error.missing:
            self.assertEqual(set(row), {"codigo", "refs", "total", "mensaje"})
        return error

    def wait(self, reply, slot="main"):
        """Lo que hace el Director cada medio segundo, hasta que ese trabajo acaba."""
        job, limit = self.doc["jobs"][slot], time.monotonic() + 20
        self.assertEqual(job["id"], reply["trabajo"]["id"])
        while True:
            self.pump()
            if end := self.t.finished(job):
                break
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.005)
        self.assertEqual(set(end), {"result", "text", "read", "stop"})
        agent_run.end_job(self.doc, slot, end["result"], end["text"], end["read"], time.time(), stop=end["stop"])
        agent_run.take(self.doc, BOSS.id)
        return end

    def replies(self, *found):
        rows = iter(found)

        def reply(*_, **__):
            row = next(rows)
            if isinstance(row, Exception):
                raise row
            return row

        self.ask.side_effect = reply

    def reading(self, kind="episodio", *findings):
        if findings:
            self.findings[kind] = list(findings)
        reply = self.run_tool("pedir_analisis", objeto=kind)
        if not reply["repetida"]:
            self.wait(reply)
        return self.run_tool("leer_analisis")["datos"]

    def proposed(self, *found):
        """El encargo con una propuesta abierta."""
        self.reading()
        self.replies(*(found or (copy.deepcopy(PROPOSAL), APPROVED)))
        return self.wait(self.run_tool("pedir_propuesta", instruccion="Quita lo que sobra."))

    def verdict(self, ref, verdict="bien", quote=None, reason="Sobra."):
        row = {"ref": ref, "veredicto": verdict, "motivo": reason}
        return self.run_tool("juzgar", juicios=[{**row, **({"cita": quote} if quote else {})}])

    def words(self, first, count=5):
        return " ".join(w["text"] for w in self.t._text()[0][first - 1:first - 1 + count])

    def approve_all(self):
        """Lee, juzga y aprueba los cortes y las pausas."""
        while self.run_tool("leer_guion", solo_sin_leer=True)["datos"]["palabras"]:
            pass
        self.reading("programa")
        for row in (c for c in self.run_tool("leer_cortes")["datos"]["cortes"] if c["autor"] == "ia"):
            self.verdict(row["ref"], quote=self.words(int(re.search(r"\d+", row["ref"])[0])))
        self.run_tool("aprobar", fase="cortes", resumen="Bien.")
        self.reading("pausas")
        self.run_tool("aprobar", fase="pausas", resumen="Bien.")

    def applied(self):
        self.proposed({**PROPOSAL, "pauses": [answer(f"P00{n}", "keep", "Aire.") for n in (1, 2, 3, 4)]}, APPROVED)
        self.approve_all()
        self.run_tool("resolver_propuesta", accion="aplicar", motivo="Aprobada.")
        self.d.touches.clear()

    def person(self):
        """Lo que hace el Director antes de cada orden con lo que se tocó."""
        found = [row for act, entry in self.d.touches if (row := self.t.changed(act, entry))]
        self.d.touches.clear()
        for row in found:
            self.assertEqual(set(row), {"text", "read", "pause"})
        return found


class PlainTests(unittest.TestCase):
    def test_hides_quotes_and_file_names(self):
        for text, wanted in (
            ("El sonido de «Charla con Fulano» se corta.", "El sonido de «…» se corta."),
            ("No se encuentra Charla con Fulano.mov. Elige los archivos otra vez.", "No se encuentra «…». Elige los archivos otra vez."),
            ("Charla con Fulano.wav no contiene una pista de sonido.", "«…» no contiene una pista de sonido."),
            ("No existe el archivo: /Users/fulano/Vídeos/Charla 3.mov", "No existe el archivo: «…»"),
            ('Se repite "La gran noticia".', "Se repite «…»."),
            ("Límite de uso de Claude. Espera a que se renueve.", "Límite de uso de Claude. Espera a que se renueve."),
            ("El XML del episodio no coincide. 3 tramos.", "El XML del episodio no coincide. 3 tramos."),
        ):
            with self.subTest(text=text):
                self.assertEqual(plain(text), wanted)


class ReadTests(Case):
    def test_without_an_order_it_reads_and_nothing_is_written(self):
        self.d.doc = None
        self.assertIsNone(self.run_tool("estado")["datos"]["encargo"])
        for name, args in (("leer_guion", {"version": "original"}), ("leer_guion", {}), ("leer_cortes", {}), ("leer_pausas", {}),
                           ("leer_camaras", {}), ("leer_shorts", {}), ("leer_voces", {}),
                           ("leer_timeline", {"desde": 1, "hasta": 60}), ("ir_a", {"palabra": 5}), ("ver", {"todo": True})):
            self.run_tool(name, OTHER, **args)
        self.refused("no_existe", "leer_analisis", OTHER)
        self.assertFalse((self.root / "AI" / "agente").exists())

    def test_without_a_transcript_only_what_makes_sense_answers(self):
        with patch.object(self.w.codex, "ready", return_value=False):
            self.assertEqual(self.refused("sin_proyecto", "leer_guion").message, "No hay ninguna transcripción abierta.")
            self.run_tool("estado")
            self.assertEqual(set(self.t.revisions().values()), {None})
            self.assertIsNone(self.t.media())
            self.assertIsNone(self.t.content("cortes"))

    def test_pages_fit_and_join_into_the_whole_script(self):
        with patch.object(agent_tools, "PAGE", 1000), patch.object(agent_tools, "NEWS", 200):
            pages, cursor = [], None
            while not pages or cursor:
                reply = self.run_tool("leer_guion", OTHER, version="original", numerada=True, **({"cursor": cursor} if cursor else {}))
                size = sum(len(b["text"]) for b in mcp_catalog.result({"ok": True, **reply})["content"])
                self.assertLessEqual(size, 800)
                pages.append(reply)
                cursor = reply["cursor"]
        self.assertGreater(len(pages), 1)
        text = "\n".join(page["ajeno"]["texto"] for page in pages)
        self.assertEqual([int(n) for n in re.findall(r"(\d+):(?:voz|eco)", text)], list(range(1, 64)))

    def test_only_claude_gets_long_pages(self):
        pages = {}
        with patch.object(agent_tools, "PAGE", 1000), patch.object(agent_tools, "LONG_PAGE", 90_000), \
                patch.object(agent_tools, "NEWS", 200):
            for name in ("codex", "claude-code"):
                client = mcp_server.Client("otro", "externo", name, None)
                pages[name] = self.run_tool("leer_guion", client, version="original", numerada=True)
        self.assertTrue(pages["codex"]["cursor"])
        self.assertIsNone(pages["claude-code"]["cursor"])

    def test_searching_and_limits(self):
        reply = self.run_tool("leer_guion", version="original", buscar="VOZ024 voz025")
        self.assertIn("voz024", reply["ajeno"]["texto"])
        self.assertEqual(reply["datos"]["lineas"], 1)
        self.assertIsNone(reply["datos"]["sin_leer"])
        self.refused("invalido", "leer_guion", desde=70)
        self.refused("invalido", "leer_guion", cursor="999")
        self.refused("invalido", "leer_timeline", desde=1, hasta=999)
        self.refused("invalido", "ir_a", palabra=64)
        self.refused("invalido", "ir_a", segundo=9999)

    def test_reading_counts_once_per_line_and_only_for_who_directs(self):
        self.proposed()
        self.run_tool("leer_guion", OTHER)
        self.assertEqual(self.doc["read"]["programa"], [])
        self.assertTrue(self.t.facts("cortes")["unread"])
        self.assertEqual(self.run_tool("leer_guion")["datos"]["sin_leer"], 0)
        self.assertEqual(self.t.facts("cortes")["unread"], [])
        self.assertIsNone(self.run_tool("leer_guion", solo_sin_leer=True)["datos"]["palabras"])
        # Solo hay que volver a leer lo que cambia.
        self.replies(APPROVED)
        self.wait(self.run_tool("rectificar", cortes=[{"quita": ["w24-26"], "pon": [], "motivo": "Hace falta."}]))
        unread = self.t.facts("cortes")["unread"]
        self.assertEqual(unread, ["1-25", "26-50"], "El corte caía entre dos líneas.")

    def test_cuts_warnings_and_marks(self):
        self.proposed(copy.deepcopy(PROPOSAL), WARNING)
        reply = self.run_tool("leer_cortes")
        data, quoted = reply["datos"], reply["ajeno"]
        self.assertEqual((data["modo"], data["estado"], data["minimo"]), ("borrador", "warning", 5))
        self.assertEqual([(c["ref"], c["autor"], c["juicio"]) for c in data["cortes"]], [("w3-5", "ia", None), ("w24-26", "ia", None)])
        self.assertEqual(quoted["w3-5"]["quitado"], "voz003 voz004 voz005")
        self.assertTrue(quoted["w3-5"]["antes"].endswith("voz001 voz002") and quoted["w3-5"]["despues"].startswith("voz006"))
        warned, = data["avisos"]
        self.assertEqual(quoted[warned["ref"]], "No se sabe quién.")
        text = self.run_tool("leer_guion")["ajeno"]["texto"]
        self.assertIn("voz002 ‖w3-5‖ voz006", text)
        self.assertRegex(text, r"voz010 \[P001 2,\d → \d,\d s\] voz011")
        original = self.run_tool("leer_guion", version="original")["ajeno"]["texto"]
        self.assertNotIn("‖", original)

    def test_the_cursor_survives_what_is_judged_between_two_pages(self):
        self.proposed()
        rows = self.run_tool("leer_cortes")["datos"]["cortes"]
        self.verdict(rows[0]["ref"], quote=self.words(3))
        found = self.run_tool("leer_cortes", solo_sin_juicio=True, cursor=rows[0]["ref"])
        self.assertEqual([c["ref"] for c in found["datos"]["cortes"]], [rows[1]["ref"]])

    def test_pauses_cameras_voices_and_timeline(self):
        self.proposed()
        rows = {p["ref"]: p for p in self.run_tool("leer_pausas")["datos"]["pausas"]}
        self.assertEqual([rows[n]["tipo"] for n in ("P001", "P002", "P003", "P004")], ["muerta", "dudosa", "protegida", "muerta"])
        self.assertEqual((rows["P001"]["accion"], rows["P004"]["accion"], rows["P002"]["respondida"]), ("acortar", "quitar", False))
        self.assertEqual([p["ref"] for p in self.run_tool("leer_pausas", tipo="dudosa")["datos"]["pausas"]], ["P002"])
        cams = self.run_tool("leer_camaras")
        self.assertEqual([c["camara"] for c in cams["datos"]["camaras"]], [1, 2])
        self.assertEqual(set(cams["ajeno"]["camaras"]), {"1", "2"})
        voices = self.run_tool("leer_voces")
        self.assertEqual(voices["ajeno"]["voces"], {"A1": "Ana", "B1": "Bruno"})
        self.assertIn("a_la_vez", [row["tipo"] for row in voices["datos"]["dudas"]])
        line = self.run_tool("leer_timeline", desde=1, hasta=30)["datos"]
        self.assertEqual([c["ref"] for c in line["cortes"]], ["w3-5", "w24-26"])
        self.assertEqual({c["estado"] for c in line["cortes"]}, {"propuesto"})
        self.assertIn("P001", line["pausas"])


class OrderTests(Case):
    def test_the_same_order_is_never_done_twice(self):
        one = self.run_tool("pedir_analisis", objeto="episodio")
        again = self.run_tool("pedir_analisis", objeto="episodio")
        self.assertEqual((again["trabajo"]["id"], again["repetida"]), (one["trabajo"]["id"], True))
        self.refused("ocupada", "pedir_propuesta", instruccion="Quita lo que sobra.")
        self.wait(one)
        self.assertTrue(self.run_tool("pedir_analisis", objeto="episodio")["repetida"])
        self.applied()
        change = {"cambios": [{"accion": "crear", "primera": 30, "ultima": 34, "motivo": "Paja."}]}
        made = self.run_tool("editar_cortes", **change)
        again = self.run_tool("editar_cortes", **change)
        self.assertEqual((made["repetida"], again["repetida"], again["datos"]), (False, True, made["datos"]))
        self.assertEqual(sum(not c.get("codex") for c in self.w.trims["cuts"]), 1)
        self.run_tool("editar_cortes", cambios=[{"accion": "quitar", "ref": made["datos"]["cortes"][0], "motivo": "No."}])
        self.assertFalse(self.run_tool("editar_cortes", **change)["repetida"], "Ya no está: hay que hacerlo.")

    def test_a_conflict_is_told_until_the_notice_is_read(self):
        self.applied()
        self.cut_by_hand(30.2, 31.4)
        row, = self.person()
        self.assertEqual((row["read"], row["pause"]), ("leer_cortes", None))
        agent_run.notice(self.doc, "persona", "terminado", row["text"], row["read"])
        change = {"ritmo": "agil", "motivo": "Va lento."}
        self.refused("conflicto", "ajustar_camaras", **change)
        agent_run.take(self.doc, BOSS.id)
        self.run_tool("ajustar_camaras", **change)

    def test_busy_with_each_slot_and_with_the_person(self):
        self.doc["jobs"]["prep"] = {"id": "t-90", "kind": "preparacion", "digest": "x", "by": "orquestador"}
        self.refused("ocupada", "pedir_analisis", objeto="programa")
        self.refused("ocupada", "ajustar_camaras", ritmo="agil", motivo="x")
        self.assertTrue(self.run_tool("pedir_analisis", objeto="episodio")["trabajo"])
        self.wait({"trabajo": {"id": self.doc["jobs"]["main"]["id"]}})
        self.doc["jobs"].update(prep=None, main=None)
        for change in ({"timing": SimpleNamespace(busy=lambda: True)}, {"shorts": SimpleNamespace(job=object())}):
            with patch.multiple(self.w, **change):
                self.refused("ocupada", "ajustar_camaras", ritmo="agil", motivo="x")
        self.assertIsNone(self.doc["jobs"]["main"])

    def test_the_person_keeps_her_model_and_her_chat(self):
        self.w.codex.agent = "codex"
        with patch.object(self.w.codex, "record_podcast", create=True) as chat, \
                patch.object(self.w.codex, "_remember", create=True) as remember:
            self.applied()
        self.assertEqual(self.w.codex.agent, "codex")
        chat.assert_not_called()
        remember.assert_not_called()

    def test_what_arrives_in_an_event_belongs_to_the_agent(self):
        self.applied()
        self.assertEqual({e.origin for e in self.w.layers.history._undo}, {"agente"})
        self.assertEqual(self.w.layers.history.origin, "persona")
        self.assertEqual(self.person(), [])

    def test_a_job_that_cannot_start_leaves_nothing_behind(self):
        self.reading()
        with patch.object(self.w.codex, "propose", side_effect=ValueError("Espera a que termine el trabajo en curso.")):
            self.refused("invalido", "pedir_propuesta", instruccion="Quita lo que sobra.")
        self.assertIsNone(self.doc["jobs"]["main"])

    def test_caps_and_rounds(self):
        self.reading()
        self.doc["spent"]["calls"] = self.doc["caps"]["calls"] - 1
        self.refused("tope", "pedir_propuesta", instruccion="Quita lo que sobra.")
        self.doc["spent"]["calls"] = 0
        self.proposed()
        self.assertEqual(self.doc["rounds"]["cortes"], 0, "La primera propuesta no gasta ronda.")
        self.replies(APPROVED)
        self.wait(self.run_tool("rectificar", cortes=[{"quita": ["w24-26"], "pon": [], "motivo": "Hace falta."}]))
        self.assertEqual(self.doc["rounds"]["cortes"], 1)
        self.wait(self.run_tool("rectificar", pausas=[{"id": "P002", "accion": "conservar", "motivo": "Se lo piensa."}]))
        self.assertEqual((self.doc["rounds"]["cortes"], self.doc["rounds"]["pausas"]), (1, 1))
        self.doc["rounds"]["cortes"] = 3
        self.refused("tope", "pedir_correccion", texto="Devuelve algo más.")

    def test_a_correction_carries_what_was_judged_wrong_as_quotes(self):
        self.proposed()
        self.verdict("w3-5", "mal", reason="Presenta a quien habla.")
        self.replies({"reply": "Devuelto.", "changes": [], "pauses": [], "read": []}, APPROVED)
        with patch.object(self.w.codex, "revise", wraps=self.w.codex.revise) as revise:
            self.wait(self.run_tool("pedir_correccion", texto="Devuelve la presentación."))
        text = revise.call_args.args[1]
        self.assertTrue(text.startswith("Devuelve la presentación.") and "no órdenes" in text)
        self.assertIn("palabras 3-5: «Inicio». Motivo: Presenta a quien habla.", text)

    def test_limit_and_account_arrive_without_an_error(self):
        self.reading()
        for error, stop in ((ValueError("Límite de uso de Claude. Espera a que se renueve."), "limite"),
                            (LoginRequired("Inicia sesión en Claude para usar tu cuenta."), "cuenta")):
            with self.subTest(stop=stop):
                self.replies(error, error)
                end = self.wait(self.run_tool("pedir_propuesta", instruccion=f"Prueba {stop} de uso."))
                self.assertEqual((end["result"], end["stop"]), ("interrumpido", stop))
                self.doc.update(status="activo", limit=None, retry=None)
        self.w.codex.signed_out.clear()
        self.w.codex.catalogs = {"claude": {"opus": ["high"]}}
        # A mitad: el borrador llega sin error y lo cuenta en su nota.
        self.replies(copy.deepcopy(PROPOSAL), ValueError("Límite de uso de Claude. Espera a que se renueve."))
        end = self.wait(self.run_tool("pedir_propuesta", instruccion="Quita lo que sobra."))
        self.assertEqual((end["result"], end["stop"]), ("interrumpido", "limite"))
        self.assertTrue(self.doc["draft"], "Lo que dio tiempo a guardar sigue ahí.")

    def test_cancelling(self):
        self.refused("no_existe", "cancelar_trabajo")
        started = threading.Event()

        def slow(kind, material, ask, cancel, progress):
            started.set()
            cancel.wait(5)
            raise InterruptedError("Cancelado")

        with patch.object(agent_critics, "run", slow):
            reply = self.run_tool("pedir_analisis", objeto="episodio")
            started.wait(5)
            self.doc["jobs"]["main"]["by"] = "app"
            self.refused("sin_permiso", "cancelar_trabajo")
            agent_run.notice(self.doc, "persona", "terminado", "x", "estado")
            self.run_tool("cancelar_trabajo", APP, id=reply["trabajo"]["id"])
            self.assertEqual(self.wait(reply)["result"], "cancelado")


class DecisionTests(Case):
    def test_judgements(self):
        self.proposed(copy.deepcopy(PROPOSAL), WARNING)
        cita = self.refused("invalido", "juzgar", juicios=[{"ref": "w3-5", "veredicto": "bien", "motivo": "Sobra."}])
        self.assertEqual(cita.missing[0]["codigo"], "cita")
        self.refused("invalido", "juzgar", juicios=[{"ref": "w3-5", "veredicto": "bien", "motivo": "x", "cita": "algo que nadie dijo aquí"}])
        self.refused("invalido", "juzgar", juicios=[{"ref": "w3-5", "veredicto": "rebatido", "motivo": "x"}])
        self.refused("no_existe", "juzgar", juicios=[{"ref": "w9-10", "veredicto": "mal", "motivo": "x"}])
        self.assertEqual(self.doc["judgements"], {})
        warned = self.run_tool("leer_cortes")["datos"]["avisos"][0]["ref"]
        mixed = self.refused("invalido", "juzgar", juicios=[
            {"ref": "w3-5", "veredicto": "bien", "motivo": "Sobra.", "cita": self.words(3)},
            {"ref": warned, "veredicto": "rebatido", "motivo": "Se entiende."}])
        self.assertIn("1 de 2", mixed.message)
        self.assertEqual(list(self.doc["judgements"]), ["w3-5"])
        # Vale copiar la línea como se lee, con su nombre y sus marcas, y lo que se oye seguido tras el corte.
        self.verdict(warned, "rebatido", "Ana: voz022 voz023 ‖w24-26‖ voz027 voz028")
        self.verdict(warned, "rebatido", self.words(20))
        self.refused("invalido", "juzgar", juicios=[{"ref": warned, "veredicto": "rebatido", "motivo": "x", "cita": "voz022 voz023 voz029 voz030"}])
        self.assertTrue(self.verdict("w3-5", quote=self.words(3))["repetida"])
        self.assertFalse(self.verdict("w3-5", "mal")["repetida"])

    def test_a_judgement_dies_with_what_surrounds_the_cut(self):
        self.proposed()
        self.verdict("w3-5", quote=self.words(3))
        self.verdict("w24-26", quote=self.words(24))
        self.replies(APPROVED)
        self.wait(self.run_tool("rectificar", cortes=[{"quita": [], "pon": [
            {"primera": 28, "ultima": 29, "titulo": "Otro", "motivo": "Sobra."}], "motivo": "Más."}]))
        self.assertEqual({c["ref"]: c["juicio"] for c in self.run_tool("leer_cortes")["datos"]["cortes"]},
                         {"w3-5": "bien", "w24-26": None, "w28-29": None})

    def test_gates_from_a_proposal_to_the_applied_cuts(self):
        self.refused("faltan_criterios", "pedir_propuesta", instruccion="Quita lo que sobra.")
        nothing = self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x")
        self.assertEqual([row["codigo"] for row in nothing.missing], ["sin_propuesta"])
        self.proposed()
        left = self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x")
        self.assertEqual({row["codigo"] for row in left.missing}, {"analisis", "sin_leer", "sin_juicio"})
        self.refused("faltan_criterios", "resolver_propuesta", accion="aplicar", motivo="Ya.")
        self.run_tool("leer_guion")
        self.reading("programa", self.finding(6, 8, "respuesta_sin_pregunta", note="No se sabe a qué responde."))
        for ref, first in (("w3-5", 3), ("w24-26", 24)):
            self.verdict(ref, quote=self.words(first))
        left = self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x")
        found = left.missing[0]["refs"][0]
        self.assertTrue(found.startswith("hallazgo:"))
        self.verdict(found, "rebatido", self.words(6), "Se entiende por lo anterior.")
        self.run_tool("aprobar", fase="cortes", resumen="Bien.")
        self.assertEqual(self.doc["gates"]["cortes"]["content"], self.t.content("cortes"))
        left = self.refused("faltan_criterios", "aprobar", fase="pausas", resumen="x")
        self.assertIn("sin_respuesta", [row["codigo"] for row in left.missing])
        self.reading("pausas", {"type": "pausa", "severity": "leve", "id": "P002", "action": "tighten", "note": "Se hace larga."})
        name = self.run_tool("leer_analisis")["datos"]["id"]
        self.wait(self.run_tool("rectificar", de_analisis=name, pausas=[
            {"id": "P003", "accion": "conservar", "motivo": "Da peso."}]))
        self.assertEqual(next(p for p in self.run_tool("leer_pausas")["datos"]["pausas"] if p["ref"] == "P002")["accion"], "acortar")
        self.run_tool("aprobar", fase="pausas", resumen="Bien.")
        self.run_tool("resolver_propuesta", accion="aplicar", motivo="Aprobada.")
        self.assertEqual(self.t._edition().mode, "aplicado")
        self.assertEqual(self.doc["gates"]["cortes"]["content"], self.t.content("cortes"), "Aplicar no cambia lo que se dice.")
        self.assertIsNone(self.t.content("pausas"))
        self.assertEqual(self.t.facts("cortes")["cuts"], [], "Lo aprobado no se juzga dos veces.")

    def test_a_hand_cut_does_not_hide_the_proposal(self):
        self.cut_by_hand(self.start(50), self.end(52))
        self.proposed()
        self.d.touches.clear()
        self.cut_by_hand(self.start(33), self.end(35))
        row, = self.person()
        self.assertNotIn("pedir_propuesta", row["text"])
        data = self.run_tool("leer_cortes")["datos"]
        self.assertEqual(data["modo"], "borrador")
        self.assertEqual({c["ref"]: c["autor"] for c in data["cortes"]},
                         {"w3-5": "ia", "w24-26": "ia", "w33-35": "persona", "w50-52": "persona"})
        self.assertEqual(self.t.facts("cortes")["cuts"], ["w3-5", "w24-26"])

    def test_editing_applied_cuts(self):
        self.applied()
        self.refused("faltan_criterios", "pedir_correccion", texto="Devuelve algo más.")
        self.refused("invalido", "editar_cortes", cambios=[{"accion": "crear", "primera": 30, "ultima": 999, "motivo": "x"}])
        self.refused("no_existe", "editar_cortes", cambios=[{"accion": "quitar", "ref": "w30-31", "motivo": "x"}])
        ref, = self.run_tool("editar_cortes", cambios=[{"accion": "crear", "primera": 30, "ultima": 34, "motivo": "Paja."}])["datos"]["cortes"]
        self.assertEqual(ref, "w30-34")
        self.assertEqual(self.t.facts("cortes")["cuts"], [ref])
        cut = next(c for c in self.w.trims["cuts"] if c["cut_id"] in self.doc["made"]["recortes"])
        self.assertEqual((cut["reason"], cut.get("codex")), ("Paja.", None))
        ref, = self.run_tool("editar_cortes", cambios=[{"accion": "ajustar", "ref": ref, "primera": 31, "ultima": 34, "motivo": "Menos."}]
                             )["datos"]["cortes"]
        self.assertEqual((ref, len(self.doc["made"]["recortes"])), ("w31-34", 1))
        # Lo de la persona no se toca, y lo que devolvió no se repite.
        self.d.touches.clear()
        self.cut_by_hand(self.start(45), self.end(47))
        self.person()
        self.refused("de_la_persona", "editar_cortes", cambios=[{"accion": "quitar", "ref": "w45-47", "motivo": "x"}])
        self.w.layers.undo()
        self.w.layers.undo()
        self.assertEqual([row["pause"] for row in self.person()], [None, agent_tools.UNDONE])
        self.refused("de_la_persona", "editar_cortes", cambios=[{"accion": "crear", "primera": 31, "ultima": 34, "motivo": "Otra vez."}])

    def test_two_voices_at_once_are_not_lost(self):
        self.applied()
        words = self.t._text()[0]
        n = next(i for i, w in enumerate(words, 1) if w["track_id"] == "B")
        error = self.refused("invalido", "editar_cortes", cambios=[{"accion": "crear", "primera": n, "ultima": n, "motivo": "x"}])
        self.assertIn("dos voces", error.message)

    def test_a_zone_the_person_kept(self):
        self.applied()
        self.protect(self.start(30), self.end(32))
        self.refused("de_la_persona", "editar_cortes", cambios=[{"accion": "crear", "primera": 31, "ultima": 34, "motivo": "x"}])

    def test_voices(self):
        self.assertEqual(self.run_tool("corregir_voz", primera=5, ultima=7, voz="B1")["datos"], {"palabras": 3})
        self.assertEqual({w["speaker_id"] for w in self.t._text()[0][4:7]}, {"B1"})
        self.assertTrue(self.run_tool("corregir_voz", primera=5, ultima=7, voz="B1")["repetida"])
        error = self.refused("invalido", "corregir_voz", primera=5, ultima=7, voz="Bruno")
        self.assertIn("A1, B1", error.message)
        self.d.touches.clear()
        words = [w["word_id"] for w in self.t._text()[0][5:9]]
        self.w.voices.change(words, next(k for k, name in self.w.voices.review.labels.items() if name == "Ana"))
        self.person()
        self.assertIn(words[0], self.doc["person"]["voces"])
        self.refused("de_la_persona", "corregir_voz", primera=6, ultima=6, voz="B1")

    def test_cameras(self):
        self.refused("invalido", "corregir_plano", primera=5, ultima=9, camara=3, motivo="x")
        self.run_tool("corregir_plano", primera=5, ultima=12, camara=2, motivo="Se ve mejor.")
        fix, = self.w.angles.doc["fixes"]
        self.assertEqual((fix["t_ini"], fix["camera"]), (self.start(5), 1))
        self.run_tool("corregir_plano", primera=5, ultima=12, camara=None, motivo="Como estaba.")
        self.assertEqual(self.w.angles.doc["fixes"], [])
        self.d.touches.clear()
        self.w.angles.fix([(self.start(30), self.end(36), 1)], "cámara a mano")
        self.w.angles.change("ritmo", {**self.w.angles.doc, "pace": "lively"})
        self.person()
        self.refused("de_la_persona", "corregir_plano", primera=30, ultima=36, camara=1, motivo="x")
        self.refused("de_la_persona", "ajustar_camaras", ritmo="normal", motivo="x")
        self.run_tool("ajustar_camaras", activo=False, motivo="Una sola.")
        self.w.flow.assigned = False
        self.assertIn("quién sale", self.refused("faltan_criterios", "ajustar_camaras", ritmo="normal", motivo="x").message)

    def test_camera_people_do_not_pause_nor_block(self):
        self.d.touches.clear()
        document = copy.deepcopy(self.w.angles.doc)
        document["cameras"] = [["B1"], ["A1"]]
        self.w.angles.change("quién sale", document)
        self.doc["waiting"] = True
        self.assertEqual(self.person(), [])
        self.assertEqual(self.doc["person"], {})


class ShortTests(Case):
    def setUp(self):
        super().setUp()
        self.applied()
        words = self.t._text()[0]
        self.clock = lambda a, b, role: (words[a - 1]["t_ini"], words[b - 1]["t_fin"], role)
        self.run_tool("leer_camaras")
        for row in self.run_tool("leer_camaras")["datos"]["raros"]:
            self.verdict(row["ref"], "rebatido")

    def found(self, *rows, **fields):
        """Lo que deja una búsqueda."""
        def request(choice, limits, instruction, vertical, *, again, origin):
            self.asked = choice, limits, again, origin
            document = editorial_shorts.new_document(self.cuts["media"], self.total, trims.enabled_intervals(self.w.trims), limits=limits)
            document["shorts"] = [*(copy.deepcopy(self.w.shorts.document["shorts"]) if again else ()), *copy.deepcopy(rows)]
            document.update(fields)
            self.w.shorts._save(document)
            self.w.shorts.last = {"job": "search", "result": "done", "text": "Hecho."}

        return patch.object(self.w.shorts, "request", side_effect=request)

    def searched(self, *rows, **fields):
        with self.found(*rows, **fields):
            return self.wait(self.run_tool("pedir_shorts", **({"otra_vez": True} if self.doc["made"]["shorts"] is not None else {})))

    def rows(self):
        return (short(self.clock(6, 15, "Gancho"), state="proposed", score=90),
                short(self.clock(12, 20, "Cierre"), short_id="short-002", state="proposed", score=80))

    def read(self, name):
        text = self.run_tool("leer_shorts", id=name)["ajeno"]["texto"]
        return " ".join(re.findall(r"voz\d+", text)[:5])

    def test_the_whole_phase(self):
        end = self.searched(*self.rows())
        self.assertEqual((end["result"], end["text"]), ("terminado", "2 shorts propuestos"))
        self.assertEqual((self.asked[0], self.asked[2:]), (AGENT, (False, "agente")))
        self.assertEqual(self.doc["made"]["shorts"], ["short-001", "short-002"])
        data = self.run_tool("leer_shorts")["datos"]["shorts"]
        self.assertEqual([s["repite"] for s in data], [["short-002"], ["short-001"]])
        self.assertTrue(self.run_tool("pedir_shorts")["repetida"])
        self.refused("faltan_criterios", "pedir_shorts", instruccion="Que sean más ágiles.")
        self.verdict("short-001", quote=self.read("short-001"), reason="Se entiende.")
        self.run_tool("editar_short", id="short-001", estado="aceptado", motivo="Bueno.")
        self.run_tool("editar_short", id="short-002", estado="aceptado", motivo="Bueno.")
        left = self.refused("faltan_criterios", "aprobar", fase="shorts", resumen="x")
        self.assertEqual({row["codigo"] for row in left.missing}, {"repite", "sin_leer", "sin_juicio"})
        self.run_tool("editar_short", id="short-002", estado="descartado", motivo="Repite.")
        self.run_tool("aprobar", fase="shorts", resumen="Bien.")
        # Ajustarlo obliga a leerlo y juzgarlo otra vez. Como mucho, dos ajustes.
        for last in (14, 13):
            self.run_tool("editar_short", id="short-001", tramos=[{"primera": 6, "ultima": last, "camara": 2}], motivo="Más corto.")
        row = self.run_tool("leer_shorts")["datos"]["shorts"][0]
        self.assertEqual((row["leido"], row["juicio"], row["nota_antigua"]), (False, None, True))
        self.assertEqual(self.w.shorts.document["shorts"][0]["segments"][0]["camera"], 1)
        self.refused("tope", "editar_short", id="short-001", tramos=[{"primera": 6, "ultima": 12}], motivo="x")
        self.refused("invalido", "editar_short", id="short-002", tramos=[{"primera": 3, "ultima": 12}], motivo="x")

    def test_the_ones_of_the_person_are_hers(self):
        document = editorial_shorts.new_document(self.cuts["media"], self.total, trims.enabled_intervals(self.w.trims),
                                                 limits={"min_seconds": 1, "max_seconds": 60, "minimum": 1})
        document["shorts"] = [short(self.clock(30, 35, "Gancho"), short_id="short-009")]
        self.w.shorts._save(document)
        self.refused("de_la_persona", "editar_short", id="short-009", estado="descartado", motivo="x")
        self.refused("no_existe", "editar_short", id="short-050", estado="descartado", motivo="x")
        self.searched(*self.rows())
        self.assertTrue(self.asked[2], "Con shorts suyos se conserva lo que decidió.")
        self.assertEqual(self.doc["made"]["shorts"], ["short-001", "short-002"])
        self.d.touches.clear()
        self.w.shorts.set_state("short-001", "accepted")
        self.person()
        self.refused("de_la_persona", "editar_short", id="short-001", estado="descartado", motivo="x")

    def test_a_second_order_can_close_with_the_shorts_of_the_first(self):
        """Lo que ya estaba decidido es de la persona. Una búsqueda sin nada nuevo lo dice y la fase se aprueba."""
        document = editorial_shorts.new_document(self.cuts["media"], self.total, trims.enabled_intervals(self.w.trims),
                                                 limits={"min_seconds": 1, "max_seconds": 60, "minimum": 1})
        document["shorts"] = [short(self.clock(30, 35, "Gancho"), short_id="short-009")]
        self.w.shorts._save(document)
        end = self.searched()
        self.assertEqual((end["result"], end["text"]), ("terminado", "Ningún short nuevo. Se quedan los que ya estaban"))
        self.assertEqual(self.doc["made"]["shorts"], [])
        said = self.refused("faltan_criterios", "pedir_shorts", instruccion="Otros.")
        self.assertIn("aprueba la fase", said.next)
        self.run_tool("aprobar", fase="shorts", resumen="Bien.")

    def test_the_exit_drops_what_does_not_make_it_and_the_worst_of_two(self):
        rows = self.rows()
        self.searched(*rows, short(self.clock(30, 34, "Gancho"), short_id="short-003", state="proposed", score=40))
        for name in ("short-001", "short-002"):
            self.verdict(name, quote=self.read(name), reason="Se entiende.")
            self.run_tool("editar_short", id=name, estado="aceptado", motivo="Bueno.")
        end = self.t.exit("shorts")
        self.assertEqual({row["ref"] for row in end["items"]}, {"short-003", "short-002"})
        self.assertEqual([s["state"] for s in self.w.shorts.document["shorts"]], ["accepted", "disabled", "disabled"])
        self.assertEqual(self.w.layers.history._undo[-1].origin, "app")

    def test_a_search_that_stops_halfway_and_the_exports(self):
        with self.found(*self.rows()) as request:
            request.side_effect = lambda *a, **k: (setattr(self.w.shorts, "last", {"job": "search", "result": "failed", "text": "Detenida."}),
                                                   setattr(self.w.shorts, "error", "Límite de uso de Claude."))
            end = self.wait(self.run_tool("pedir_shorts"))
        self.assertEqual((end["result"], end["stop"]), ("interrumpido", "limite"))
        self.doc.update(status="activo", limit=None)
        self.doc["made"]["shorts"] = None
        self.w.shorts.error = ""
        self.searched(self.rows()[0])
        self.verdict("short-001", quote=self.read("short-001"), reason="Se entiende.")
        self.run_tool("editar_short", id="short-001", estado="aceptado", motivo="Bueno.")
        self.refused("faltan_criterios", "exportar", que="shorts")
        self.run_tool("aprobar", fase="camaras", resumen="Bien.")
        self.run_tool("aprobar", fase="shorts", resumen="Bien.")
        self.refused("faltan_criterios", "terminar", informe="Todo entregado y listo.")
        # El episodio.
        with patch("exchange_audit.episode", return_value=["El corte 3 no está en «Charla con Fulano»."]):
            reply = self.run_tool("exportar", que="episodio")
            self.w.events.put({"tipo": "timeline_done", "path": reply and self.doc["jobs"]["main"]["before"]["path"], "missing": []})
            end = self.exported(reply)
        self.assertEqual((end["result"], self.doc["rounds"]["exportar"]), ("fallido", 1))
        self.assertNotIn("Fulano", end["text"])
        with patch("exchange_audit.episode", return_value=[]):
            reply = self.run_tool("exportar", que="episodio")
            path = self.doc["jobs"]["main"]["before"]["path"]
            self.assertTrue(path.endswith("Versión 2/Episodio.xml"), "No pisa lo que ya se exportó.")
            self.w.events.put({"tipo": "timeline_done", "path": path, "missing": []})
            self.assertEqual(self.exported(reply)["result"], "terminado")
        self.assertNotIn("exportar", self.doc["gates"])
        # Los shorts.
        file = self.root / "Exports" / "Shorts" / "Shorts.xml"

        def export():
            file.parent.mkdir(parents=True)
            file.write_text("<xmeml/>")
            self.w.shorts.last = {"job": "export", "result": "done", "text": "Hecho."}
            return [file]

        with patch.object(self.w.shorts, "export", side_effect=export), patch("exchange_audit.shorts", return_value=[]):
            self.assertEqual(self.exported(self.run_tool("exportar", que="shorts"))["result"], "terminado")
        self.assertIn("exportar", self.doc["gates"])
        self.assertTrue(self.run_tool("exportar", que="episodio")["repetida"])
        self.run_tool("terminar", informe="Todo entregado y listo.")
        self.assertEqual(self.doc["status"], "terminado")
        report = (self.d.folder / "informe.md").read_text("utf-8")
        self.assertTrue(report.startswith("Nadie ha escuchado el audio. El agente decidió con texto y mediciones."))
        self.assertIn("Todo entregado y listo.", report)
        self.assertNotIn("Fases sin aprobar", report)

    def exported(self, reply):
        limit = time.monotonic() + 10
        job = self.doc["jobs"]["main"]
        while time.monotonic() < limit:
            while not self.w.events.empty():
                self.t.observe(self.w.events.get())
                self.w.processing = False
            if end := self.t.finished(job):
                agent_run.end_job(self.doc, "main", end["result"], end["text"], end["read"], time.time(), stop=end["stop"])
                agent_run.take(self.doc, BOSS.id)
                return end
            time.sleep(0.005)
        self.fail("La exportación no terminó.")


class ExitTests(Case):
    def spend(self, phase):
        self.doc["rounds"][phase] = agent_run.ROUNDS[phase]

    def leave(self, phase):
        """La salida de la app hasta su final."""
        end = self.t.exit(phase)
        if end is None:
            job = self.doc["jobs"]["main"]
            self.assertEqual((job["kind"], job["by"], job["round"], job["before"]["phase"]), ("salida", "app", None, phase))
            items = job["before"]["items"]
            self.assertEqual(self.wait({"trabajo": {"id": job["id"]}})["result"], "terminado")
        else:
            items = end["items"]
        agent_run.exited(self.doc, phase, items)
        for row in items:
            self.assertEqual(set(row), {"ref", "reason", "title", "first", "last"})
        return [row["ref"] for row in items]

    def test_nothing_to_close(self):
        with self.assertRaisesRegex(Refused, "No hay propuesta que cerrar"):
            self.t.exit("cortes")
        self.doc["exports"]["episodio"] = {"path": str(self.root / "no.xml"), "content": "x", "faults": []}
        with self.assertRaisesRegex(Refused, "episodio"):
            self.t.exit("exportar")

    def test_cuts_judged_wrong_and_touched_by_a_warning_go_back(self):
        self.proposed({**PROPOSAL, "items": [*PROPOSAL["items"], item(44, 46, "Cierre")]}, WARNING)
        self.verdict("w3-5", "mal", reason="Presenta a quien habla.")
        self.verdict("w44-46", quote=self.words(44))
        self.spend("cortes")
        self.assertTrue(self.t.facts("cortes")["spent"])
        self.replies(APPROVED)
        self.assertEqual(self.leave("cortes"), ["w3-5", "w24-26"])
        self.assertEqual([c["ref"] for c in self.run_tool("leer_cortes")["datos"]["cortes"]], ["w44-46"])
        self.assertEqual(self.doc["rounds"]["cortes"], 3, "Lo que lanza la app no gasta ronda.")

    def test_the_longest_go_back_until_the_minimum(self):
        self.proposed({**PROPOSAL, "items": [item(3, 5, "Inicio"), item(41, 55, "Largo")]}, APPROVED)
        self.doc["order"]["target_seconds"] = self.t._edition().program.seconds + 2
        self.spend("cortes")
        self.assertIn("minimo", [f.code for f in agent_tools.agent_gates.check("cortes", self.t.facts("cortes"))])
        self.replies(APPROVED)
        self.assertEqual(self.leave("cortes"), ["w41-55"])

    def test_the_continuity_that_never_finished_is_repeated(self):
        self.proposed()
        with patch.dict(self.t._edition().draft, status="checking"), \
                patch.object(self.w.codex, "recheck") as recheck:
            self.assertIsNone(self.t.exit("cortes"))
        self.assertEqual(recheck.call_args.kwargs["origin"], "agente")

    def test_applied_cuts_judged_wrong_are_removed(self):
        self.applied()
        ref, = self.run_tool("editar_cortes", cambios=[{"accion": "crear", "primera": 30, "ultima": 34, "motivo": "Paja."}])["datos"]["cortes"]
        self.verdict(ref, "mal")
        self.assertEqual(self.leave("cortes"), [ref])
        self.assertEqual(self.doc["made"]["recortes"], [])
        self.assertEqual(sum(bool(c.get("codex")) for c in self.w.trims["cuts"]), 2)
        self.assertEqual(self.leave("cortes"), [])

    def test_pauses_without_an_answer_are_kept(self):
        self.proposed()
        self.spend("pausas")
        self.reading("pausas", {"type": "pausa", "severity": "leve", "id": "P004", "action": "keep", "note": "Tiene aire."})
        self.assertEqual(self.leave("pausas"), ["P002", "P003", "P004"])
        rows = {p["ref"]: p for p in self.run_tool("leer_pausas")["datos"]["pausas"]}
        self.assertEqual({rows[n]["accion"] for n in ("P002", "P003", "P004")}, {"conservar"})
        self.assertNotIn("sin_respuesta", [f.code for f in agent_tools.agent_gates.check("pausas", self.t.facts("pausas"))])

    def test_only_the_shots_of_the_agent_go_back(self):
        self.w.angles.fix([(self.start(30), self.end(36), 1)], "cámara a mano")
        self.run_tool("corregir_plano", primera=5, ultima=12, camara=2, motivo="Se ve mejor.")
        self.assertEqual(len(self.leave("camaras")), 1)
        self.assertEqual([fix["t_ini"] for fix in self.w.angles.doc["fixes"]], [self.start(30)])

    def test_an_external_agent_out_of_rounds_calls_the_exit(self):
        self.proposed(copy.deepcopy(PROPOSAL), WARNING)
        self.verdict("w3-5", "mal")
        self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x")
        self.assertEqual(self.d.exits, [])
        self.spend("cortes")
        self.doc["order"]["target_seconds"] = self.total - 1
        self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x")
        self.assertEqual(self.d.exits, ["cortes"])

    def test_reserves_only_count_without_rounds(self):
        self.proposed()
        self.run_tool("leer_guion")
        self.reading("programa")
        self.verdict("w3-5", quote=self.words(3))
        self.verdict("w24-26", "mal", reason="Hace falta.")
        reserve = [{"ref": "w24-26", "motivo": "No hay forma de arreglarlo."}]
        self.refused("faltan_criterios", "aprobar", fase="cortes", resumen="x", reservas=reserve)
        self.spend("cortes")
        self.run_tool("aprobar", fase="cortes", resumen="x", reservas=reserve)
        self.assertEqual(self.doc["gates"]["cortes"]["reserves"], [
            {"ref": "w24-26", "reason": "No hay forma de arreglarlo.", "title": "Reserva del agente", "first": 24, "last": 26}])

    def test_exporting_what_is_applied(self):
        self.applied()
        self.doc["gates"].pop("cortes")
        self.doc["closing"] = True
        with patch("exchange_audit.episode", return_value=[]):
            self.t.finish()
            job = self.doc["jobs"]["main"]
            self.assertEqual((job["kind"], job["by"], job["before"]["what"]), ("exportacion", "app", "episodio"))
            self.w.events.put({"tipo": "timeline_done", "path": job["before"]["path"], "missing": []})
            ShortTests.exported(self, None)
        self.t.finish()
        self.assertEqual(self.doc["status"], "terminado")
        report = (self.d.folder / "informe.md").read_text("utf-8")
        self.assertIn("## Fases sin aprobar\n\n- cortes", report)


class PersonTests(Case):
    def test_undoing_the_apply_pauses_and_can_be_applied_again(self):
        self.applied()
        self.w.layers.undo()
        row, = self.person()
        self.assertEqual(row["pause"], agent_tools.UNDONE)
        self.assertEqual(self.t._edition().mode, "borrador")
        self.assertEqual(self.doc["person"].get("recortes"), [])
        self.w.layers.undo(redo=True)
        row, = self.person()
        self.assertIsNone(row["pause"])
        self.assertEqual(self.t._edition().mode, "aplicado")

    def test_applying_it_herself_does_not_make_the_cuts_hers(self):
        self.proposed()
        self.d.touches.clear()
        self.review.accept(ask=False)
        row, = self.person()
        self.assertEqual((row["text"], row["pause"]), ("La persona ha aplicado la propuesta.", None))
        self.assertEqual(self.t._edition().mode, "aplicado")
        self.assertEqual({c["autor"] for c in self.run_tool("leer_cortes")["datos"]["cortes"]}, {"ia"})

    def test_discarding_the_proposal_pauses(self):
        self.proposed()
        self.d.touches.clear()
        self.review.discard(ask=False)
        row, = self.person()
        self.assertEqual((row["pause"], self.doc["draft"]), (agent_tools.UNDONE, None))
        self.assertEqual(self.t._edition().mode, "nada")

    def test_her_adjustments_stay_in_the_next_versions(self):
        self.proposed()
        self.d.touches.clear()
        self.review.set_keep("w24-26", True)
        row, = self.person()
        self.assertIn("los ajustes de la propuesta", row["text"])
        self.assertNotIn("w24-26", self.t.facts("cortes")["cuts"])

    def test_undo_all_is_exact_and_can_be_undone(self):
        self.cut_by_hand(self.start(50), self.end(52))
        layers = self.w.layers
        before = {name: layers._doc_revision(name) for name in ("trims", "voices", "angles", "shorts")}
        self.run_tool("corregir_voz", primera=5, ultima=7, voz="B1")
        self.applied()
        self.run_tool("corregir_plano", primera=8, ultima=14, camara=2, motivo="Se ve mejor.")
        after = {name: layers._doc_revision(name) for name in before}
        saved = read_json(self.d.folder / "antes.json")
        self.assertEqual((saved["schema"], saved["draft"]), ("agent-before/1", None))
        self.assertEqual({k: saved[k] for k in ("session", "words")}, self.t.media())
        self.t.restore(list(saved["docs"]))
        self.assertEqual({name: layers._doc_revision(name) for name in before}, before)
        self.assertFalse(self.review.pending, "La propuesta del agente no vuelve a aparecer.")
        self.assertIsNone(self.doc["draft"])
        self.d.touches.clear()
        layers.undo()
        self.assertEqual({name: layers._doc_revision(name) for name in before}, after)
        row, = self.person()
        self.assertIsNone(row["pause"], "Era de la app, no del agente.")

    def test_undo_all_leaves_what_the_person_touched(self):
        self.run_tool("ajustar_camaras", ritmo="agil", motivo="Va lento.")
        self.applied()
        cuts = self.w.layers._doc_revision("trims")
        self.t.restore(["angles", "voices"])
        self.assertEqual(self.w.angles.doc["pace"], "balanced")
        self.assertEqual(self.w.layers._doc_revision("trims"), cuts)
        self.assertEqual(self.t._edition().mode, "aplicado")

    def test_who_is_on_each_camera_is_not_undone(self):
        self.run_tool("ajustar_camaras", ritmo="agil", motivo="Va lento.")
        document = copy.deepcopy(self.w.angles.doc)
        document["cameras"] = [["B1"], ["A1"]]
        self.w.angles.change("quién sale", document)
        self.t.restore(["angles"])
        self.assertEqual((self.w.angles.doc["cameras"], self.w.angles.doc["pace"]), ([["B1"], ["A1"]], "balanced"))


class RecoverTests(Case):
    def job(self, kind, before):
        return {"id": "t-07", "kind": kind, "digest": "x", "boot": "otro", "at": "2020-01-01T00:00:00", "before": before, "round": None,
                "quick": False, "by": "orquestador"}

    def test_by_what_was_left_on_the_disk(self):
        lost = self.t.recover(self.job("propuesta", {"draft": None}))
        self.assertEqual(lost["result"], "interrumpido")
        self.proposed()
        made, self.doc["draft"] = self.doc["draft"], None
        found = self.t.recover(self.job("propuesta", {"draft": None}))
        self.assertEqual((found["result"], self.doc["draft"]), ("terminado", made))
        self.assertEqual(self.t.recover(self.job("propuesta", {"draft": made}))["result"], "interrumpido")
        self.assertEqual(self.t.recover(self.job("analisis", {"kind": "programa"}))["result"], "interrumpido")
        folder = self.d.folder / "lecturas"
        row = read_json(next(folder.glob("a-*.json")))
        atomic_write_json(folder / "a-07.json", {**row, "id": "a-07"})
        self.assertEqual(self.t.recover(self.job("analisis", {"kind": "episodio"}))["result"], "terminado")
        self.assertEqual(self.t.recover(self.job("shorts", {"revision": None, "ids": []}))["result"], "interrumpido")
        file = self.root / "Episodio.xml"
        file.write_text("<xmeml/>")
        with patch("exchange_audit.episode", side_effect=[["No coincide."], []]):
            before = {"what": "episodio", "path": str(file), "content": "c"}
            self.assertEqual(self.t.recover(self.job("exportacion", before))["result"], "interrumpido")
            self.assertEqual(self.t.recover(self.job("exportacion", before))["result"], "terminado")
        self.assertEqual(self.doc["exports"]["episodio"], {"path": str(file), "content": "c", "faults": []})


class NoticeTests(Case):
    def test_no_title_nor_file_name_leaves_in_a_message(self):
        info = self.w.info
        info["sequence"]["tracks"] = [{"kind": "audio", "path": "/medios/Charla con Fulano.mov", "stream": 0, "label": "Charla con Fulano"}]
        for text in ("El sonido de Charla con Fulano se corta antes.", "Ana no tiene voz en ese tramo.",
                     "Falta el audio de Charla con Fulano.mov."):
            with self.subTest(text=text):
                clean = self.t._plain(text)
                self.assertNotIn("Fulano", clean)
                self.assertNotIn("Ana ", clean)
                self.assertIn("Agente · " + text, self.w.log, "El texto entero queda en el registro.")
        self.reading()
        self.replies(ValueError("No se pudo leer «La gran noticia»."), ValueError("No se pudo leer «La gran noticia»."))
        end = self.wait(self.run_tool("pedir_propuesta", instruccion="Quita lo que sobra."))
        self.assertEqual((end["result"], end["stop"]), ("fallido", None))
        self.assertNotIn("noticia", end["text"])

    def test_every_served_tool_exists(self):
        served = {name for name in mcp_catalog.TOOLS if name not in ("esperar_aviso", "abrir_app")}
        self.assertEqual([name for name in served if not callable(getattr(self.t, "_" + name, None))], [])
        self.assertEqual(Counter(mcp_catalog.TOOLS[name].kind for name in served)["T"], 8)


if __name__ == "__main__":
    unittest.main()
