"""El puente de los agentes externos, contra el servidor real y una app simulada."""

import contextlib
import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import mcp_bridge
import mcp_catalog
import mcp_server
from mcp_bridge import Bridge
from mcp_server import Client, Server, publish, unpublish

OK = {"ok": True, "datos": {}, "ajeno": None, "repetida": False, "trabajo": None, "avisos": [], "siguiente": "",
      "cursor": None}
LIMIT = 30  # s. Solo para no colgar la batería si algo falla.
SOURCE = Path(mcp_bridge.__file__).resolve().parent

# Una app en otro proceso: publica su dirección, contesta quién llama y con `preparar` muere sin contestar.
APP = """
import os, sys, time
with open(sys.argv[2] + "/pid", "w") as file:
    file.write(str(os.getpid()))
sys.path.insert(0, sys.argv[1])
import mcp_bridge, mcp_server

launch = mcp_bridge.read(sys.argv[2] + "/mcp.json")["launch"]
mcp_server._launch = lambda: launch  # La de verdad abriría Transcriptor.

def call(client, name, args):
    if name == "preparar":
        os._exit(0)
    return {"ok": True, "datos": {"nombre": client.name, "pid": os.getpid(), "carpeta": os.getcwd(),
                                  "marcas": [os.environ.get("MARCA"), os.environ.get("OTRA")]}}

print("Esto no puede llegar al agente", flush=True)
print("Esto tampoco", file=sys.stderr, flush=True)
sys.stdin.read()  # Está vacía. Con la del puente no pasaría de aquí, y le quitaría los mensajes.
server = mcp_server.Server(call)
server.start()
mcp_server.publish(sys.argv[2], url=server.url, key=server.grant("externo"))
time.sleep(60)
"""


def order(name, args=None, *, id=1, token=None):
    params = {"name": name, "arguments": args or {}}
    if token is not None:
        params["_meta"] = {"progressToken": token}
    return {"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": params}


def hello(name):
    return {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": name}}}


def data(reply):
    return json.loads(reply["result"]["content"][0]["text"])


class Base(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name) / "estado de prueba"
        self.folder.mkdir()
        self.access = self.folder / "mcp.json"
        # Ninguna prueba puede abrir la app de verdad.
        launch = {"argv": [sys.executable, "-c", "raise SystemExit(9)"], "cwd": str(self.folder), "env": {}}
        safe = patch.object(mcp_server, "_launch", return_value=launch)
        safe.start()
        self.addCleanup(safe.stop)
        self.calls, self.reply = [], lambda client, name, args: OK

    def open_app(self):
        """Abre la app en este mismo proceso y da permiso a los agentes externos."""
        self.server = Server(self.call)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.key = self.server.grant("externo")
        self.assertTrue(publish(self.folder, url=self.server.url, key=self.key))

    def call(self, client, name, args):
        self.calls.append((client, name, args))
        return self.reply(client, name, args)

    def change(self, **fields):
        doc = json.loads(self.access.read_text(encoding="utf-8"))
        self.access.write_text(json.dumps({**doc, **fields}), encoding="utf-8")

    def closed_app(self, argv=None):
        """Deja el archivo de una app cerrada que se abre con `argv`: si no se dice, la de otro proceso."""
        script = self.folder / "app_simulada.py"
        script.write_text(APP, encoding="utf-8")
        self.access.write_text(json.dumps({
            "schema": "app-access/1", "server": None,
            "launch": {"argv": argv or [sys.executable, "-B", str(script), str(SOURCE), str(self.folder)],
                       "cwd": str(self.folder), "env": {"MARCA": "del archivo"}}}), encoding="utf-8")
        self.addCleanup(self.kill_app)

    def kill_app(self):
        # El número lo apunta ella. El de `mcp.json` es lo que se prueba y, si falla, podría ser de otro programa.
        with contextlib.suppress(OSError, ValueError):
            os.kill(int((self.folder / "pid").read_text()), signal.SIGTERM)


class BridgeTests(Base):
    def setUp(self):
        super().setUp()
        self.said = queue.Queue()
        self.bridge = Bridge(self.access, self.said.put)
        self.addCleanup(lambda: self.bridge.app and (self.bridge.app.kill(), self.bridge.app.wait()))

    def ask(self, message):
        self.bridge.receive(message)
        return self.said.get(timeout=LIMIT)

    def refused(self, message, code):
        reply = self.ask(message)
        self.assertIs(reply["result"]["isError"], True)
        self.assertEqual((data(reply)["ok"], data(reply)["error"], data(reply)["avisos"]), (False, code, []))
        return data(reply)

    # ---- lo que contesta solo ----
    def test_it_presents_itself_with_the_app_closed(self):
        reply = self.ask(hello("claude-code"))
        self.assertEqual(reply["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(reply["result"]["instructions"], mcp_catalog.GUIDE)
        self.assertEqual(self.ask({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                         {"jsonrpc": "2.0", "id": 2, "result": {}})
        tools = self.ask({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(tools, mcp_catalog.listed("externo"))
        self.assertEqual(self.ask({"jsonrpc": "2.0", "id": 4, "method": "server/discover"})["error"]["code"], -32601)
        self.bridge.receive({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertTrue(self.said.empty())

    def test_a_strange_message_does_not_break_it(self):
        self.assertEqual(self.ask([1])["error"]["code"], -32600)
        self.assertEqual(self.ask({"id": 1, "method": "initialize"})["result"]["protocolVersion"], "2025-11-25")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask({"id": 1, "method": "initialize", "params": [1]})["error"]["code"], -32603)
            odd = {"arguments": [1], "name": "esperar_aviso", "_meta": 3}
            self.assertEqual(self.ask({"id": 2, "method": "tools/call", "params": odd})["id"], 2)
            self.bridge.receive({"method": "notifications/cancelled", "params": {"requestId": []}})
        self.assertTrue(self.said.empty())

    # ---- la app ----
    def test_an_order_arrives_with_the_name_of_its_agent(self):
        self.open_app()
        self.reply = lambda *order: {**OK, "ajeno": {"texto": "1 · Ana: ¿sí?"}}
        self.ask(hello("claude-code"))
        reply = self.ask(order("leer_guion", {"desde": 3}, id="siete"))
        self.assertEqual((reply["jsonrpc"], reply["id"], reply["result"]["isError"]), ("2.0", "siete", False))
        self.assertEqual(reply["result"]["content"][1]["text"], f"{mcp_catalog.MATERIAL}\n1 · Ana: ¿sí?")
        client, name, args = self.calls[0]
        self.assertEqual(client, Client(f"p-{os.getppid()}", "externo", "claude-code", None))
        self.assertEqual((name, args["desde"]), ("leer_guion", 3))

    def test_any_name_can_travel_in_a_header(self):
        self.open_app()
        names = (("Mi agente ñ\r\nHost: x", "Mi agente Host x"), ("", "Mi agente Host x"), ("x" * 99, "x" * 60))
        for name, sent in names:
            self.ask(hello(name))
            self.ask(order("estado"))
            self.assertEqual(self.calls[-1][0].name, sent)

    def test_without_permission(self):
        self.assertIn("Permitir agentes externos", self.refused(order("estado"), "sin_permiso")["mensaje"])
        self.refused(order("abrir_app"), "sin_permiso")
        self.open_app()
        self.assertFalse(self.ask(order("estado"))["result"]["isError"])
        unpublish(self.folder)
        self.refused(order("estado"), "sin_permiso")

    def test_a_closed_app(self):
        self.open_app()
        publish(self.folder)
        self.assertIn("abrir_app", self.refused(order("estado"), "app_cerrada")["siguiente"])
        publish(self.folder, url=self.server.url, key=self.key)
        self.assertEqual(self.calls, [])

    def test_an_app_that_died_without_saying_so(self):
        self.open_app()
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        if os.name != "nt":  # En Windows solo decide la conexión.
            # Otro programa puede tener ya ese puerto: no se le manda nada.
            self.change(server={"url": self.server.url, "key": self.key, "pid": gone.pid})
            self.refused(order("estado"), "app_cerrada")
        self.server.stop()
        self.change(server={"url": self.server.url, "key": self.key, "pid": os.getpid()})
        self.refused(order("estado"), "app_cerrada")
        self.assertEqual(self.calls, [])

    def test_a_new_key_is_read_again(self):
        self.open_app()
        new = mcp_bridge.read(self.access)
        old = {**new, "server": {**new["server"], "key": "la de antes"}}
        with patch.object(mcp_bridge, "read", side_effect=[old, new]):
            self.assertFalse(self.ask(order("estado"))["result"]["isError"])
        self.assertEqual(len(self.calls), 1)
        self.server.revoke(self.key)
        self.refused(order("estado"), "sin_permiso")
        self.assertEqual(len(self.calls), 1)

    def test_an_answer_that_never_comes(self):
        self.open_app()
        release = threading.Event()
        self.addCleanup(release.set)
        self.reply = lambda *order: release.wait(LIMIT) and OK
        with self.assertRaises(mcp_bridge.Unavailable) as caught:
            self.bridge._forward(order("estado"), 0.2)
        self.assertEqual(caught.exception.args[0], "respuesta_perdida")

    def test_the_app_decides_even_if_it_is_another_version(self):
        self.open_app()
        new = mcp_catalog.Tool("cantar", "", {"type": "object", "properties": {}, "required": []}, "L")
        with patch.object(mcp_catalog, "TOOLS", {"cantar": new}):  # La app los mira al recibir cada orden.
            self.assertFalse(self.ask(order("cantar"))["result"]["isError"])
            reply = self.ask(order("estado", id=9))
        self.assertEqual((reply["id"], reply["error"]["code"]), (9, -32602))
        self.assertEqual([name for _, name, _ in self.calls], ["cantar"])
        self.refused(order("ir_a"), "invalido")

    # ---- la espera larga ----
    def waits(self, *states):
        self.open_app()
        states = iter(states)
        self.reply = lambda *order: {**OK, "datos": {"estado": next(states)}}

    def test_claude_code_waits_with_progress(self):
        for args in ({"desde": 4}, {"desde": 4, "segundos": 45}):
            self.calls.clear()
            self.waits("sigue_en_curso", "sigue_en_curso", "hay_aviso")
            self.ask(hello("claude-code"))
            self.bridge.receive(order("esperar_aviso", args, id=8, token=0))
            first, second, last = (self.said.get(timeout=LIMIT) for _ in range(3))
            for beat, message in enumerate((first, second), 1):
                self.assertEqual((message["method"], message["params"]["progressToken"], message["params"]["progress"]),
                                 ("notifications/progress", 0, beat))
                self.assertNotIn("id", message)
            self.assertEqual((last["id"], data(last)["datos"]), (8, {"estado": "hay_aviso"}))
            self.assertEqual([args for _, _, args in self.calls], [{"desde": 4, "segundos": 30}] * 3)

    def test_the_rest_get_one_short_wait(self):
        for name, args, token in (("codex-mcp-client", {}, 1), ("claude-code", {}, None),
                                  ("claude-code", {"segundos": 5}, 1)):
            with self.subTest(name, args=args, token=token):
                self.calls.clear()
                self.waits("sigue_en_curso")
                self.ask(hello(name))
                reply = self.ask(order("esperar_aviso", args, token=token))
                self.assertEqual(data(reply)["datos"]["estado"], "sigue_en_curso")
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.calls[0][2]["segundos"], args.get("segundos", 45))

    def test_no_order_outlasts_its_agent(self):
        self.assertTrue(45 < mcp_bridge.TIMEOUT < 60)  # Lo que tarda la orden más lenta y donde corta Codex.
        self.assertEqual(mcp_bridge.PATIENCE, 7200)

    def test_a_long_wait_ends(self):
        self.waits("sigue_en_curso")
        self.ask(hello("claude-code"))
        with patch.object(mcp_bridge, "PATIENCE", 0):
            self.assertEqual(data(self.ask(order("esperar_aviso", token=1)))["datos"]["estado"], "sigue_en_curso")

    def test_a_long_wait_ends_with_the_app(self):
        self.waits("sigue_en_curso")  # A la segunda, la app falla.
        self.ask(hello("claude-code"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(order("esperar_aviso", token=1))["method"], "notifications/progress")
            self.assertEqual(data(self.said.get(timeout=LIMIT))["error"], "interno")

    def test_a_cancelled_wait_stops_asking(self):
        self.open_app()
        self.ask(hello("claude-code"))

        def reply(*order):
            self.bridge.receive({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 8}})
            return {**OK, "datos": {"estado": "sigue_en_curso" if len(self.calls) == 1 else "hay_aviso"}}

        self.reply = reply
        self.bridge._answer(order("esperar_aviso", id=8, token=1))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.said.empty())

    # ---- abrir la app ----
    def test_an_open_app_is_not_opened_again(self):
        self.open_app()
        with patch.object(mcp_bridge.subprocess, "Popen", side_effect=AssertionError):
            reply = self.ask(order("abrir_app"))
        self.assertFalse(reply["result"]["isError"])
        self.assertIn("Lee `estado`", data(reply)["siguiente"])

    def test_opening_the_app(self):
        self.closed_app()
        self.ask(hello("codex-mcp-client"))
        with patch.dict(os.environ, {"MARCA": "del puente", "OTRA": "del puente"}):
            self.assertTrue(data(self.ask(order("abrir_app")))["ok"])
        got = data(self.ask(order("estado")))["datos"]
        self.assertEqual((got["nombre"], got["marcas"]), ("codex-mcp-client", ["del archivo", "del puente"]))
        self.assertTrue(os.path.samefile(got["carpeta"], self.folder))
        if os.name == "posix":
            self.assertEqual(os.getsid(got["pid"]), got["pid"])  # Tiene su propia sesión: no se cierra con el agente.
        self.refused(order("preparar"), "respuesta_perdida")  # Se cierra a mitad de la orden.
        self.bridge.app.wait(LIMIT)
        self.refused(order("estado"), "app_cerrada")
        self.assertTrue(data(self.ask(order("abrir_app")))["ok"])  # Y se puede volver a abrir.

    def test_an_app_that_does_not_open(self):
        for argv in ([str(self.folder / "no existe")], [sys.executable, "-c", "raise SystemExit(3)"]):
            self.closed_app(argv)
            self.assertIn("Ábrelo a mano", self.refused(order("abrir_app"), "app_cerrada")["mensaje"])

    def test_a_slow_app_is_not_launched_twice(self):
        self.closed_app([sys.executable, "-c", "import time; time.sleep(60)"])
        with patch.object(mcp_bridge, "WAIT", 0):
            self.refused(order("abrir_app"), "app_cerrada")
            slow = self.bridge.app
            self.refused(order("abrir_app"), "app_cerrada")
        self.assertIs(self.bridge.app, slow)
        self.assertIsNone(slow.poll())

    def test_two_orders_at_once_open_one_app(self):
        self.closed_app()
        launches, second, lock = [], threading.Event(), threading.Lock()

        class Door:  # Avisa cuando la segunda orden se queda esperando a la primera.
            def __enter__(self):
                if not lock.acquire(blocking=False):
                    second.set()
                    lock.acquire()

            def __exit__(self, *error):
                lock.release()

        def launch(*args, **options):
            launches.append(args)
            if len(launches) > 1:
                second.set()
            second.wait(LIMIT)  # La primera sigue abriendo la app cuando llega la segunda.
            self.open_app()
            return Mock(**{"poll.return_value": None})

        self.bridge.opening = Door()
        with patch.object(mcp_bridge.subprocess, "Popen", launch):
            for n in (1, 2):
                self.bridge.receive(order("abrir_app", id=n))
            replies = [self.said.get(timeout=2 * LIMIT) for _ in range(2)]
        self.assertTrue(all(data(reply)["ok"] for reply in replies))
        self.assertTrue(second.is_set())
        self.assertEqual(len(launches), 1)


class ProcessTests(Base):
    """El puente de verdad, en su propio proceso."""

    def run_bridge(self, command):
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def bridge(self):
        return self.run_bridge([sys.executable, "-B", str(SOURCE / "mcp_bridge.py"), str(self.access)])

    @staticmethod
    def write(process, *lines):
        for line in lines:
            process.stdin.write((line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n")
        process.stdin.flush()

    @staticmethod
    def read(process):
        return json.loads(process.stdout.readline())

    def test_only_the_protocol_goes_out(self):
        self.closed_app()
        process = self.bridge()
        ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.write(process, hello("codex-mcp-client"), ready, b"", b"{no")
        self.assertEqual([self.read(process).get("id") for _ in range(2)], [0, None])
        errors = {1: "app_cerrada", 4: "respuesta_perdida", 5: "app_cerrada"}
        for n, name in enumerate(("estado", "abrir_app", "estado", "preparar", "estado"), 1):
            self.write(process, order(name, id=n))
            reply = self.read(process)
            self.assertEqual((reply["jsonrpc"], reply["id"]), ("2.0", n))
            self.assertEqual(data(reply).get("error"), errors.get(n))
        out, err = process.communicate(timeout=LIMIT)  # Cierra stdin, y con eso termina.
        self.assertEqual((out, err, process.returncode), (b"", b"", 0))

    def test_a_long_order_does_not_hold_the_rest(self):
        self.open_app()
        release = threading.Event()
        self.addCleanup(release.set)
        self.reply = lambda client, name, args: OK if name == "estado" else release.wait(LIMIT) and OK
        process = self.bridge()
        self.write(process, hello("x"), order("leer_voces", id=1), order("estado", id=2), {"id": 3, "method": "ping"})
        self.assertEqual({self.read(process)["id"] for _ in range(3)}, {0, 2, 3})
        release.set()
        self.assertEqual(self.read(process)["id"], 1)

    def test_it_ends_with_its_agent_even_while_waiting(self):
        self.open_app()
        inside, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.reply = lambda *order: inside.set() or release.wait(LIMIT) and OK
        process = self.bridge()
        self.write(process, order("estado"))
        self.assertTrue(inside.wait(LIMIT))
        self.assertEqual(process.communicate(timeout=LIMIT)[0], b"")
        self.assertEqual(process.returncode, 0)

    @unittest.skipIf(os.name == "nt", "La orden es de sh")
    def test_the_command_the_person_copies(self):
        self.open_app()
        for _ in range(2):  # Dos copias, o una reiniciada, son el mismo agente.
            process = self.run_bridge([str(self.folder / "transcriptor-mcp")])
            self.write(process, hello("claude-ai"), order("estado"))
            self.assertEqual([self.read(process)["id"] for _ in range(2)], [0, 1])
        self.assertEqual({client for client, _, _ in self.calls},
                         {Client(f"p-{os.getpid()}", "externo", "claude-ai", None)})


if __name__ == "__main__":
    unittest.main()
