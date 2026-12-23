"""Transporte local para edición. La sesión y el catálogo pertenecen a Codex."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

TURN_TIMEOUT = 3600


@dataclass(frozen=True)
class Update:
    """Only public CLI summaries and local milestones may reach the activity view."""

    kind: str
    text: str


def binary():
    paths = [shutil.which("codex")]
    if sys.platform == "darwin":
        for root in ("/Applications", str(Path.home() / "Applications")):
            for name in ("ChatGPT", "Codex"):
                app = Path(root, name + ".app", "Contents/Resources")
                paths.extend([app / "codex-cli/CodexCLI.app/Contents/MacOS/codex", app / "codex"])
    for path in paths:
        if path and Path(path).is_file() and os.access(path, os.X_OK):
            return str(Path(path).absolute())
    raise ValueError("Instala Codex CLI o ChatGPT y ejecuta codex login con ChatGPT.")


def _env():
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
        "CODEX_HOME",
        "SystemRoot",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "TEMP",
    )
    return {k: os.environ[k] for k in names if k in os.environ}


def _check_login():
    exe = binary()
    r = subprocess.run(
        [exe, "login", "status"],
        capture_output=True,
        timeout=12,
        cwd=Path.home(),
        env=_env(),
        text=True,
        errors="replace",
    )
    if r.returncode or "chatgpt" not in (r.stdout + r.stderr).lower():
        raise ValueError("Se necesita la sesión de ChatGPT en Codex. Ejecuta codex login en Terminal.")
    return exe


def _stop(p):
    if p.poll() is None:
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except ProcessLookupError:
            pass


def models():
    """La API local comunica también qué esfuerzos admite cada modelo de la cuenta."""
    exe = _check_login()
    with subprocess.Popen(
        [exe, "app-server", "--stdio"],
        cwd=Path.home(),
        env=_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    ) as p:
        timer = threading.Timer(20, _stop, args=(p,))
        timer.start()

        def call(method, params, i=None):
            msg = {"method": method, "params": params}
            if i is not None:
                msg["id"] = i
            print(json.dumps(msg), file=p.stdin, flush=True)
            if i is not None:
                for line in p.stdout:
                    answer = json.loads(line)
                    if answer.get("id") == i and "result" in answer:
                        return answer["result"]
                    if answer.get("id") == i and "error" in answer:
                        break
                raise ValueError("Codex no devolvió el catálogo. Actualiza el CLI y vuelve a conectar.")

        try:
            call("initialize", {"clientInfo": {"name": "transcriptor", "version": "0.5.0"}}, 1)
            call("initialized", {})
            result = {}
            cursor = None
            for i in range(2, 12):
                page = call("model/list", {"limit": 100, "cursor": cursor}, i)
                for row in sorted(page["data"], key=lambda r: not r["isDefault"]):
                    if row.get("hidden"):
                        continue
                    levels = [r["reasoningEffort"] for r in row["supportedReasoningEfforts"]]
                    default = row["defaultReasoningEffort"]
                    result[row["model"]] = [default] + [v for v in levels if v != default]
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            if not result:
                raise ValueError("La cuenta no tiene modelos de Codex disponibles.")
            return result
        finally:
            timer.cancel()
            _stop(p)


def _stream(p, data, cancel, progress):
    """Drain JSONL while sending a potentially large prompt, even if the CLI pauses."""
    finished = threading.Event()
    deadline = time.monotonic() + TURN_TIMEOUT

    def send():
        try:
            with p.stdin:
                p.stdin.write(data)
        except BrokenPipeError:
            # The CLI may report an error before consuming the input.
            pass

    def watch():
        # readline and wait can both block without any more stdout to wake us.
        while not finished.wait(0.15):
            if cancel.is_set() or time.monotonic() >= deadline:
                _stop(p)
                return

    def emit(kind, text):
        if progress and not cancel.is_set():
            progress(Update(kind, text))

    writer = threading.Thread(target=send, daemon=True)
    watchdog = threading.Thread(target=watch, daemon=True)
    writer.start()
    watchdog.start()
    last, error, done, failed = None, "", False, False
    try:
        for line in p.stdout:
            if cancel.is_set() or time.monotonic() >= deadline:
                break
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event.get("type")
            item = event.get("item") or {}
            item_type = item.get("type")
            if item_type in ("command_execution", "mcp_tool_call", "file_change", "web_search"):
                raise ValueError("Se descartó una respuesta con uso inesperado de herramientas.")
            if kind == "turn.started":
                emit("started", "Turno iniciado en Codex")
            elif kind == "item.completed" and item_type == "reasoning":
                # In exec --json this item is the published summary. Never forward
                # raw events, hidden content, partial agent messages or tool arguments.
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    text = " ".join(text.split())
                    emit("summary", text if len(text) <= 900 else text[:899] + "…")
            elif kind == "item.completed" and item_type == "agent_message":
                last = item.get("text")
            elif kind == "turn.completed":
                done = True
            elif kind in ("error", "turn.failed"):
                failed |= kind == "turn.failed"
                error = str(event.get("message") or (event.get("error") or {}).get("message", ""))
                if kind == "error" and "reconnecting" in error.lower():
                    emit("retry", "Codex está intentando reconectar")
        p.wait()
    finally:
        finished.set()
        watchdog.join()
        _stop(p)
        writer.join()
    if cancel.is_set():
        raise InterruptedError("Cancelado")
    if time.monotonic() >= deadline:
        raise TimeoutError("Codex superó una hora. Prueba con menor razonamiento.")
    if p.returncode or not last or not done or failed:
        if re.search("usage limit|quota|rate limit", error, re.I):
            raise ValueError("Límite de uso de Codex alcanzado. Reintenta más tarde.")
        if re.search("context length|too long|context window", error, re.I):
            raise ValueError(
                "El episodio excede el contexto del modelo. Reduce el historial o divide la fuente."
            )
        raise ValueError("Codex no completó el turno. Comprueba conexión, modelo y sesión de ChatGPT.")
    try:
        result = json.loads(last)
    except json.JSONDecodeError:
        raise ValueError("Codex terminó el turno con una respuesta ilegible. Vuelve a intentarlo.") from None
    emit("completed", "Respuesta recibida")
    return result


def ask(folder, prompt, schema, model, effort, cancel, *, progress=None):
    """Un turno efímero. La app decide el contexto, nunca se reanuda el último hilo del CLI."""
    if cancel.is_set():
        raise InterruptedError("Cancelado")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model) or not re.fullmatch("[a-z_]+", effort):
        raise ValueError("Modelo o razonamiento inválido.")
    if len(prompt.encode()) > 550_000:
        raise ValueError(
            "La conversación es demasiado larga para un turno. Divide el episodio o reduce el historial."
        )
    exe = _check_login()
    if cancel.is_set():
        raise InterruptedError("Cancelado")
    with tempfile.TemporaryDirectory(dir=folder, prefix="turno-") as tmp:
        schema_path = Path(tmp, "schema.json")
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        args = [
            exe,
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--no-subagents",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--disable",
            "hooks",
            "--disable",
            "apps",
            "-c",
            'web_search="disabled"',
            "-c",
            "project_doc_max_bytes=0",
            "--model",
            model,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-c",
            'model_reasoning_summary="auto"',
            "--output-schema",
            str(schema_path),
            "--json",
            "-",
        ]
        with subprocess.Popen(
            args,
            cwd=tmp,
            env=_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as p:
            return _stream(p, prompt.encode("utf-8"), cancel, progress)
