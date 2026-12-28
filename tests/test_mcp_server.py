"""El servidor MCP de la app por HTTP, con una app simulada detrás."""

import contextlib
import http.client
import io
import json
import os
import shlex
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mcp_catalog
import mcp_server
from mcp_server import Client, Server, publish, unpublish

OK = {"ok": True, "datos": {}, "ajeno": None, "repetida": False, "trabajo": None, "avisos": [], "siguiente": "",
      "cursor": None}
BRIDGE = {"X-Transcriptor-Client": "p-81220", "X-Transcriptor-Name": "claude-code"}
LIMIT = 20  # s. Solo para no colgar la batería si algo falla.


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.reply = [], lambda client, name, args: OK
        self.server = self.start(self.call)
        self.key = self.server.grant("propio", turn=5, name="claude")

    def start(self, call):
        server = Server(call)
        server.start()
        self.addCleanup(server.stop)
        return server

    def call(self, client, name, args):
        self.calls.append((client, name, args))
        return self.reply(client, name, args)

    def send(self, message, *, key=None, method="POST", path="/mcp", server=None, **headers):
        """(código, respuesta) de una petición. Un encabezado con valor None no se manda."""
        server = server or self.server
        host = server.url.split("/")[2]
        body = message if isinstance(message, bytes) else json.dumps(message).encode()
        sent = {"Host": host, "Authorization": f"Bearer {key or self.key}", "Content-Length": str(len(body)),
                **{name.replace("_", "-"): value for name, value in headers.items()}}
        link = http.client.HTTPConnection(host, timeout=LIMIT)
        try:
            link.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in sent.items():
                if value is not None:
                    link.putheader(name, value)
            link.endheaders(body)
            answer = link.getresponse()
            data, self.type = answer.read(), answer.getheader("Content-Type")
            return answer.status, json.loads(data) if data else None
        finally:
            link.close()

    def ask(self, method, params=None, **options):
        status, reply = self.send({"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}, **options)
        self.assertEqual((status, self.type, reply["jsonrpc"], reply["id"]), (200, "application/json", "2.0", 7))
        return reply

    def tool(self, name, args=None, **options):
        """(si es un error, los bloques de texto, el primero ya leído)."""
        result = self.ask("tools/call", {"name": name, "arguments": args or {}}, **options)["result"]
        first, *rest = [block["text"] for block in result["content"]]
        return result["isError"], json.loads(first), *rest

    # ---- quién entra ----
    def test_it_only_listens_here_and_its_keys_cannot_be_guessed(self):
        self.assertEqual(self.server._http.server_address[0], "127.0.0.1")
        self.assertGreaterEqual(len(self.key), 43)  # 32 bytes al azar.

    def test_only_who_has_the_key_gets_in(self):
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.send(ping), (200, {"jsonrpc": "2.0", "id": 1, "result": {}}))
        port = self.server.url.split(":")[2].split("/")[0]
        for headers in ({"Authorization": None}, {"Authorization": "Bearer ñ"}, {"Authorization": self.key},
                        {"Authorization": f"Bearer {self.key}x"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1"},
                        {"Host": None}, {"Host": "127.0.0.1"}, {"Host": f"localhost:{port}"}, {"Host": "malo.example"}):
            with self.subTest(headers):
                self.assertEqual(self.send(ping, **headers), (403, None))
                self.assertEqual(self.send(b"", method="GET", **headers), (403, None))
        self.assertEqual(self.calls, [])

    def test_an_outsider_must_come_through_the_bridge(self):
        key = self.server.grant("externo")
        order = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "estado"}}
        for headers in ({}, {"X-Transcriptor-Client": "p-81220"}, {"X-Transcriptor-Name": "claude-code"},
                        {**BRIDGE, "X-Transcriptor-Client": "turno-5"}, {**BRIDGE, "X-Transcriptor-Name": ""}):
            with self.subTest(headers):
                self.assertEqual(self.send(order, key=key, **headers), (403, None))
        self.assertEqual(self.send(order, key=key, **BRIDGE)[0], 200)
        self.assertEqual(self.calls, [(Client("p-81220", "externo", "claude-code", None), "estado", {"guia": False})])

    def test_the_own_agent_is_its_turn(self):
        self.tool("estado", **BRIDGE)  # Con su clave, decir otro nombre no cambia quién es.
        self.assertEqual(self.calls, [(Client("turno-5", "propio", "claude", 5), "estado", {"guia": False})])

    def test_a_revoked_key_is_worth_nothing(self):
        other = self.server.grant("propio", turn=6, name="claude")
        self.assertNotEqual(other, self.key)
        self.server.revoke(self.key)
        self.server.revoke(self.key)
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 403)
        self.assertEqual(self.ask("ping", key=other)["result"], {})

    def test_other_ways_to_ask(self):
        for method in ("GET", "DELETE"):
            self.assertEqual(self.send(b"", method=method), (405, None))
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 1, "method": "ping"}, path="/"), (404, None))
        self.assertEqual(self.send(b"", Content_Length=None), (411, None))
        ping = b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}'
        self.assertEqual(self.send(ping.ljust(1024 * 1024))[0], 200)
        self.assertEqual(self.send(b"", Content_Length=str(1024 * 1024 + 1)), (413, None))
        self.assertEqual(self.send(b"{no"), (400, {"jsonrpc": "2.0", "id": None,
                                                   "error": {"code": -32700, "message": "No es JSON."}}))

    def test_a_connection_can_be_used_again(self):
        link = http.client.HTTPConnection(self.server.url.split("/")[2], timeout=LIMIT)
        self.addCleanup(link.close)
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        for key, status in ((self.key, 200), ("otra", 403), (self.key, 200)):
            link.request("POST", "/mcp", body, {"Authorization": f"Bearer {key}"})
            answer = link.getresponse()
            answer.read()
            self.assertEqual(answer.status, status)

    # ---- protocolo ----
    def test_versions(self):
        same = ((version, version) for version in mcp_catalog.VERSIONS)
        for asked, given in (*same, ("2026-07-28", "2025-11-25"), (None, "2025-11-25")):
            result = self.ask("initialize", {"protocolVersion": asked, "clientInfo": {"name": "claude-code"}})["result"]
            self.assertEqual(result["protocolVersion"], given)
        self.assertEqual(mcp_catalog.VERSIONS, ("2025-11-25", "2025-06-18", "2025-03-26"))
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["instructions"], mcp_catalog.GUIDE)

    def test_notifications_have_no_answer(self):
        for message in ({"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 3, "result": {}},
                        {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "estado"}}):
            self.assertEqual(self.send(message), (202, None))
        self.assertEqual(self.calls, [])

    def test_what_does_not_exist(self):
        for method in ("server/discover", "resources/list"):
            self.assertEqual(self.ask(method)["error"]["code"], -32601)
        for params in ({"name": "borrar_todo"}, {"name": ["estado"]}, {}):
            self.assertEqual(self.ask("tools/call", params)["error"]["code"], -32602)
        self.assertEqual(self.send([])[1]["error"]["code"], -32600)
        self.assertEqual(self.send({"id": 1, "method": "ping", "params": [1]})[1]["error"]["code"], -32602)
        self.assertEqual(self.calls, [])

    def test_the_catalog_depends_on_who_asks(self):
        self.assertEqual(self.ask("tools/list")["result"]["tools"], mcp_catalog.listed("propio"))
        outside = self.ask("tools/list", key=self.server.grant("externo"), **BRIDGE)
        self.assertEqual(outside["result"]["tools"], mcp_catalog.listed("externo"))

    # ---- órdenes ----
    def test_the_app_gets_valid_arguments_and_its_answer_comes_back(self):
        self.reply = lambda *order: {**OK, "datos": {"lineas": 1}, "ajeno": {"texto": "1 · Ana: ¿sí?\n2 · Luis: ¡no!"}}
        failed, data, quoted = self.tool("leer_guion", {"desde": 3})
        self.assertEqual((failed, data["datos"]), (False, {"lineas": 1}))
        self.assertEqual(quoted, f"{mcp_catalog.MATERIAL}\n1 · Ana: ¿sí?\n2 · Luis: ¡no!")
        self.assertEqual(self.calls[0][2],
                         {"version": "programa", "desde": 3, "solo_sin_leer": False, "numerada": False})

    def test_a_bad_order_never_reaches_the_app(self):
        failed, data = self.tool("ir_a", {"palabra": 0})
        self.assertEqual((failed, data["ok"], data["error"]), (True, False, "invalido"))
        self.assertIn("palabra", data["mensaje"])
        for name in ("esperar_aviso", "abrir_app"):
            failed, data = self.tool(name)
            self.assertEqual((failed, data["error"]), (True, "sin_permiso"))
        self.assertEqual(self.calls, [])

    def test_opening_an_open_app_is_fine(self):
        failed, data = self.tool("abrir_app", key=self.server.grant("externo"), **BRIDGE)
        self.assertEqual((failed, data["ok"], self.calls), (False, True, []))
        self.assertIn("Lee `estado`", data["siguiente"])

    def test_a_failure_of_the_app_is_not_told_to_the_agent(self):
        def broken(*order):
            raise RuntimeError("No se encuentra voz-1.wav")

        for reply in (broken, lambda *order: None, lambda *order: {**OK, "datos": {1, 2}}):
            self.reply = reply
            with contextlib.redirect_stderr(io.StringIO()) as log:
                failed, data = self.tool("estado")
            self.assertEqual((failed, data["error"]), (True, "interno"))
            self.assertNotIn("voz-1", json.dumps(data))
            self.assertIn("Traceback", log.getvalue())

    def test_orders_are_attended_at_the_same_time(self):
        together = threading.Barrier(12, timeout=LIMIT)

        def reply(client, name, args):
            together.wait()  # Solo se abre si las doce están dentro a la vez.
            return {**OK, "datos": {"desde": args["desde"]}}

        self.reply, answers = reply, {}
        threads = [threading.Thread(target=lambda n=n: answers.update({n: self.tool("leer_guion", {"desde": n})}))
                   for n in range(1, 13)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(LIMIT)
        self.assertEqual({n: data["datos"]["desde"] for n, (_, data) in answers.items()}, {n: n for n in range(1, 13)})

    # ---- parar ----
    def waiting_order(self):
        """Una orden que ya está dentro de la app y no contesta hasta que se pone `release`."""
        inside, release, answers = threading.Event(), threading.Event(), []

        def reply(*order):
            inside.set()
            release.wait(LIMIT)
            return {**OK, "ok": False, "error": "app_cerrada", "mensaje": "Transcriptor se está cerrando."}

        def ask():
            try:
                answers.append(self.tool("estado")[1]["error"])
            except (OSError, http.client.HTTPException) as error:
                answers.append(type(error))

        self.reply = reply
        thread = threading.Thread(target=ask)
        thread.start()
        self.assertTrue(inside.wait(LIMIT))
        self.addCleanup(thread.join, LIMIT)
        self.addCleanup(release.set)
        return release, thread, answers

    def test_stopping_lets_the_last_answers_out(self):
        release, thread, answers = self.waiting_order()
        close = self.server._http.server_close

        def closing():  # La respuesta llega cuando ya no se admite a nadie más.
            close()
            release.set()

        with patch.object(self.server._http, "server_close", closing), patch.object(mcp_server, "GRACE", LIMIT):
            self.server.stop()
        self.assertEqual(self.server._http.serving, 0)
        thread.join(LIMIT)
        self.assertEqual(answers, ["app_cerrada"])
        with self.assertRaises(OSError):
            self.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})

    def test_stopping_does_not_wait_forever(self):
        self.assertEqual(mcp_server.GRACE, 1)
        self.waiting_order()
        with patch.object(mcp_server, "GRACE", 0):
            self.server.stop()  # Vuelve aunque la orden siga dentro.
        self.assertEqual(self.server._http.serving, 1)

    def test_an_open_connection_does_not_survive_the_stop(self):
        link = http.client.HTTPConnection(self.server.url.split("/")[2], timeout=LIMIT)
        self.addCleanup(link.close)
        order = ("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                 {"Authorization": f"Bearer {self.key}"})
        link.request(*order)
        self.assertEqual(link.getresponse().read(), b'{"jsonrpc": "2.0", "id": 1, "result": {}}')
        self.server.stop()
        link.request(*order)
        self.assertEqual(link.getresponse().status, 403)


class AccessTests(unittest.TestCase):
    """`mcp.json` y la orden que copia la persona."""

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name) / "con espacio y $signo"
        self.server = Server(lambda *order: OK)
        self.server.start()
        self.addCleanup(self.server.stop)

    def read(self):
        return json.loads((self.folder / "mcp.json").read_text(encoding="utf-8"))

    def change(self, **server):
        doc = self.read()
        doc["server"].update(server)
        (self.folder / "mcp.json").write_text(json.dumps(doc), encoding="utf-8")

    def test_it_opens_and_closes(self):
        self.assertTrue(publish(self.folder, url=self.server.url, key="clave"))
        doc = self.read()
        self.assertEqual(doc["schema"], "app-access/1")
        self.assertEqual(doc["server"], {"url": self.server.url, "key": "clave", "pid": os.getpid()})
        self.assertEqual(set(doc["launch"]), {"argv", "cwd", "env"})
        self.assertTrue(publish(self.folder, url=self.server.url, key="otra"))
        self.assertEqual(self.read()["server"]["key"], "otra")
        self.assertTrue(publish(self.folder))
        self.assertEqual(self.read(), {**doc, "server": None})

    @unittest.skipIf(os.name == "nt", "Windows no tiene estos permisos")
    def test_only_this_user_can_read_it(self):
        publish(self.folder, url=self.server.url, key="clave")
        modes = {name: (self.folder / name).stat().st_mode & 0o777 for name in ("mcp.json", "transcriptor-mcp")}
        self.assertEqual(modes, {"mcp.json": 0o600, "transcriptor-mcp": 0o700})

    def test_without_permission_closing_does_not_give_it(self):
        self.assertFalse(publish(self.folder))
        publish(self.folder, url=self.server.url, key="clave")
        unpublish(self.folder)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertFalse(publish(self.folder))
        self.assertEqual(list(self.folder.iterdir()), [])
        unpublish(self.folder)

    def test_another_open_copy_is_left_alone(self):
        publish(self.folder, url=self.server.url, key="clave")
        self.change(pid=os.getppid())  # Otro proceso vivo, con un servidor que contesta.
        before = self.read()
        self.assertFalse(publish(self.folder, url="http://127.0.0.1:9/mcp", key="mía"))
        self.assertFalse(publish(self.folder))
        self.assertEqual(self.read(), before)
        (self.folder / "mcp.json").write_text(json.dumps({**before, "server": None}), encoding="utf-8")
        self.assertTrue(publish(self.folder, url="http://127.0.0.1:9/mcp", key="mía"))  # La otra ya se ha cerrado.
        self.assertEqual(self.read()["server"]["key"], "mía")

    def test_what_a_dead_copy_left_is_replaced(self):
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        publish(self.folder, url=self.server.url, key="clave")
        self.change(pid=gone.pid, url="http://127.0.0.1:9/mcp")
        self.assertTrue(publish(self.folder, url=self.server.url, key="mía"))
        self.server.stop()
        self.change(pid=os.getppid())  # El número vive, pero ya es de otro programa: nadie contesta.
        self.assertTrue(publish(self.folder, url="http://127.0.0.1:9/mcp", key="nueva"))
        self.assertEqual(self.read()["server"], {"url": "http://127.0.0.1:9/mcp", "key": "nueva", "pid": os.getpid()})

    def test_a_broken_file_is_replaced(self):
        self.folder.mkdir()
        (self.folder / "mcp.json").write_text("{", encoding="utf-8")
        self.assertFalse(publish(self.folder))
        self.assertTrue(publish(self.folder, url=self.server.url, key="clave"))

    def test_the_command_runs_the_bridge(self):
        publish(self.folder, url=self.server.url, key="clave")
        first, second = (self.folder / "transcriptor-mcp").read_text(encoding="utf-8").splitlines()
        self.assertEqual(first, "#!/bin/sh")
        bridge = str(mcp_server.SOURCE_DIR / "mcp_bridge.py")
        self.assertEqual(shlex.split(second), ["exec", sys.executable, "-B", bridge, str(self.folder / "mcp.json")])

    def test_how_to_open_it_carries_no_secret(self):
        env = {"PATH": "/bin", "PYTHONUTF8": "1", "TRANSCRIPTOR_ROOT": "/raíz", "HOME": "/casa",
               "OTRA_CLAVE": "secreto", "TRANSCRIPTOR_GITHUB_TOKEN": "secreto", "TRANSCRIPTOR_RELEASE_NONCE": "secreto"}
        with (patch.dict(os.environ, env, clear=True),
              patch.object(mcp_server, "_executable", return_value=Path("/usr/bin/python3"))):
            publish(self.folder, url=self.server.url, key="clave")
        self.assertEqual(self.read()["launch"], {
            "argv": [sys.executable, str(mcp_server.SOURCE_DIR / "app.py")], "cwd": str(mcp_server.SOURCE_DIR),
            "env": {"PATH": "/bin", "PYTHONUTF8": "1", "TRANSCRIPTOR_ROOT": "/raíz"}})

    def test_an_installed_app_opens_as_an_app(self):
        def launch(program):
            with patch.object(mcp_server, "_executable", return_value=Path(program)):
                return mcp_server._launch()

        folder = Path("/Aplicaciones de prueba")
        self.assertEqual(launch(folder / "Transcriptor.app/Contents/MacOS/Transcriptor"), {
            "argv": ["/usr/bin/open", "-a", str(folder / "Transcriptor.app")], "cwd": str(folder), "env": {}})
        for python in ("/opt/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python",
                       "/Herramientas.app/Contents/Python3.framework/Resources/Python.app/Contents/MacOS/Python"):
            self.assertEqual(launch(python)["argv"][0], sys.executable)

    def test_the_real_program_exists(self):
        self.assertTrue(mcp_server._executable().is_file())


if __name__ == "__main__":
    unittest.main()
