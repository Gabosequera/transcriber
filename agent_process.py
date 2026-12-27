"""Lo común a los agentes locales. Un proceso del CLI por turno, eventos JSONL y cancelación."""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from contextlib import closing
import json
import os
import queue
import signal
import threading
import time


LEFTOVER = 5  # s. Lo que se espera a que suelte la salida algo que el CLI dejó en marcha al acabar.
_running = set()


@dataclass(frozen=True)
class Update:
    """Only public CLI summaries and local milestones may reach the activity view."""

    kind: str
    text: str


class LoginRequired(ValueError):
    """El CLI está instalado y la app puede abrir su inicio de sesión."""


def environment(*own):
    # Usa el inicio de sesión del CLI sin reenviar claves de otros servicios.
    names = (
        "HOME",
        "USER",
        "LOGNAME",
        "PATH",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "SHELL",
        "SystemRoot",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "TEMP",
        *own,
    )
    return {k: os.environ[k] for k in names if k in os.environ}


def kill_group(p):
    """El proceso y lo que haya lanzado, aunque él ya haya acabado."""
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()
    except (ProcessLookupError, PermissionError):  # macOS responde lo segundo si acaba de terminar.
        pass


def stop(p):
    if p.poll() is None:
        kill_group(p)


@atexit.register
def _stop_all():
    """Los hilos que los siguen mueren con la app, a veces antes de haberlos parado."""
    for p in tuple(_running):
        stop(p)


def follow(p, prompt, cancel, timeout, handle, *, name):
    """Drain JSONL while sending a potentially large prompt, even if the CLI pauses."""
    # Only the threads wait for the pipes, and each one closes its own. A process that the CLI leaves behind may keep
    # them open, even outside its group, and then neither its end nor cancelling would be noticed.
    source, target, p.stdout, p.stdin = p.stdout, p.stdin, None, None
    _running.add(p)
    lines = queue.SimpleQueue()

    def send():
        try:
            with target:
                target.write(prompt.encode("utf-8"))
        except BrokenPipeError:
            # The CLI may report an error before consuming the input.
            pass

    def read():
        try:
            with closing(source):
                for line in source:
                    lines.put(line)
        finally:
            lines.put(None)

    writer = threading.Thread(target=send, daemon=True)
    writer.start()
    threading.Thread(target=read, daemon=True).start()
    limit = deadline = time.monotonic() + timeout
    reading = True
    try:
        while not cancel.is_set() and time.monotonic() < deadline and (reading or p.poll() is None):
            if p.poll() is not None:
                limit = min(limit, time.monotonic() + LEFTOVER)
            try:
                line = lines.get(timeout=0.15)
            except queue.Empty:
                if time.monotonic() >= limit:
                    kill_group(p)
                    break
                continue
            reading = line is not None
            if line and line.strip():
                handle(json.loads(line))
    finally:
        stop(p)
        _running.discard(p)
        writer.join(1)
        p.wait()
    if cancel.is_set():
        raise InterruptedError("Cancelado")
    if time.monotonic() >= deadline:
        raise TimeoutError(f"{name} superó una hora. Prueba con menor razonamiento.")


def brief(text, limit=900):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"
