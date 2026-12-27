"""Un turno del agente que dirige, con Claude o con Codex, conectado a las herramientas de la app.

Los transportes de los analistas rechazan cualquier herramienta y no guardan la conversación. Aquí hace falta lo
contrario: un proceso por turno que reanuda la misma conversación y solo tiene las herramientas de la app.
`turn` no lanza errores: cuenta cómo acabó y `agent_run.end_turn` decide qué hacer.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import app_paths
import claude_local
import codex_local
from agent_process import Update, brief, environment, follow
from ai_agents import NAMES

TURN_TIMEOUT = 45 * 60
SILENCE = {"claude": 10 * 60, "codex": 20 * 60}  # s sin líneas ni órdenes. Codex no escribe mientras piensa.
KEY = "TRANSCRIPTOR_MCP_KEY"
PULSE = 2  # s entre señales de vida.
CLOSED = b"\0\n"  # Lo escribe la app detrás de la última línea del programa.
GONE = {"claude": "La sesión de Claude ya no es válida. Vuelve a iniciar sesión para continuar.",
        "codex": "Se necesita la sesión de ChatGPT en Codex. Ejecuta codex login en Terminal."}


@dataclass(frozen=True)
class Result:
    end: str  # hecho, cancelado, cuenta, limite, red, sesion, contexto o caido.
    session: str | None = None
    tokens: int = 0  # Lo que cuenta como gasto: la entrada que no estaba en caché y la salida.
    context: int | None = None  # Lo que ocupa la conversación. Codex no lo dice.
    message: str = ""
    until: float | None = None  # Segundos Unix. Solo con «limite», si se sabe.
    model: str = ""


# Comprueban la cuenta y devuelven el principio de la orden. Los ensayos ponen aquí el agente simulado.
PROGRAMS = {"claude": lambda: [claude_local._check_login()], "codex": lambda: [codex_local._check_login()]}


def guide():
    """Las instrucciones de quien dirige, sin la cabecera de la skill."""
    path = app_paths.SOURCE_DIR / "skills" / "orquestador" / "SKILL.md"
    try:
        body = path.read_text(encoding="utf-8-sig").partition("\n---\n")[2].strip()
    except (OSError, UnicodeError) as error:
        raise ValueError("No se pudieron leer las instrucciones del agente. Reinstala la app.") from error
    if not body:
        raise ValueError("Las instrucciones del agente están incompletas. Reinstala la app.")
    return body


# ---- órdenes ----
def _key_file(folder):
    """Lleva el PID porque se pueden abrir dos copias de la app con proyectos distintos."""
    return Path(folder, f"turno-{os.getpid()}.json")


def _claude(agent, session, url, key, folder, system):
    """(argumentos, entorno, marca). La clave va en un archivo privado, nunca en la orden, que cualquiera puede ver."""
    path = _key_file(folder)
    path.unlink(missing_ok=True)
    server = {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {key}"}, "timeout": 120_000,
              "alwaysLoad": True}
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump({"mcpServers": {"transcriptor": server}}, file)
    args = ["-p", "--output-format", "stream-json", "--include-partial-messages", "--verbose", "--restricted",
            "--setting-sources", "", "--strict-mcp-config", "--mcp-config", str(path), "--tools", "",
            "--allowedTools", "mcp__transcriptor__*", "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--disable-slash-commands", "--system-prompt", system, "--model", agent["model"]]
    if agent["effort"] != claude_local.NO_EFFORT:
        args += ["--effort", agent["effort"]]
    args += ["--resume" if session["turns"] else "--session-id", session["id"]]
    env = {**environment("CLAUDE_CONFIG_DIR"), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_ARTIFACT": "1",
           "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "MCP_PROTOCOL_NEGOTIATION": "legacy", "DISABLE_AUTOUPDATER": "1"}
    return args, env, str(path)


def _codex(agent, session, url, key, folder, system):
    def quoted(text):
        return json.dumps(text, ensure_ascii=False)  # TOML no admite los emojis partidos en dos que escribe ASCII.

    settings = {
        "web_search": quoted("disabled"), "project_doc_max_bytes": 0, "tool_output_token_limit": 20_000,
        "developer_instructions": quoted(system), "model_reasoning_effort": quoted(agent["effort"]),
        "mcp_servers.transcriptor.url": quoted(url),
        "mcp_servers.transcriptor.bearer_token_env_var": quoted(KEY),
        "mcp_servers.transcriptor.required": "true", "mcp_servers.transcriptor.tool_timeout_sec": 120,
        "mcp_servers.transcriptor.default_tools_approval_mode": quoted("approve"),
    }
    common = ["--ignore-user-config", "--skip-git-repo-check"]
    for name in ("shell_tool", "unified_exec", "hooks", "apps", "plugins"):
        common += ["--disable", name]
    for name, value in settings.items():
        common += ["-c", f"{name}={value}"]
    common += ["--model", agent["model"], "--json"]
    args = ["exec", "--sandbox", "read-only"]
    args += ["resume", *common, session["id"], "-"] if session["turns"] else ["--no-subagents", *common, "-"]
    return args, {**environment("CODEX_HOME"), KEY: key}, url


# ---- lo que escribe cada programa ----
class _Claude:
    def __init__(self, session, model, emit):
        self.session, self.model, self.emit = session["id"], model, emit
        self.outcome, self.reason, self.limit, self.usage, self.pulse = {}, None, {}, {}, 0.0

    def handle(self, event):
        kind, subtype = event.get("type"), event.get("subtype")
        if kind == "stream_event" or subtype == "thinking_tokens":
            self._partial(event.get("event") or {})
        elif kind == "system" and subtype == "init":
            self.session, self.model = event.get("session_id") or self.session, event.get("model") or self.model
            self.emit("started", "Turno iniciado en Claude")
        elif kind == "system" and subtype == "api_retry":
            self.emit("retry", f"Claude reintenta la conexión · {event.get('attempt')} de {event.get('max_retries')}")
        elif kind == "system" and subtype == "model_refusal_fallback":
            self.model = event.get("fallback_model") or self.model
            self.emit("retry", f"Claude continúa con {event.get('fallback_model') or 'otro modelo'}")
        elif kind == "rate_limit_event":
            self.limit = event.get("rate_limit_info") or {}
        elif kind == "assistant":
            self.reason, message = event.get("error"), event.get("message") or {}
            if message.get("usage") and not self.reason:  # Llega una vez por bloque: cuenta la última de cada mensaje.
                self.usage[message.get("id")] = message["usage"]
            for block in message.get("content") or ():
                if block.get("type") == "thinking" and block.get("thinking", "").strip():
                    self.emit("summary", brief(block["thinking"]))
        elif kind == "result":
            self.outcome = event

    def _partial(self, event):
        # Al empezar un mensaje la salida aún no se conoce. La cuenta final llega en este trozo.
        if event.get("type") == "message_delta" and event.get("usage") and self.usage:
            last = next(reversed(self.usage))
            self.usage[last] = {**self.usage[last], **{k: v for k, v in event["usage"].items() if v}}
        if time.monotonic() - self.pulse >= PULSE:
            self.pulse = time.monotonic()
            self.emit("pulse", "")

    def ok(self):
        return bool(self.outcome) and not self.outcome.get("is_error") and not self._refused()

    def _refused(self):  # Puede llegar sin marcarse como error.
        return self.outcome.get("stop_reason") == "refusal"

    def spent(self):
        """(gasto del turno, tamaño de la conversación)."""
        rows = [self.outcome["usage"]] if self.outcome.get("usage") else self.usage.values()
        fresh = sum(_count(row, "input_tokens", "cache_creation_input_tokens", "output_tokens") for row in rows)
        if not self.usage:
            return fresh, None
        last = self.usage[next(reversed(self.usage))]
        return fresh, _count(last, "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")

    def failure(self, errors):
        """(final, mensaje, hora). Mira los mismos campos que `claude_local._failure`."""
        said = brief(" ".join(str(t) for t in (self.outcome.get("result"), *(self.outcome.get("errors") or ())) if t), 220)
        status, end = self.outcome.get("api_error_status") or 0, self.outcome.get("terminal_reason")
        text, refused = f"{said} {errors}", "Claude rechazó la petición." + (f" · {said}" if said else "")
        if self._refused():  # Va primero: lo que dice es del modelo, y podría parecer otra causa.
            return "cuenta", refused, None
        if self.reason in ("rate_limit", "billing_error") or status == 429 or self.limit.get("status") == "rejected":
            return "limite", "Límite de uso de Claude alcanzado.", _until(self.limit)
        if self.reason in ("authentication_failed", "oauth_org_not_allowed") or status == 401 or _has(
                text, "not logged in|/login"):
            return "cuenta", GONE["claude"], None
        if end == "prompt_too_long" or _has(text, "too long"):
            return "contexto", "La conversación no cabe en el modelo.", None
        if self.reason == "model_not_found" or status == 404:
            return "cuenta", "Tu cuenta de Claude no puede usar este modelo. Elige otro.", None
        if _has(text, "no conversation found"):
            return "sesion", "La conversación ya no existe.", None
        if self.reason in ("overloaded", "server_error") or status >= 500:
            return "red", "Claude está saturado ahora mismo.", None
        if _has(text, NETWORK):
            return "red", "Claude no pudo conectar.", None
        if self.reason == "invalid_request" or 400 <= status < 500:
            return "cuenta", refused, None
        return "caido", "Claude no completó el turno." + (f" · {said}" if said else ""), None


class _Codex:
    def __init__(self, session, model, emit):
        self.session, self.model, self.emit = session["id"], model, emit
        self.done, self.failed, self.error, self.tokens = False, False, "", 0

    def handle(self, event):
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "thread.started":
            self.session = event.get("thread_id") or self.session
        elif kind == "turn.started":
            self.emit("started", "Turno iniciado en Codex")
        elif kind == "item.completed" and item.get("type") == "reasoning" and (item.get("text") or "").strip():
            self.emit("summary", brief(item["text"]))
        elif kind == "turn.completed":
            usage, self.done = event.get("usage") or {}, True
            self.tokens = _count(usage, "input_tokens", "output_tokens") - _count(usage, "cached_input_tokens")
        elif kind in ("error", "turn.failed"):
            self.failed |= kind == "turn.failed"
            self.error = str(event.get("message") or (event.get("error") or {}).get("message", ""))
            if kind == "error" and "reconnecting" in self.error.lower():
                self.emit("retry", "Codex está intentando reconectar")

    def ok(self):
        return self.done and not self.failed

    def spent(self):
        return self.tokens, None

    def failure(self, errors):
        text = f"{self.error} {errors}"
        for pattern, end, message in (
            ("usage limit|quota|rate limit", "limite", "Límite de uso de Codex alcanzado."),
            ("context length|too long|context window", "contexto", "La conversación no cabe en el modelo."),
            ("not logged in|codex login|unauthorized|refresh token", "cuenta", GONE["codex"]),
            (r"model\b.*(not supported|does not exist|not found|not available)", "cuenta",
             "Tu cuenta de ChatGPT no puede usar este modelo. Elige otro."),
            (r"(session|thread|rollout|conversation)\b.*not found|no (rollout|saved session|session|thread|conversation)",
             "sesion", "La conversación ya no existe."),
            (NETWORK, "red", "Codex no pudo conectar."),
            ("invalid_request|bad request", "cuenta", "Codex rechazó la petición."),
        ):
            if _has(text, pattern):
                return end, message, None
        return "caido", "Codex no completó el turno.", None


NETWORK = (r"connection|network|stream disconnected|reconnecting|timed? ?out|fetch failed|offline|overloaded|high demand"
           r"|ECONN|ENOTFOUND|\b50[0234]\b")
_BUILD, _READ = {"claude": _claude, "codex": _codex}, {"claude": _Claude, "codex": _Codex}


def _has(text, pattern):
    return re.search(pattern, text, re.I) is not None


def _count(usage, *names):
    return sum(n for name in names if isinstance(n := usage.get(name), int))


def _until(limit):
    """La hora de renovación en segundos. Claude la da a veces en milisegundos."""
    try:
        when = float(limit["resetsAt"])
        return when / 1000 if when > 1e11 else when
    except (KeyError, TypeError, ValueError):
        return None


# ---- el turno ----
def turn(agent, session, text, *, url, key, folder, system, cancel, progress, started, alive):
    """Lanza un turno y espera a que acabe. `folder` es STATE_DIR y `session`, la del encargo.

    `progress(Update)` y `started(pid, marca)` se llaman desde este hilo. `alive()` da el momento de la última orden."""
    if cancel.is_set():
        return Result("cancelado")
    name = agent["agent"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._\[\]-]*", agent["model"]) or not re.fullmatch("[a-z_]+", agent["effort"]):
        return Result("cuenta", message="Modelo o razonamiento inválido.")
    # Viene de un archivo del proyecto, que pudo escribir cualquiera: no puede colar una opción del programa.
    if session["id"] is not None and not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", str(session["id"])):
        return Result("sesion", message="La conversación guardada no es válida.")

    def emit(kind, said):
        if progress and not cancel.is_set():
            progress(Update(kind, said))

    reader = _READ[name](session, agent["model"], emit)
    try:
        head = PROGRAMS[name]()
    except ValueError as error:
        # Que el programa tarde en contestar no dice nada de la cuenta: se repite.
        late = isinstance(error.__context__, subprocess.TimeoutExpired)
        return Result("caido" if late else "cuenta", message=str(error))
    except Exception:
        return Result("caido", message=f"{NAMES[name]} no responde.")
    try:
        place = Path(folder, "agente")
        place.mkdir(parents=True, exist_ok=True)
        args, env, mark = _BUILD[name](agent, session, url, key, folder, system)
        end, message, until = _run(name, [*head, *args], env, place, text, reader, bool(session["turns"]), cancel,
                                   lambda pid: started(pid, mark), alive)
    except Exception as error:  # Un turno sin final dejaría el encargo esperando para siempre.
        end, message, until = "caido", f"{NAMES[name]} no completó el turno ({type(error).__name__}).", None
    finally:
        with suppress(OSError):
            _key_file(folder).unlink(missing_ok=True)
    return Result(end, reader.session, *reader.spent(), message, until, reader.model)


def _kill(p):
    """El programa y su grupo, aunque él ya haya acabado: pudo dejar vivo a otro."""
    with suppress(OSError):
        os.killpg(p.pid, signal.SIGKILL) if os.name == "posix" else p.kill()


def _run(name, command, env, place, text, reader, resumed, cancel, started, alive):
    """(final, mensaje, hora) de un proceso."""
    if cancel.is_set():  # Comprobar la cuenta puede tardar.
        return "cancelado", "", None
    loose, finished, mute = deque(maxlen=50), threading.Event(), threading.Event()
    lines, last = 0, time.monotonic()

    def handle(event):
        nonlocal lines, last
        lines, last = lines + 1, time.monotonic()
        reader.handle(event)

    def events():
        """Sus líneas hasta que acaba. No espera a que se cierre la salida, que pudo heredar otro proceso."""
        for line in out:
            if line == CLOSED:
                return
            try:
                json.loads(line)
            except ValueError:  # Murió escribiéndola, o es un texto suelto que quizá diga qué pasó.
                if not line.startswith(b"{"):
                    loose.append(line[:1000])
            else:
                yield line

    read, write = os.pipe()
    with (open(read, "rb") as out, open(write, "wb", 0) as tap, tempfile.TemporaryFile() as errors,
          subprocess.Popen(command, cwd=place, env=env, stdin=subprocess.PIPE, stdout=tap, stderr=errors,
                           start_new_session=True) as p):
        p.stdout = events()

        def watch():
            try:
                while p.poll() is None:
                    if time.monotonic() - max(last, alive() or 0) > SILENCE[name]:
                        mute.set()
                        _kill(p)
                    time.sleep(0.1)
            finally:
                _kill(p)
                if not finished.is_set():
                    with suppress(OSError):
                        tap.write(b"\n" + CLOSED)

        watcher = threading.Thread(target=watch, daemon=True)
        try:
            watcher.start()
            started(p.pid)
            follow(p, text, cancel, TURN_TIMEOUT, handle, name=NAMES[name])
        except InterruptedError:
            return "cancelado", "", None
        except TimeoutError:
            return "caido", f"{NAMES[name]} no terminó el turno en {TURN_TIMEOUT // 60} minutos.", None
        finally:
            finished.set()
            _kill(p)
            watcher.join(2)
        errors.seek(max(0, errors.seek(0, os.SEEK_END) - 50_000))
        said = b"".join([*loose, errors.read()]).decode("utf-8", "replace")
    if reader.ok() and (p.returncode == 0 or mute.is_set()):
        return "hecho", "", None
    if mute.is_set():
        return "caido", f"{NAMES[name]} dejó de responder.", None
    # Lo que escribe en stderr solo sirve para saber qué pasó: ni se enseña ni se guarda.
    end, message, until = reader.failure(said)
    if end == "caido" and resumed and not lines:
        return "sesion", "La conversación ya no existe.", None
    return end, message, until


# ---- lo que dejó otro arranque ----
def sweep(turn):
    """Cierra el proceso que dejó vivo un arranque anterior y borra su clave. Sin su marca, ese PID ya es de otro."""
    pid, mark = (turn or {}).get("pid"), (turn or {}).get("mark")
    # Sale de un archivo del proyecto, que pudo escribir cualquiera: solo se toca lo que tiene la forma de lo nuestro.
    file = isinstance(mark, str) and re.fullmatch(r"turno-\d+\.json", Path(mark).name)
    if not file and not re.fullmatch(r"http://127\.0\.0\.1:\d+/mcp", str(mark)):
        return
    if os.name == "posix" and type(pid) is int and pid > 1:
        with suppress(OSError, subprocess.SubprocessError):
            # Con otro idioma, ps cambia los acentos de la ruta y la marca no se encontraría.
            shown = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, timeout=5,
                                   env={**environment(), "LC_ALL": "C.UTF-8"}).stdout.decode("utf-8", "replace")
            if mark in shown:
                os.killpg(pid, signal.SIGKILL)
    if file:
        with suppress(OSError):
            Path(mark).unlink(missing_ok=True)
