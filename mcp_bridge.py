"""El puente entre un agente externo y la app: MCP por stdin y stdout, y de ahí al servidor HTTP de la app.

    python mcp_bridge.py STATE_DIR/mcp.json

Contesta lo que no depende de la app, esté abierta o no, y reenvía cada orden sin mirarla: la app puede ser de otra
versión y es quien la valida. No sabe nada del encargo y relee el archivo en cada orden. Su stdout es el protocolo: aquí
no se escribe nada más en él.
"""

from __future__ import annotations

import http.client
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

import mcp_catalog

TIMEOUT = 55  # s. Codex corta a los 60 y la orden más lenta de la app tarda 45.
WAIT = 45  # s. Lo que dura una espera corta, y lo que se espera a que la app se abra.
PULSE = 30  # s entre avisos de progreso. Claude Code corta a los 30 min sin ninguno.
PATIENCE = 2 * 3600


class Unavailable(Exception):
    """La app no ha contestado. Sus argumentos son los de `mcp_catalog.refusal`."""


def read(path):
    """Lo que dejó escrito la app, o None si la persona no permite agentes externos."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def reach(server, timeout):
    """Una conexión con la app, o None si está cerrada. El proceso solo no basta: el sistema reutiliza los números."""
    if not server or not alive(server["pid"]):
        return None
    address = urlsplit(server["url"])
    link = http.client.HTTPConnection(address.hostname, address.port, timeout=timeout)
    try:
        link.connect()
    except OSError:
        return None
    return link


def alive(pid):
    if os.name == "nt":
        return True  # Allí os.kill(pid, 0) no pregunta, interrumpe. Decide la conexión.
    try:
        os.kill(pid, 0)
    except OSError as error:
        return isinstance(error, PermissionError)  # Existe, pero es de otro usuario.
    return True


class Bridge:
    def __init__(self, path, say):
        self.path, self.say = Path(path), say
        self.name = "desconocido"
        self.client = f"p-{os.getppid()}"  # Varias copias del puente, o una nueva, son el mismo agente.
        self.cancelled, self.app, self.opening = set(), None, threading.Lock()

    def receive(self, message):
        """Atiende un mensaje. Cada orden va en su hilo, para que una espera no detenga a las demás."""
        if isinstance(message, dict) and message.get("method") == "tools/call":
            threading.Thread(target=self._answer, args=(message,), daemon=True).start()
        else:
            self._answer(message)

    def _answer(self, message):
        try:
            if isinstance(message, dict):
                self._note(message.get("method"), message.get("params") or {})
            reply = mcp_catalog.respond(message, "externo", self._call)
        except Exception:  # Sin respuesta, el agente esperaría para siempre.
            traceback.print_exc()
            order = message.get("id")
            reply = order is not None and mcp_catalog.error(order, -32603, "El puente ha fallado.")
        if reply:
            self.say(reply)

    def _note(self, method, params):
        """Lo único que recuerda: cómo se llama su agente y qué órdenes ha cancelado."""
        if method == "initialize":
            name = str((params.get("clientInfo") or {}).get("name", ""))
            self.name = re.sub(r"[^\w .-]", "", name, flags=re.ASCII).strip()[:60] or self.name
        elif method == "notifications/cancelled":
            self.cancelled.add(params.get("requestId"))

    def _call(self, message):
        params = message["params"]
        args = params.get("arguments") or {}
        try:
            if params.get("name") == "abrir_app":
                return self._open(message)
            # Los demás programas cortan antes de tiempo una espera larga. Codex, a los 60 s.
            if (params.get("name") == "esperar_aviso" and self.name == "claude-code" and _token(params) is not None
                    and args.get("segundos", WAIT) == WAIT):
                return self._wait(message, args)
            return self._forward(message)
        except Unavailable as error:
            return {"result": mcp_catalog.result(mcp_catalog.refusal(*error.args))}

    def _forward(self, message, timeout=TIMEOUT):
        """Lo que contesta la app: su `result` o su `error`."""
        for _ in range(2):  # La app cambia de clave en cada arranque: si la rechaza, se relee una vez.
            access = read(self.path)
            if access is None:
                break
            server = access["server"]
            link = reach(server, timeout)
            if link is None:
                raise Unavailable("app_cerrada", "Transcriptor está cerrado.", "Llama a `abrir_app`.")
            try:
                link.request("POST", urlsplit(server["url"]).path, json.dumps(message).encode(), {
                    "Content-Type": "application/json", "Authorization": f"Bearer {server['key']}",
                    "X-Transcriptor-Client": self.client, "X-Transcriptor-Name": self.name})
                answer = link.getresponse()
                body = answer.read()
                if answer.status != 403:
                    reply = json.loads(body)
                    return {field: reply[field] for field in ("result", "error") if field in reply}
            except (OSError, http.client.HTTPException, ValueError):
                raise Unavailable("respuesta_perdida", "Transcriptor no ha contestado. Puede haber hecho la orden.",
                                  "Lee `estado` antes de repetirla.") from None
            finally:
                link.close()
        raise Unavailable("sin_permiso", "Pide a la persona que active Permitir agentes externos en Agente.",
                          "Cuando lo haya hecho, lee `estado`.")

    def _wait(self, message, args):
        """La espera larga de Claude Code: repite la corta y manda progreso hasta que haya algo que contar."""
        params, end = message["params"], time.monotonic() + PATIENCE
        short = {**message, "params": {**params, "arguments": {**args, "segundos": PULSE}}}
        for beat in itertools.count(1):
            reply = self._forward(short)
            if message["id"] in self.cancelled:
                return None
            if not _going(reply) or time.monotonic() >= end:
                return reply
            self.say({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                "progressToken": _token(params), "progress": beat, "message": "Sigue en curso"}})

    def _open(self, message):
        """Reenvía la orden hasta que la app la contesta, que es la señal de que está abierta."""
        end = time.monotonic() + WAIT
        failed = Unavailable("app_cerrada", "No he podido abrir Transcriptor. Ábrelo a mano.",
                             "Pide a la persona que abra Transcriptor.")
        launched = False
        while True:
            try:
                return self._forward(message, max(1, end - time.monotonic()))
            except Unavailable as error:
                if error.args[0] != "app_cerrada":
                    raise
            if not launched:
                with self.opening:  # Dos órdenes a la vez abrirían dos copias.
                    self._launch(failed)
                launched = True
            if self.app.poll() or time.monotonic() >= end:
                raise failed
            time.sleep(0.2)

    def _launch(self, failed):
        if self.app and self.app.poll() is None:
            return  # Sigue arrancando desde el intento anterior.
        access = read(self.path)
        if access is None:
            raise failed
        launch = access["launch"]
        try:
            # La app no debe morir con el puente ni escribir en su stdout, que es el protocolo.
            self.app = subprocess.Popen(
                launch["argv"], cwd=launch["cwd"], env={**os.environ, **launch["env"]}, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            raise failed from None


def _token(params):
    return (params.get("_meta") or {}).get("progressToken")


def _going(reply):
    try:
        return json.loads(reply["result"]["content"][0]["text"])["datos"]["estado"] == "sigue_en_curso"
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def main(path):
    out, lock = sys.stdout.buffer, threading.Lock()

    def say(message):
        with lock:
            out.write(json.dumps(message).encode() + b"\n")
            out.flush()

    bridge = Bridge(path, say)
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            if line.strip():
                say(mcp_catalog.error(None, -32700, "No es JSON."))
            continue
        bridge.receive(message)


if __name__ == "__main__":
    main(sys.argv[1])
