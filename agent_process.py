"""Lo común a los agentes locales. Un proceso del CLI por turno, eventos JSONL y cancelación."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import signal
import threading
import time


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


def stop(p):
    if p.poll() is None:
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except ProcessLookupError:
            pass


def follow(p, prompt, cancel, timeout, handle, *, name):
    """Drain JSONL while sending a potentially large prompt, even if the CLI pauses."""
    finished = threading.Event()
    deadline = time.monotonic() + timeout

    def send():
        try:
            with p.stdin:
                p.stdin.write(prompt.encode("utf-8"))
        except BrokenPipeError:
            # The CLI may report an error before consuming the input.
            pass

    def watch():
        # readline and wait can both block without any more stdout to wake us.
        while not finished.wait(0.15):
            if cancel.is_set() or time.monotonic() >= deadline:
                stop(p)
                return

    writer = threading.Thread(target=send, daemon=True)
    watchdog = threading.Thread(target=watch, daemon=True)
    writer.start()
    watchdog.start()
    try:
        for line in p.stdout:
            if cancel.is_set() or time.monotonic() >= deadline:
                break
            if line.strip():
                handle(json.loads(line))
        p.wait()
    finally:
        finished.set()
        watchdog.join()
        stop(p)
        writer.join()
    if cancel.is_set():
        raise InterruptedError("Cancelado")
    if time.monotonic() >= deadline:
        raise TimeoutError(f"{name} superó una hora. Prueba con menor razonamiento.")


def brief(text, limit=900):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"
