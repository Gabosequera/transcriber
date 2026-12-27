"""El servidor MCP de la app: HTTP en 127.0.0.1, una clave por agente y ninguna decisión sobre el episodio.

    server = Server(director.call)        # call(client, name, args) -> respuesta, desde varios hilos a la vez
    server.start()
    key = server.grant("propio", turn=5, name="claude")
    publish(STATE_DIR, url=server.url, key=server.grant("externo"))

Cada orden llega en su propio hilo. Aquí se mira quién llama y si lo que pide tiene sentido. Lo demás es de `call`.
"""

from __future__ import annotations

import ctypes
import hmac
import json
import os
import re
import secrets
import shlex
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import NamedTuple

import mcp_bridge
import mcp_catalog
from app_paths import SOURCE_DIR
from editorial_io import atomic_write_json, atomic_write_text
from mcp_catalog import refusal, result

ROUTE = "/mcp"
BODY = 1024 * 1024  # Bytes que admite una petición.
GRACE = 1  # s que se espera al parar a que salgan las respuestas.
ACCESS, COMMAND = "mcp.json", "transcriptor-mcp"
# Lo primero solo vale para confirmar una actualización y lo segundo es un secreto.
PRIVATE = {"TRANSCRIPTOR_RELEASE_NONCE", "TRANSCRIPTOR_GITHUB_TOKEN"}


class Client(NamedTuple):
    id: str
    kind: str  # propio | externo
    name: str
    turn: int | None


class Server:
    def __init__(self, call):
        self.call, self.url = call, None
        self._keys, self._http = {}, None

    def start(self):
        self._http = _Http(self)
        self.url = f"http://{self._http.host}{ROUTE}"
        # Mira cada 0,1 s si tiene que parar. Con el medio segundo de fábrica, cerrar la app se notaría.
        threading.Thread(target=self._http.serve_forever, args=(0.1,), name="mcp", daemon=True).start()

    def grant(self, kind, *, turn=None, name=""):
        """Una clave nueva. La del agente propio vale para un turno; un externo dice quién es en cada petición."""
        key = secrets.token_urlsafe(32)
        self._keys[key] = Client(f"turno-{turn}" if kind == "propio" else "", kind, name, turn)
        return key

    def revoke(self, key):
        self._keys.pop(key, None)

    def stop(self):
        """Deja de atender. Antes hay que contestar las órdenes en espera: aquí solo se les da tiempo a salir."""
        if self._http:
            end = time.monotonic() + GRACE
            self._http.shutdown()
            self._http.server_close()
            with self._http.idle:
                self._http.idle.wait_for(lambda: not self._http.serving, max(0, end - time.monotonic()))
            self._keys.clear()

    def _who(self, headers):
        sent = headers.get("Authorization", "").encode()
        client = next((c for key, c in list(self._keys.items())
                       if hmac.compare_digest(sent, f"Bearer {key}".encode())), None)
        if client and client.kind == "externo":
            order, name = headers.get("X-Transcriptor-Client", ""), headers.get("X-Transcriptor-Name", "")
            return client._replace(id=order, name=name) if re.fullmatch(r"p-\d+", order) and name else None
        return client

    def _tool(self, client, message):
        name, args = message["params"].get("name"), message["params"].get("arguments")
        tool = mcp_catalog.TOOLS.get(name) if isinstance(name, str) else None
        if tool is None:
            return {"error": {"code": -32602, "message": "Esa herramienta no existe."}}
        try:
            return {"result": result(self._reply(client, tool, {} if args is None else args))}
        except Exception:
            traceback.print_exc()  # Al registro de la app. El agente no recibe detalles.
            return {"result": result(refusal("interno", "Transcriptor ha fallado al atender esta orden.",
                                             "Lee `estado` antes de repetirla."))}

    def _reply(self, client, tool, args):
        if tool.outside and client.kind != "externo":
            return refusal("sin_permiso", "Esa herramienta es solo para agentes externos.",
                           "Termina tu turno: la app te avisará.")
        try:
            args = mcp_catalog.check(tool.name, args)
        except ValueError as error:
            return refusal("invalido", str(error), "Corrige ese campo y repite la orden.")
        if tool.name == "abrir_app":  # Quien abre es el puente. Si la orden llega aquí, ya está abierta.
            return {"ok": True, "datos": {}, "ajeno": None, "repetida": False, "trabajo": None, "avisos": [],
                    "siguiente": "Lee `estado`. Si no hay proyecto abierto, pide a la persona que abra el suyo y pulse "
                                 "Continuar en Agente.", "cursor": None}
        return self.call(client, tool.name, args)


class _Http(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, owner):
        self.owner, self.serving, self.idle = owner, 0, threading.Condition()
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = f"127.0.0.1:{self.server_address[1]}"

    def server_bind(self):
        TCPServer.server_bind(self)  # El de HTTPServer pregunta a la red por el nombre del equipo.

    def handle_error(self, request, address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # Un agente que se va a mitad no es un fallo.
            super().handle_error(request, address)

    @contextmanager
    def attending(self):
        with self.idle:
            self.serving += 1
        try:
            yield
        finally:
            with self.idle:
                self.serving -= 1
                self.idle.notify_all()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def do_POST(self):
        with self.server.attending():
            size = self.headers.get("Content-Length", "")
            if not size.isdecimal() or int(size) > BODY:
                self.close_connection = True  # El cuerpo sigue en camino y no se va a leer.
                return self._send(413 if size.isdecimal() else 411)
            body = self.rfile.read(int(size))
            client = self._client()
            if client is None:
                return self._send(403)
            if self.path != ROUTE:
                return self._send(404)
            try:
                message = json.loads(body)
            except (ValueError, RecursionError):
                return self._send(400, mcp_catalog.error(None, -32700, "No es JSON."))
            reply = mcp_catalog.respond(message, client.kind, lambda m: self.server.owner._tool(client, m))
            self._send(200 if reply else 202, reply)

    def do_GET(self):
        self._send(405 if self._client() else 403)

    do_DELETE = do_GET

    def _client(self):
        # Una página web abierta en este equipo puede llamar a 127.0.0.1, pero manda Origin o un Host distinto.
        if "Origin" in self.headers or self.headers.get("Host") != self.server.host:
            return None
        return self.server.owner._who(self.headers)

    def _send(self, code, message=None):
        body = json.dumps(message).encode() if message else b""
        self.send_response(code)
        if body:
            self.send_header("Content-Type", "application/json")
        if code == 405:
            self.send_header("Allow", "POST")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


# ---- lo que encuentra el puente ----
def publish(folder, *, url=None, key=None):
    """Dice a los agentes externos dónde está la app o, sin `url`, que se ha cerrado. Devuelve si lo ha escrito.

    Que exista el archivo es el permiso de la persona, así que cerrar nunca lo crea. Lo de otra copia abierta de la
    app no se toca.
    """
    folder = Path(folder)
    server = (mcp_bridge.read(folder / ACCESS) or {}).get("server") or {}
    own = server.get("pid") == os.getpid()
    if not own and (url is None or _open_elsewhere(server)):
        return False
    script = folder / COMMAND
    words = [sys.executable, "-B", str(SOURCE_DIR / "mcp_bridge.py"), str(folder / ACCESS)]
    atomic_write_text(script, f"#!/bin/sh\nexec {shlex.join(words)}\n")
    script.chmod(0o700)
    # El archivo temporal de atomic_write_json nace con permiso solo para este usuario, y lo conserva.
    atomic_write_json(folder / ACCESS, {
        "schema": "app-access/1", "launch": _launch(),
        "server": {"url": url, "key": key, "pid": os.getpid()} if url else None})
    return True


def unpublish(folder):
    """Quita el permiso."""
    for name in (ACCESS, COMMAND):
        (Path(folder) / name).unlink(missing_ok=True)


def _open_elsewhere(server):
    link = mcp_bridge.reach(server, 1)
    if link:
        link.close()
    return link is not None


def _launch():
    """Cómo se abre esta misma app. La instalada ejecuta Python en su propio proceso: solo `open` conserva su icono."""
    bundle = next((p for p in _executable().parents if p.suffix == ".app"), None)
    if bundle and bundle.name != "Python.app":
        return {"argv": ["/usr/bin/open", "-a", str(bundle)], "cwd": str(bundle.parent), "env": {}}
    env = {name: value for name, value in os.environ.items()
           if (name == "PATH" or name.startswith(("PYTHON", "TRANSCRIPTOR_"))) and name not in PRIVATE}
    return {"argv": [sys.executable, str(SOURCE_DIR / "app.py")], "cwd": str(SOURCE_DIR), "env": env}


def _executable():
    """El programa que se está ejecutando de verdad. `sys.executable` señala siempre al Python del entorno."""
    if sys.platform != "darwin":
        return Path(sys.executable)
    size = ctypes.c_uint32(4096)
    path = ctypes.create_string_buffer(size.value)
    failed = ctypes.CDLL(None)._NSGetExecutablePath(path, ctypes.byref(size))
    return Path(sys.executable if failed else os.fsdecode(path.value)).resolve()
