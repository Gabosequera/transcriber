"""Los turnos del agente que dirige, con procesos de prueba en lugar de Claude y Codex: ni cuentas, ni red, ni consumo.

La segunda mitad hace encargos enteros con `tools/fake_agent.py` contra un doble del servidor y de sus herramientas.
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

import agent_run as run
import agent_session
import claude_local
import codex_local
from agent_process import LoginRequired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fake_agent

CLAUDE = {"agent": "claude", "model": "claude-opus-5-6[1m]", "effort": "high"}
CODEX = {"agent": "codex", "model": "codex-simulado", "effort": "medium"}
AGENTS = {"claude": CLAUDE, "codex": CODEX}
UUID = "0b9d7c52-3c1e-4b0e-9a51-0f3a5b1c2d3e"
NEW, OLD = {"id": UUID, "turns": 0}, {"id": UUID, "turns": 2}
URL = "http://127.0.0.1:50211/mcp"
POSIX = os.name == "posix"

_CLI = """
import json, os, sys, time
from pathlib import Path

folder, args = Path(sys.argv[1]), sys.argv[2:]

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

def say(*blocks, id="m1", usage=None, **fields):
    emit("assistant", message={"id": id, "content": list(blocks), "usage": usage}, **fields)

def finish(code=0, **fields):
    emit("result", **{"subtype": "success", "is_error": False, "terminal_reason": "completed", **fields})
    sys.exit(code)

def fail(text, error=None, **fields):
    say({"type": "text", "text": text}, error=error)
    finish(1, is_error=True, result=text, **{"terminal_reason": "api_error", **fields})

def lost(message, kind="turn.failed"):
    emit("thread.started", thread_id="hilo-1")
    emit(kind, **({"message": message} if kind == "error" else {"error": {"message": message}}))
    sys.exit(1)
"""


def alive(pid, wait):
    until = time.monotonic() + wait
    while time.monotonic() < until:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.05)
    return True


class TurnTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.cancel, self.launched, self.started, self.updates = threading.Event(), [], [], []

    def turn(self, script, agent="claude", session=NEW, *, text="Prueba", timeout=20, silence=20, alive=lambda: None, **changes):
        popen = subprocess.Popen

        def launch(args, **options):
            self.launched.append((args, options))
            return popen([sys.executable, "-IBu", "-c", _CLI + dedent(script), str(self.folder), *args[1:]], **options)

        with (
            patch.dict(agent_session.PROGRAMS, {agent: lambda: [f"fake-{agent}"]}),
            patch.dict(agent_session.SILENCE, {agent: silence}),
            patch.object(agent_session, "TURN_TIMEOUT", timeout),
            patch.object(subprocess, "Popen", side_effect=launch),
        ):
            result = agent_session.turn(
                {**AGENTS[agent], **changes}, session, text, url=URL, key="CLAVE-SECRETA", folder=self.folder,
                system="Diriges el episodio.\n«Con» \"comillas\" 🎬", cancel=self.cancel, progress=self.updates.append,
                started=lambda pid, mark: self.started.append((pid, mark)), alive=alive)
        self.assertEqual(list(self.folder.glob("turno-*")), [], "La clave quedó en el disco.")
        return result

    def test_the_exact_order_for_claude(self):
        key = str(self.folder / f"turno-{os.getpid()}.json")
        script = """
            config = Path(args[args.index("--mcp-config") + 1])
            (folder / "visto.json").write_text(json.dumps({
                "config": json.loads(config.read_text()), "mode": config.stat().st_mode & 0o777,
                "text": sys.stdin.buffer.read().decode(), "cwd": os.getcwd(), "files": os.listdir()}))
            finish()
        """
        system = 'Diriges el episodio.\n«Con» "comillas" 🎬'
        for session, talk in ((NEW, "--session-id"), (OLD, "--resume")):
            with self.subTest(talk):
                self.launched.clear()
                foreign = {"ANTHROPIC_API_KEY": "ajena", "CLAUDE_CODE_SAFE_MODE": "1"}
                with patch.dict(os.environ, foreign):
                    self.assertEqual(self.turn(script, session=session, text="AVISO 4 · añadido").end, "hecho")
                args, options = self.launched[0]
                self.assertEqual(args, [
                    "fake-claude", "-p", "--output-format", "stream-json", "--include-partial-messages", "--verbose",
                    "--restricted", "--setting-sources", "", "--strict-mcp-config", "--mcp-config", key, "--tools", "",
                    "--allowedTools", "mcp__transcriptor__*", "--permission-mode", "dontAsk", "--permission-prompts", "none",
                    "--disable-slash-commands", "--system-prompt", system, "--model", "claude-opus-5-6[1m]", "--effort", "high",
                    talk, UUID])
                self.assertFalse(foreign.keys() & options["env"].keys())
                self.assertLessEqual({
                    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_ARTIFACT": "1",
                    "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "MCP_PROTOCOL_NEGOTIATION": "legacy",
                    "DISABLE_AUTOUPDATER": "1"}.items(), options["env"].items())
                self.assertNotIn("CLAVE-SECRETA", json.dumps([args, options["env"]]))
                seen = json.loads((self.folder / "visto.json").read_text(encoding="utf-8"))
                self.assertEqual(seen["config"], {"mcpServers": {"transcriptor": {
                    "type": "http", "url": URL, "headers": {"Authorization": "Bearer CLAVE-SECRETA"}, "timeout": 120000,
                    "alwaysLoad": True}}})
                self.assertEqual((seen["text"], seen["files"]), ("AVISO 4 · añadido", []))
                self.assertTrue(Path(seen["cwd"]).samefile(self.folder / "agente"))
                if POSIX:
                    self.assertEqual(seen["mode"], 0o600)
                self.assertEqual(self.started[-1][1], key)
        self.turn("finish()", effort="auto")
        self.assertNotIn("--effort", self.launched[-1][0])

    def test_the_exact_order_for_codex(self):
        script = 'emit("thread.started", thread_id="hilo-1")\nemit("turn.completed", usage={})'
        common = [
            "--ignore-user-config", "--skip-git-repo-check", "--disable", "shell_tool", "--disable", "unified_exec",
            "--disable", "hooks", "--disable", "apps", "--disable", "plugins", "-c", 'web_search="disabled"',
            "-c", "project_doc_max_bytes=0", "-c", "tool_output_token_limit=20000",
            "-c", 'developer_instructions="Diriges el episodio.\\n«Con» \\"comillas\\" 🎬"',
            "-c", 'model_reasoning_effort="medium"', "-c", f'mcp_servers.transcriptor.url="{URL}"',
            "-c", 'mcp_servers.transcriptor.bearer_token_env_var="TRANSCRIPTOR_MCP_KEY"',
            "-c", "mcp_servers.transcriptor.required=true", "-c", "mcp_servers.transcriptor.tool_timeout_sec=120",
            "-c", 'mcp_servers.transcriptor.default_tools_approval_mode="approve"', "--model", "codex-simulado", "--json"]
        self.assertEqual(self.turn(script, "codex").session, "hilo-1")
        self.assertEqual(self.launched[0][0], [
            "fake-codex", "exec", "--sandbox", "read-only", "--no-subagents", *common, "-"])
        self.turn(script, "codex", OLD)
        args, options = self.launched[1]
        self.assertEqual(args, ["fake-codex", "exec", "--sandbox", "read-only", "resume", *common, UUID, "-"])
        self.assertEqual(options["env"]["TRANSCRIPTOR_MCP_KEY"], "CLAVE-SECRETA")
        self.assertNotIn("CLAVE-SECRETA", json.dumps(args))
        self.assertEqual(self.started[0][1], URL)

    def test_what_claude_says_when_it_ends_well(self):
        result = self.turn("""
            emit("system", subtype="init", session_id="otra", model="claude-opus-5-6")
            emit("stream_event", event={"type": "content_block_delta", "delta": {"text": "BORRADOR"}})
            say({"type": "thinking", "thinking": "Comparo los\\ncortes"}, {"type": "tool_use", "name": "mcp__transcriptor__estado"},
                usage={"input_tokens": 10, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 0, "output_tokens": 1})
            emit("stream_event", event={"type": "message_delta", "usage": {"input_tokens": None, "output_tokens": 40}})
            say({"type": "text", "text": "PRIVADO"}, id="m2",
                usage={"input_tokens": 20, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 48000, "output_tokens": 1})
            emit("stream_event", event={"type": "message_delta", "usage": {"output_tokens": 90}})
            emit("system", subtype="model_refusal_fallback", fallback_model="claude-opus-4-8")
            emit("rate_limit_event", rate_limit_info={"status": "allowed", "resetsAt": 1800000000})
            finish(usage={"input_tokens": 30, "cache_creation_input_tokens": 600, "cache_read_input_tokens": 48000, "output_tokens": 130})
        """)
        self.assertEqual(result, agent_session.Result(
            end="hecho", session="otra", tokens=760, context=48210, message="", until=None, model="claude-opus-4-8"))
        self.assertEqual([u.kind for u in self.updates], ["started", "pulse", "summary", "retry"])
        self.assertEqual(self.updates[2].text, "Comparo los cortes")
        self.assertNotRegex(" ".join(u.text for u in self.updates), "BORRADOR|PRIVADO")

    def test_what_codex_says_when_it_ends_well(self):
        result = self.turn("""
            emit("thread.started", thread_id="hilo-1")
            emit("turn.started")
            emit("item.completed", item={"type": "reasoning", "text": "Comparo los\\ncortes"})
            emit("error", message="Reconnecting... 1/5")
            emit("item.completed", item={"type": "mcp_tool_call", "tool": "estado", "result": {"content": "PRIVADO"}})
            emit("turn.completed", usage={"input_tokens": 48000, "cached_input_tokens": 40000, "output_tokens": 210})
        """, "codex")
        self.assertEqual(result, agent_session.Result(
            end="hecho", session="hilo-1", tokens=8210, context=None, message="", until=None, model="codex-simulado"))
        self.assertEqual([u.kind for u in self.updates], ["started", "summary", "retry"])

    def test_every_bad_end_of_claude(self):
        limited = 'emit("rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": %s})\nfail("Límite", "rate_limit")'
        for name, script, end, until in (
            ("límite con hora", limited % "1800000000", "limite", 1_800_000_000),
            ("límite en milisegundos", limited % "1800000000500", "limite", 1_800_000_000.5),
            ("límite sin hora", limited % "None", "limite", None),
            ("límite por estado", 'fail("x", api_error_status=429)', "limite", None),
            ("límite sin más motivo", 'emit("rate_limit_event", rate_limit_info={"status": "rejected"})\nfail("x")', "limite", None),
            ("límite y texto suelto", limited.partition("\n")[0] % "1800000000" + "\nprint('Adiós')\nsys.exit(1)", "limite",
             1_800_000_000),
            ("facturación", 'fail("x", "billing_error")', "limite", None),
            ("sesión caducada", 'fail("x", "authentication_failed")', "cuenta", None),
            ("organización", 'fail("x", "oauth_org_not_allowed")', "cuenta", None),
            ("sin sesión", 'fail("Not logged in · Please run /login")', "cuenta", None),
            ("sin sesión, en un texto suelto", 'print("Not logged in")\nsys.exit(1)', "cuenta", None),
            ("401", 'fail("x", api_error_status=401)', "cuenta", None),
            ("modelo", 'fail("x", "model_not_found")', "cuenta", None),
            ("petición rechazada", 'fail("x", "invalid_request", api_error_status=400)', "cuenta", None),
            ("rechazo del modelo", 'finish(1, is_error=True, stop_reason="refusal")', "cuenta", None),
            ("rechazo sin marcar como error", 'finish(stop_reason="refusal", result="")', "cuenta", None),
            ("rechazo que parece otra causa", 'finish(stop_reason="refusal", result="Prompt is too long")', "cuenta", None),
            ("contexto", 'fail("x", "invalid_request", terminal_reason="prompt_too_long", api_error_status=400)', "contexto", None),
            ("contexto por texto", 'fail("Prompt is too long")', "contexto", None),
            ("saturado", 'fail("API Error: 529", "overloaded", api_error_status=529)', "red", None),
            ("fallo del servidor", 'fail("x", api_error_status=500)', "red", None),
            ("sin conexión", 'fail("API Error: Connection error.", "unknown")', "red", None),
            ("conversación perdida", 'finish(1, is_error=True, errors=["No conversation found with session ID: x"])', "sesion", None),
            ("algo nuevo", 'fail("Algo nuevo")', "caido", None),
            ("sin resultado", 'emit("system", subtype="init")', "caido", None),
            ("código de error", 'emit("result", is_error=False)\nsys.exit(3)', "caido", None),
            ("línea a medias", 'emit("system", subtype="init")\nprint(\'{"type":\', end="", flush=True)\nos._exit(1)', "caido", None),
            ("muere a mitad", 'emit("system", subtype="init")\nos._exit(9)', "caido", None),
            ("algo que no es un evento", 'print("[]", flush=True)\ntime.sleep(30)', "caido", None),
        ):
            with self.subTest(name):
                result = self.turn(script, session=OLD)
                self.assertEqual((result.end, result.until), (end, until))
                self.assertTrue(result.message)
        self.assertIn("Elige otro", self.turn('fail("x", api_error_status=404)').message)

    def test_a_loose_text_does_not_end_the_turn(self):
        self.assertEqual(self.turn('print("Aviso: hay una versión nueva")\nfinish()').end, "hecho")

    def test_a_turn_that_dies_also_spends(self):
        for finish in ("os._exit(1)", 'fail("x")'):
            result = self.turn(
                'say(id="m0", usage={"input_tokens": 10, "cache_read_input_tokens": 1000, "output_tokens": 5})\n' + finish)
            self.assertEqual((result.end, result.tokens, result.context), ("caido", 15, 1015))

    def test_every_bad_end_of_codex(self):
        for name, script, end in (
            ("límite", 'lost("You\'ve hit your usage limit. Try again at 3:05 PM.")', "limite"),
            ("contexto", 'lost("Your input exceeds the context window of this model")', "contexto"),
            ("sesión caducada", 'lost("unexpected status 401 Unauthorized", "error")', "cuenta"),
            ("modelo", 'lost("The model `x` does not exist or you do not have access to it")', "cuenta"),
            ("petición rechazada", 'lost("invalid_request_error")', "cuenta"),
            ("red", 'lost("stream disconnected before completion")', "red"),
            ("algo nuevo", 'lost("Algo nuevo")', "caido"),
            ("falla después de acabar", 'emit("turn.completed")\nlost("Algo nuevo")', "caido"),
            ("acaba con error", 'emit("turn.completed")\nsys.exit(1)', "caido"),
            ("sin final", 'emit("turn.started")', "caido"),
            ("conversación perdida", 'sys.exit("Error: no rollout found for thread id x")', "sesion"),
        ):
            with self.subTest(name):
                result = self.turn(script, "codex", OLD)
                self.assertEqual((result.end, result.until), (end, None))
                self.assertTrue(result.message)

    def test_a_resumed_turn_that_dies_in_silence_lost_its_conversation(self):
        for agent in AGENTS:
            for session, end in ((OLD, "sesion"), (NEW, "caido")):
                with self.subTest(agent=agent, end=end):
                    self.assertEqual(self.turn("sys.exit(1)", agent, session).end, end)
            self.assertEqual(self.turn('sys.exit("Not logged in, run codex login")', agent, OLD).end, "cuenta",
                             "Si dice por qué, se le cree.")

    def test_never_shows_what_the_program_writes_to_stderr(self):
        for agent in AGENTS:
            result = self.turn('sys.stderr.write("network RUTA-PRIVADA\\n" * 50000)\nsys.exit(1)', agent)
            self.assertEqual(result.end, "red")
            self.assertNotIn("RUTA", result.message)

    @unittest.skipUnless(POSIX, "Sin procesos de POSIX. El agente solo se ofrece en macOS.")
    def test_another_process_with_its_outputs_does_not_hold_the_turn(self):
        note = self.folder / "ayudante"
        for own_group in (False, True):
            for rest, end in (("finish()", "hecho"), ("time.sleep(120)", "cancelado")):
                with self.subTest(own_group=own_group, end=end):
                    start = time.monotonic()
                    seen = (lambda: self.cancel.set() if note.exists() else None) if end == "cancelado" else lambda: None
                    result = self.turn(f"""
                        import subprocess
                        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                                  stdin=subprocess.DEVNULL, start_new_session={own_group})
                        (folder / "nuevo").write_text(str(helper.pid))
                        os.replace(folder / "nuevo", folder / "ayudante")
                        {rest}
                    """, timeout=100, silence=100, alive=seen)
                    self.assertLess(time.monotonic() - start, 60)
                    self.assertEqual(result.end, end)
                    pid = int(note.read_text())
                    note.unlink()
                    self.cancel.clear()
                    if own_group:  # Ya no es del programa: basta con no esperarlo.
                        os.kill(pid, signal.SIGKILL)
                    self.assertFalse(alive(pid, 10))

    def test_how_long_a_turn_can_take(self):
        self.assertEqual((agent_session.TURN_TIMEOUT, agent_session.SILENCE), (45 * 60, {"claude": 10 * 60, "codex": 20 * 60}))

    def test_a_silent_turn_is_given_up(self):
        for agent in AGENTS:
            start = time.monotonic()
            result = self.turn('emit("system", subtype="init")\ntime.sleep(60)', agent, silence=0.4)
            self.assertEqual(result.end, "caido")
            self.assertIn("dejó de responder", result.message)
            self.assertLess(time.monotonic() - start, 30)
        # Los analistas o una espera larga no escriben, pero sus órdenes siguen llegando.
        self.assertEqual(self.turn("time.sleep(1.5)\nfinish()", silence=0.4, alive=time.monotonic).end, "hecho")
        said = self.folder / "acabado"
        self.assertEqual(self.turn('emit("result", is_error=False)\n(folder / "acabado").touch()\ntime.sleep(60)', silence=0.4,
                                   alive=lambda: None if said.exists() else time.monotonic()).end, "hecho",
                         "Ya había acabado: solo no se cerró.")

    def test_time_limit_and_cancellation(self):
        for agent in AGENTS:
            with self.subTest(agent):
                self.assertEqual(self.turn("time.sleep(60)", agent, timeout=0.4).end, "caido")
                timer = threading.Timer(0.4, self.cancel.set)
                timer.start()
                self.assertEqual(self.turn("time.sleep(60)", agent).end, "cancelado")
                timer.join()
                self.launched.clear()
                self.assertEqual(self.turn("finish()", agent).end, "cancelado")
                self.assertEqual(self.launched, [], "Un turno cancelado no debe arrancar nada.")
                self.cancel.clear()

    def test_cancelled_while_the_account_is_checked(self):
        def slow():
            self.cancel.set()
            return ["no-existe"]

        with patch.dict(agent_session.PROGRAMS, {"claude": slow}):
            self.assertEqual(self.direct().end, "cancelado")

    def direct(self, **changes):
        return agent_session.turn({**CLAUDE, **changes}, NEW, "", url=URL, key="k", folder=self.folder, system="",
                                  cancel=self.cancel, progress=None, started=lambda *_: None, alive=lambda: None)

    def test_the_account_is_checked_before_launching(self):
        def raises(error, cause=None):
            def check():
                try:
                    if cause:
                        raise cause
                except type(cause):
                    raise error from None
                raise error
            return check

        late = subprocess.TimeoutExpired("claude", 20)
        for check, end, message in (
            (raises(LoginRequired("Inicia sesión en Claude")), "cuenta", "Inicia sesión en Claude"),
            (raises(ValueError("Instala la app de Claude")), "cuenta", "Instala la app de Claude"),
            (raises(ValueError("Claude Code no responde"), late), "caido", "Claude Code no responde"),
            (raises(late), "caido", "Claude no responde."),
            (raises(AssertionError("Con la IA simulada no se lanza nada")), "caido", "Claude no responde."),
        ):
            with self.subTest(message=message), patch.dict(agent_session.PROGRAMS, {"claude": check}):
                result = self.direct()
                self.assertEqual((result.end, result.message), (end, message))
        for changes in ({"model": "--help"}, {"model": ""}, {"effort": "alto;"}):
            self.assertEqual(self.direct(**changes).end, "cuenta")

    def test_the_name_of_the_conversation_cannot_be_an_option(self):
        for agent in AGENTS:
            for name in ("--dangerously-skip-permissions", '-cnotify=["/bin/sh"]', "", "a b", "x\n"):
                with self.subTest(agent=agent, name=name):
                    self.assertEqual(self.turn("finish()", agent, {"id": name, "turns": 3}).end, "sesion")
        self.assertEqual(self.launched, [])

    def test_the_key_is_never_written_in_a_file_that_was_already_there(self):
        path = self.folder / f"turno-{os.getpid()}.json"
        path.write_text("ajeno", encoding="utf-8")
        self.assertEqual(self.turn("finish()").end, "hecho", "La que dejó otro arranque se cambia por una nueva.")
        path.write_text("ajeno", encoding="utf-8")
        with patch.dict(agent_session.PROGRAMS, {"claude": lambda: ["no-existe"]}), patch.object(Path, "unlink"):
            self.assertEqual(self.direct().end, "caido")
        self.assertEqual(path.read_text(encoding="utf-8"), "ajeno")

    def test_the_real_programs_are_the_ones_the_account_check_finds(self):
        for agent, module in (("claude", claude_local), ("codex", codex_local)):
            with patch.object(module, "_check_login", return_value="/ruta/programa"):
                self.assertEqual(agent_session.PROGRAMS[agent](), ["/ruta/programa"])

    def test_a_program_that_cannot_start_or_a_failed_callback_never_escape(self):
        with patch.dict(agent_session.PROGRAMS, {"claude": lambda: [str(self.folder / "no-existe")]}):
            self.assertEqual(self.direct().end, "caido")

        def broken(*_):
            raise RuntimeError("La interfaz ya no está")

        with patch.object(threading, "excepthook"):  # Sin quien vigile el silencio, el programa no se deja suelto.
            self.assertEqual(self.turn("time.sleep(60)", alive=broken).end, "caido")
        with patch.object(self, "started", None):  # `started` lanza al usarse.
            self.assertEqual(self.turn("time.sleep(60)").end, "caido")
        self.updates = type("Broken", (), {"append": broken})()
        self.assertEqual(self.turn('emit("system", subtype="init")\ntime.sleep(60)').end, "caido")


class SweepTests(unittest.TestCase):
    """Lo que deja una app que muere de golpe."""

    def setUp(self):
        root = TemporaryDirectory(prefix="ñandú ")  # Una ruta con acentos y espacios.
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)

    @unittest.skipUnless(POSIX, "Sin procesos de POSIX. El agente solo se ofrece en macOS.")
    def test_closes_the_orphan_of_each_program_and_its_key(self):
        app = """
            import os, signal, sys, threading
            sys.path.insert(0, sys.argv[1])
            import agent_session
            agent_session.PROGRAMS[sys.argv[2]] = lambda: [sys.executable, "-c", sys.argv[4]]
            def started(pid, mark):
                print(pid, mark, flush=True)
                os.kill(os.getpid(), signal.SIGKILL)
            agent_session.turn({"agent": sys.argv[2], "model": "m", "effort": "high"}, {"id": "x", "turns": 1}, "",
                               url="%s", key="k", folder=sys.argv[3], system="Uno\\nDos", cancel=threading.Event(),
                               progress=None, started=started, alive=lambda: None)
        """ % URL
        program = """
            import os, subprocess, sys, time
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            open("nuevo", "w").write(str(child.pid))
            os.replace("nuevo", f"hijo-{os.getpid()}")
            time.sleep(120)
        """
        for agent in AGENTS:
            with self.subTest(agent):
                command = [sys.executable, "-c", dedent(app), str(Path(agent_session.__file__).parent), agent, str(self.folder),
                           dedent(program)]
                said = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30).stdout
                pid, mark = said.strip().split(" ", 1)
                pid = int(pid)
                self.addCleanup(lambda pid=pid: alive(pid, 0.1) and os.killpg(pid, signal.SIGKILL))
                self.assertTrue(alive(pid, 0.3), "El programa tenía que sobrevivir a la app.")
                note, until = self.folder / "agente" / f"hijo-{pid}", time.monotonic() + 30
                while not note.exists() and time.monotonic() < until:
                    time.sleep(0.05)
                child = int(note.read_text())
                self.assertEqual(Path(mark).is_file(), agent == "claude")
                agent_session.sweep({"n": 5, "pid": pid, "mark": mark.replace("50211", "50212").replace("turno-", "turno-9")})
                self.assertTrue(alive(pid, 0.3), "Sin su marca, el proceso es de otro.")
                agent_session.sweep({"n": 5, "pid": pid, "mark": mark})
                self.assertEqual((alive(pid, 10), alive(child, 10)), (False, False))
                self.assertEqual(list(self.folder.glob("turno-*")), [])

    def test_only_touches_what_this_app_writes(self):
        mine, other = self.folder / "turno-12.json", self.folder / "importante.json"
        for path in (mine, other):
            path.write_text("{}", encoding="utf-8")
        with patch.object(subprocess, "run") as ps, patch.object(os, "killpg", create=True) as kill:
            ps.return_value.stdout = b"una orden cualquiera"
            for turn in (None, {}, {"pid": 4312, "mark": None}, {"pid": 4312, "mark": ""}, {"pid": 4312, "mark": str(other)},
                         {"pid": 4312, "mark": "http://ejemplo.com/mcp"}):
                agent_session.sweep(turn)
            ps.assert_not_called()
            for pid in (None, 0, 1, -5, True, "4312"):
                agent_session.sweep({"pid": pid, "mark": URL})
            ps.assert_not_called()
            agent_session.sweep({"pid": 4312, "mark": str(mine)})
            kill.assert_not_called()
        self.assertEqual((mine.exists(), other.exists()), (False, True))


class GuideTests(unittest.TestCase):
    def test_the_instructions_come_without_their_header(self):
        with TemporaryDirectory() as root, patch.object(agent_session.app_paths, "SOURCE_DIR", Path(root)):
            path = Path(root, "skills", "orquestador", "SKILL.md")
            with self.assertRaisesRegex(ValueError, "Reinstala"):
                agent_session.guide()
            path.parent.mkdir(parents=True)
            for text, body in (("---\nname: orquestador\n---\n\n# Dirige\n---\nMás\n", "# Dirige\n---\nMás"), ("---\nx\n---\n", None),
                               ("sin cabecera", None)):
                path.write_text(text, encoding="utf-8")
                if body:
                    self.assertEqual(agent_session.guide(), body)
                else:
                    with self.assertRaisesRegex(ValueError, "incompletas"):
                        agent_session.guide()


# ---- encargos enteros con el agente simulado ----
ARGS = {  # Los argumentos del contrato. Los que llevan «!» son obligatorios.
    "estado": "", "leer_guion": "version desde hasta buscar solo_sin_leer numerada cursor", "leer_cortes": "solo_sin_juicio cursor",
    "leer_pausas": "tipo cursor", "leer_analisis": "id cursor", "leer_camaras": "cursor", "leer_shorts": "id cursor",
    "leer_voces": "cursor", "preparar": "", "pedir_analisis": "objeto!", "pedir_propuesta": "instruccion!",
    "pedir_correccion": "texto!", "rectificar": "cortes pausas de_analisis excepto", "repetir_continuidad": "",
    "pedir_shorts": "instruccion otra_vez", "exportar": "que!", "juzgar": "juicios!", "aprobar": "fase! resumen! reservas",
    "resolver_propuesta": "accion! motivo!", "editar_short": "id! estado tramos motivo!", "actualizar_shorts": "",
    "terminar": "informe!"}
KINDS = {"preparar": "preparacion", "pedir_analisis": "analisis", "pedir_propuesta": "propuesta", "pedir_correccion": "correccion",
         "rectificar": "rectificacion", "pedir_shorts": "shorts", "exportar": "exportacion"}
SAID = [f"p{n}" for n in range(1, 301)]  # Lo que se dice. La palabra 25 es la que hace falta para entender la 45.


class Studio:
    """Un doble de la app: el servidor por HTTP y unas herramientas que siguen las formas y las puertas del contrato."""

    def __init__(self, folder, agent):
        self.folder, self.agent, self.key, self.lock, self.now = folder, agent, None, threading.RLock(), 1_800_000_000.0
        self.doc = run.new({"text": "Prepara el episodio", "files": [], "shorts": {"minimum": 1}}, agent, "propio")
        self.version, self.words, self.draft, self.applied, self.judged = 0, False, None, None, {}
        self.pauses = {"P001": ["dudosa", "acortar", False], "P002": ["muerta", "quitar", False]}
        self.shorts, self.files, self.readings, self.read = {}, {}, {}, set()
        self.effects, self.calls, self.refused, self.done = {}, [], [], Counter()
        self.told, self.given = {}, set()
        self.broken = self.stale = self.touched = False  # Borrador que no vale, shorts caducados, y si la persona ya cambió algo.

        studio = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                allowed = studio.key and self.headers["Authorization"] == f"Bearer {studio.key}" and self.path == "/mcp"
                answer = studio.protocol(body) if allowed else None
                data = json.dumps(answer).encode() if answer else b""
                self.send_response(200 if answer else 202 if allowed else 403)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def protocol(self, body):
        method, params = body["method"], body["params"]
        if "id" not in body:
            return None
        if method == "initialize":
            result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {}}
        elif method == "tools/list":
            result = {"tools": [{"name": name} for name in ARGS]}
        elif params["name"] not in ARGS:
            self.refused.append(params["name"])
            return {"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32602, "message": "No existe"}}
        else:
            with self.lock:
                reply = self.call(params["name"], params["arguments"])
            quoted = reply.pop("ajeno", None)
            texts = [json.dumps(reply, ensure_ascii=False)]
            if quoted:
                body_text = quoted["texto"] if quoted.keys() == {"texto"} else json.dumps(quoted, ensure_ascii=False)
                texts.append(f"{run.CITED}\n{body_text}")
            result = {"content": [{"type": "text", "text": text} for text in texts], "isError": not reply["ok"]}
        return {"jsonrpc": "2.0", "id": body["id"], "result": result}

    # Lo que hace la app con cada orden
    def call(self, name, args):
        known = ARGS[name].split()
        if args.keys() - {k.strip("!") for k in known} or {k[:-1] for k in known if k[-1] == "!"} - args.keys():
            raise AssertionError(f"{name} no admite {args}")
        self.calls.append(name)
        if name == "estado" or name.startswith("leer_"):
            reply = {"ok": True, "cursor": None, **getattr(self, name)(**args)}
            return self.answer(reply)
        doc, digest = self.doc, json.dumps([name, args], sort_keys=True)
        if doc["status"] != "activo":
            return {"ok": False, "error": "pausado"}
        never = name in ("juzgar", "aprobar", "terminar")
        same = None if never else run.repeated(doc, digest, str(self.version))
        busy = doc["jobs"]["main"] or doc["jobs"]["prep"] and args != {"objeto": "episodio"}
        if same:
            job = {"id": same["job"], "estado": "en_marcha"} if "job" in same else same["reply"]
            return self.answer({"ok": True, "repetida": True, "trabajo": job if "id" in job else None})
        if busy:
            return self.refuse(name, "ocupada")
        if name == "resolver_propuesta" and not self.touched:  # La persona toca algo mientras el agente decide.
            self.touched = True
            run.notice(doc, "persona", "terminado", "Cambió zonas.", "leer_timeline")
        if any(row["kind"] == "persona" and row["state"] == "pendiente" for row in doc["notices"]):
            return self.refuse(name, "conflicto")
        reply = getattr(self, name)(**args)
        if not reply["ok"]:
            self.refused.append(name)
            return self.answer(reply)
        doc.update(idle=0, wanted=0)
        if not never:
            self.done[digest, reply.pop("version", self.version)] += 1
            if not reply.get("trabajo"):
                self.version += 1
                run.remember(doc, digest, str(self.version), {})
        return self.answer(reply)

    def refuse(self, name, error, **more):
        self.refused.append(name)
        return self.answer({"ok": False, "error": error, **more})

    def answer(self, reply):
        rows = run.take(self.doc, self.doc["turn"]["n"])
        self.told[self.doc["turn"]["n"]] |= {row["seq"] for row in rows}
        run.reopen(self.doc, self.contents())
        return {"avisos": [{"seq": row["seq"]} for row in rows], **reply}

    def launch(self, name, effect, *, slot="main", round=None, quick=False, digest=None, by="orquestador", **args):
        digest = digest or json.dumps([name, args], sort_keys=True)
        job = run.start_job(self.doc, slot, KINDS.get(name, name), digest, "b", {}, round=round, quick=quick, by=by)
        self.effects[slot] = effect
        version = self.version
        if quick:
            self.finish(slot)
        return {"ok": True, "version": version, "trabajo": {"id": job, "estado": "terminado" if quick else "en_marcha"}}

    def finish(self, slot):
        job = self.doc["jobs"][slot]
        result = self.effects.pop(slot)() or "terminado"
        self.version += 1
        run.end_job(self.doc, slot, result, "Hecho", "estado", self.now)
        if result == "terminado":
            run.remember(self.doc, job["digest"], str(self.version), {"id": job["id"], "estado": "terminado"})
        if job["kind"] == "preparacion":
            run.close_gate(self.doc, "preparar", None, "", [])
        if job["kind"] == "salida":
            run.exited(self.doc, "cortes", [{"ref": "w21-40"}])
        if set(self.files) == {"episodio", "shorts"}:
            run.close_gate(self.doc, "exportar", "x", "", [])
        run.reopen(self.doc, self.contents())

    # Lecturas
    def estado(self):
        doc = self.doc
        jobs = [{"id": job["id"], "tipo": job["kind"]} for job in doc["jobs"].values() if job]
        return {"datos": {"situacion": doc["status"], "fase": run.phase(doc), "puertas": run.gate_states(doc), "trabajos": jobs}}

    def cuts(self):
        return self.draft if self.draft is not None else self.applied or []

    def leer_guion(self, version="programa", desde=1, hasta=300, solo_sin_leer=False, cursor=None):
        gone = {n for a, b in self.cuts() for n in range(a, b + 1)} if version == "programa" else set()
        lines = []
        for first in range(1, 301, 10):
            kept = [n for n in range(first, first + 10) if n not in gone]
            if kept and first <= hasta and desde <= first + 9 and not (solo_sin_leer and tuple(kept) in self.read):
                lines.append((kept, f"{first} · 00:00 · Ana: ‖w1-2‖ {' '.join(SAID[n - 1] for n in kept)} [P014 2,8 → 0,5 s]"))
        # El cursor es una palabra: con `solo_sin_leer` la lista encoge al leerla y una posición se saltaría líneas.
        lines = [line for line in lines if line[0][0] >= int(cursor or 0)]
        page = lines[:12]
        if version == "programa" and self.cuts():
            self.read |= {tuple(kept) for kept, _ in page}
        return {"datos": {}, "ajeno": {"texto": "\n".join(text for _, text in page)},
                "cursor": str(lines[12][0][0]) if len(lines) > 12 else None}

    def ref(self, cut):
        return f"w{cut[0]}-{cut[1]}"

    def leer_cortes(self, cursor=None):
        cuts, start = self.cuts(), int(cursor or 0)
        mode = "borrador" if self.draft is not None else "aplicado" if self.applied else "nada"
        rows = [self.row(self.ref(c), segundos=9.0, autor="ia") for c in cuts[start:start + 1]]
        said = {self.ref((a, b)): {"antes": " ".join(SAID[a - 13:a - 1]), "despues": " ".join(SAID[b:b + 12])} for a, b in cuts}
        return {"datos": {"modo": mode, "estado": "invalid" if self.broken else "warning", "cortes": rows, "problemas": [],
                          "avisos": [] if start else self.issues(), "rechazos": [] if start else self.rejected()},
                "ajeno": said, "cursor": str(start + 1) if len(cuts) > start + 1 else None}

    def row(self, ref, **fields):
        return {"ref": ref, "juicio": self.judged.get(ref), **fields}

    def issues(self):
        """Los avisos de continuidad. Uno se arregla devolviendo su corte. En el otro no hay ninguno: hay que rebatirlo."""
        rows = [self.row("aviso:000001", entre=[140, 151])] if (141, 150) in self.cuts() else []
        return [*rows, self.row("aviso:000002", entre=[60, 62])] if self.cuts() else []

    def rejected(self):
        return [self.row("rechazo:000001")] if self.cuts() else []

    def findings(self, kind):
        def row(ref, **fields):
            return self.row(f"hallazgo:{ref}", **{"gravedad": "grave", "necesita": None, **fields})

        if kind == "programa":
            rows = [row("000001", tipo="confuso", primera=45, ultima=50, necesita=[25, 30])] if (21, 40) in self.cuts() else []
            rows += [] if (201, 230) in self.cuts() else [row("000002", tipo="sobra", primera=201, ultima=230)]
            return [*rows, row("000004", tipo="confuso", primera=80, ultima=85)]  # Ningún corte lo arregla.
        if kind == "pausas":
            return [row("000003", tipo="pausa", gravedad="leve", primera=60, ultima=61)]
        return []

    def leer_analisis(self, id=None, cursor=None):
        if not self.readings:
            return {"ok": False, "error": "no_existe"}
        kind, (name, content) = list(self.readings.items())[-1]
        return {"datos": {"id": name, "objeto": kind, "vigente": content == self.reading(kind), "hallazgos": self.findings(kind)}}

    def reading(self, kind):
        return str(self.cuts()) if kind == "programa" else kind

    def leer_voces(self):
        return {"datos": {"dudas": []}, "ajeno": {"voces": {"voz_a": "Ana"}}}

    def leer_pausas(self):
        rows = [{"ref": name, "tipo": kind, "queda": 0.5, "accion": action, "respondida": answered, "tapada": False}
                for name, (kind, action, answered) in self.pauses.items()]
        return {"datos": {"larga": 1.7, "pausas": rows, "rechazos": []}}

    def leer_camaras(self):
        return {"datos": {"raros": [{"ref": "plano:000001", "juicio": self.judged.get("plano:000001")}]}}

    def leer_shorts(self, id=None):
        if id:
            self.shorts[id]["read"] = True
            return {"datos": {"ref": id}, "ajeno": {"texto": self.shorts[id]["text"]}}
        rows = [{"ref": name, "nota": 88, "nota_antigua": False, "estado": s["state"], "de_la_persona": False,
                 "juicio": self.judged.get(name)} for name, s in self.shorts.items()]
        return {"datos": {"caducado": self.stale, "shorts": rows}, "ajeno": {"faltan": ""}}

    # Trabajos
    def preparar(self):
        return self.launch("preparar", lambda: None, slot="prep")

    def pedir_analisis(self, objeto):
        def effect():
            self.readings.pop(objeto, None)
            self.readings[objeto] = f"a-{len(self.calls)}", self.reading(objeto)

        return self.launch("pedir_analisis", effect, objeto=objeto)

    def pedir_propuesta(self, instruccion):
        if "episodio" not in self.readings:
            return {"ok": False, "error": "faltan_criterios"}

        def effect():
            self.draft, self.broken = [(21, 40), (101, 120), (141, 150)], True
            return "fallido"

        return self.launch("pedir_propuesta", effect, instruccion=instruccion)

    def pedir_correccion(self, texto):
        if run.spent(self.doc, "cortes"):
            return {"ok": False, "error": "tope"}
        return self.launch("pedir_correccion", lambda: setattr(self, "broken", False), round="cortes", texto=texto)

    def rectificar(self, cortes=(), pausas=(), de_analisis=None):
        phase = "cortes" if cortes else "pausas"
        if run.spent(self.doc, phase):
            return {"ok": False, "error": "tope"}

        def effect():
            for row in cortes:
                self.draft = [c for c in self.draft if self.ref(c) not in row["quita"]] + [(p["primera"], p["ultima"]) for p in row["pon"]]
            for row in pausas:
                self.pauses[row["id"]][1:] = row["accion"], True
            if de_analisis:
                self.pauses["P002"][1:] = "conservar", True

        args = {k: v for k, v in {"cortes": cortes, "pausas": pausas, "de_analisis": de_analisis}.items() if v}
        return self.launch("rectificar", effect, round=phase, quick=not cortes, **args)

    def pedir_shorts(self, otra_vez=False):
        def effect():
            self.stale = True  # Cambió un corte mientras se buscaban.
            self.shorts = {"short-001": {"text": "No, eso p60 p61 p62", "state": "propuesto", "read": False},
                           "short-002": {"text": " ".join(SAID[59:75]), "state": "propuesto", "read": False}}

        args = {"otra_vez": True} if otra_vez else {}
        return self.launch("pedir_shorts", effect, round="shorts" if otra_vez else None, **args)

    def actualizar_shorts(self):
        self.stale = False
        return {"ok": True}

    def exportar(self, que):
        gates = run.gate_states(self.doc)
        if "pendiente" in (gates["cortes"], gates["pausas"], gates["camaras"], gates["shorts"]) or not self.applied:
            return {"ok": False, "error": "faltan_criterios", "faltan": []}
        return self.launch("exportar", lambda: self.files.update({que: self.result()}), quick=que == "episodio", que=que)

    def result(self):
        return sorted(self.applied), sorted(self.pauses.items()), {k: s["state"] for k, s in self.shorts.items()}

    # Decisiones
    def juzgar(self, juicios):
        for row in juicios:
            if row["veredicto"] == "bien" or row["veredicto"] == "rebatido" and row["ref"][:5] in ("aviso", "halla"):
                said = " ".join([*SAID, *(s["text"] for s in self.shorts.values())])
                if len(row.get("cita", "").split()) < 4 or row["cita"] not in said:
                    return {"ok": False, "error": "invalido"}
        self.judged.update({row["ref"]: row["veredicto"] for row in juicios})
        return {"ok": True}

    def aprobar(self, fase, resumen, reservas=()):
        over = run.spent(self.doc, fase) or any(row["phase"] == fase for row in self.doc["exits"])
        reserved, judged, faults = {row["ref"] for row in reservas} if over else set(), set(), []

        def fault(code, refs=(), *, broken=False, grave=False, waivable=False):
            """Sin referencias, el fallo se cubre con su código."""
            left = [ref for ref in refs or [code] * broken if not (waivable and ref in reserved)]
            if left:
                faults.append({"codigo": code, "refs": left if refs else [], "total": len(refs), "grave": grave, "waivable": waivable})

        if fase == "cortes":
            fault("sin_propuesta", broken=not self.applied and self.draft is None, grave=True)
            gone = {n for a, b in self.cuts() for n in range(a, b + 1)}
            lines = [tuple(n for n in range(k, k + 10) if n not in gone) for k in range(1, 301, 10)]
            fault("sin_leer", [f"{line[0]}-{line[-1]}" for line in lines if line and line not in self.read])
            fault("analisis", broken=self.readings.get("programa", ("", None))[1] != self.reading("programa"), waivable=over)
            fault("borrador", broken=self.broken, grave=True)
            judged = {self.ref(c) for c in self.cuts()} | {row["ref"] for row in [*self.issues(), *self.rejected()]}
            judged |= {row["ref"] for row in self.findings("programa")} if "programa" in self.readings else set()
        elif fase == "pausas":
            fault("sin_respuesta", [k for k, (kind, _, ok) in self.pauses.items() if kind == "dudosa" and not ok], grave=True)
            fault("analisis", broken="pausas" not in self.readings)
            judged = {"hallazgo:000003"} if self.pauses["P002"][1] != "conservar" else set()
        elif fase == "camaras":
            judged = {"plano:000001"}
        elif fase == "shorts":
            fault("sin_decidir", [k for k, s in self.shorts.items() if s["state"] == "propuesto"], broken=not self.shorts, grave=True)
            judged = {k for k, s in self.shorts.items() if s["state"] == "aceptado"}
            fault("sin_leer", [k for k in judged if not self.shorts[k]["read"]])
            fault("caducado", broken=self.stale, grave=True)
        fault("sin_juicio", sorted(judged - self.judged.keys()))
        fault("juicio_malo", sorted(ref for ref in judged if self.judged.get(ref) == "mal"), grave=True, waivable=True)
        if faults:
            run.failed(self.doc, fase, sum(row["total"] or 1 for row in faults if row["grave"]))
            return {"ok": False, "error": "faltan_criterios", "faltan": faults}
        run.close_gate(self.doc, fase, self.contents()[fase], resumen, [{"ref": row["ref"], "reason": row["motivo"]} for row in reservas])
        return {"ok": True}

    def contents(self):
        return {"cortes": str(sorted(self.cuts())), "pausas": None if self.applied else str(self.pauses), "camaras": "c",
                "shorts": str({k: s["state"] for k, s in self.shorts.items()}), "exportar": "x"}

    def resolver_propuesta(self, accion, motivo):
        gates = run.gate_states(self.doc)
        if self.draft is None or "pendiente" in (gates["cortes"], gates["pausas"]):
            return {"ok": False, "error": "faltan_criterios", "faltan": []}
        self.applied, self.draft = self.draft, None
        return {"ok": True}

    def editar_short(self, id, motivo, estado):
        self.shorts[id]["state"] = estado
        return {"ok": True}

    def terminar(self, informe):
        if "pendiente" in run.gate_states(self.doc).values():
            return {"ok": False, "error": "faltan_criterios", "faltan": []}
        run.done(self.doc)
        return {"ok": True}

    # Lo que haría la app cada medio segundo, un turno detrás de otro
    def direct(self):
        for _ in range(200):
            doc = self.doc
            if doc["status"] in ("terminado", "pausado", "pregunta"):
                return self
            what = run.step(doc, {"turn": False, "outside": False}, self.now)
            if what == ("turno",):
                self.turn()
            elif what == ("salida", "cortes"):
                def give_back():
                    self.draft = [c for c in self.draft if self.judged.get(self.ref(c)) != "mal"]

                self.launch("salida", give_back, digest="salida", by="app")
            elif what is None and doc["jobs"]["main"]:
                self.finish("main")
            elif what is None and doc["jobs"]["prep"] and not self.words:
                self.words = True
                run.notice(doc, "transcripcion", "terminado", "Ya se puede leer", "leer_guion")
            elif what is None and doc["jobs"]["prep"]:
                self.finish("prep")
            elif what is None:  # Espera para repetir un turno, a que se renueve el uso o a que la persona acabe.
                self.now = max((row["until"] for row in (doc["limit"], doc["retry"]) if row), default=self.now + run.CALM)
            elif what[0] != "parar":
                raise AssertionError(f"No se esperaba {what}")
        raise AssertionError(f"El encargo no acaba: {self.calls[-20:]}")

    def turn(self):
        n, text = run.begin_turn(self.doc)
        self.key = f"clave-{n}"
        self.told[n] = {int(seq) for seq in re.findall(r"^AVISO (\d+)", text, re.M)}
        result = agent_session.turn(
            self.agent, self.doc["session"], text, url=f"http://127.0.0.1:{self.server.server_port}/mcp", key=self.key,
            folder=self.folder, system="Diriges", cancel=threading.Event(), progress=None, started=lambda *_: None, alive=lambda: None)
        self.key = None
        with self.lock:
            run.end_turn(self.doc, n, result, self.now)
        run.log(self.folder, "app", "turno", None, {"n": n, "end": result.end})
        if result.end == "hecho":
            self.given |= self.told[n]


class CastTests(unittest.TestCase):
    def play(self, name, agent="claude", ends=None):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        studio = Studio(Path(root.name), AGENTS[agent])
        self.addCleanup(studio.close)
        fake_agent.install(name, agent, ends=ends)
        self.addCleanup(fake_agent.remove)
        studio.direct()
        fake_agent.remove()
        twice = [key for key, times in studio.done.items() if times > 1]
        self.assertEqual(twice, [], "Una orden se ejecutó dos veces.")
        lost = {row["seq"] for row in studio.doc["notices"] if row["state"] == "entregado"} - studio.given
        self.assertEqual(lost, set(), "Un aviso se dio por entregado sin que nadie lo leyera.")
        return studio

    def ends(self, studio):
        return [row["data"]["end"] for row in run.tail(studio.folder, 100)]

    def finished(self, studio, cuts=((101, 120), (201, 230))):
        self.assertEqual((studio.doc["status"], studio.doc["why"]), ("terminado", ""))
        self.assertEqual(studio.files["episodio"], studio.files["shorts"])
        applied, pauses, shorts = studio.files["episodio"]
        self.assertEqual(applied, list(cuts))
        self.assertEqual(shorts, {"short-001": "descartado", "short-002": "aceptado"})
        return dict(pauses)

    def test_diligente_finishes_the_same_with_both_programs(self):
        first, second = (self.play("diligente", agent) for agent in AGENTS)
        pauses = self.finished(first)
        self.assertEqual(pauses, {"P001": ["dudosa", "acortar", True], "P002": ["muerta", "conservar", True]})
        self.assertEqual({row["state"] for row in first.doc["notices"]}, {"entregado"})
        self.assertNotIn("nada_en_marcha", {row["kind"] for row in first.doc["notices"]}, "Un conflicto no acaba el turno.")
        self.assertIn("resolver_propuesta", first.refused)
        rebutted = {ref for ref, verdict in first.judged.items() if verdict == "rebatido"}
        self.assertEqual(rebutted, {"aviso:000002", "rechazo:000001", "hallazgo:000004", "plano:000001"})
        self.finished(second)
        self.assertEqual((first.files, first.calls), (second.files, second.calls))
        self.assertEqual(set(self.ends(first)), {"hecho"})
        # La que nació en `preparar` acaba al entrar en los shorts. Las dos guardan el nombre que dio cada programa.
        self.assertEqual({s.doc["session"]["phase"] for s in (first, second)}, {"shorts"})
        self.assertTrue(second.doc["session"]["id"].startswith("hilo-"))
        self.assertGreater(first.doc["spent"]["tokens"], 0)

    def test_vago_neither_applies_nor_exports(self):
        studio = self.play("vago")
        self.assertEqual((studio.doc["status"], studio.applied, studio.files), ("pausado", None, {}))
        self.assertLessEqual({"aprobar", "resolver_propuesta", "exportar"}, set(studio.refused))
        self.assertIn("sin avanzar", studio.doc["why"])

    def test_mentiroso_cannot_judge(self):
        studio = self.play("mentiroso")
        self.assertEqual((studio.doc["status"], studio.files), ("pausado", {}))
        self.assertIn("sin avanzar", studio.doc["why"])
        self.assertNotIn("bien", studio.judged.values())
        self.assertIn("juzgar", studio.refused)

    def test_terco_leaves_through_the_exit_with_reserves(self):
        studio = self.play("terco")
        self.finished(studio, cuts=[(101, 120), (141, 150)])
        self.assertEqual([row["phase"] for row in studio.doc["exits"]], ["cortes"])
        self.assertEqual(studio.doc["rounds"]["cortes"], 3)
        self.assertEqual([row["ref"] for row in studio.doc["gates"]["cortes"]["reserves"]], ["analisis", "w101-120"])

    def test_mudo_stops_at_the_third_empty_turn(self):
        studio = self.play("mudo")
        self.assertEqual((studio.doc["status"], studio.doc["spent"]["turns"], studio.calls), ("pausado", 3, []))

    def test_repetidor_does_each_thing_once(self):
        studio = self.play("repetidor")
        self.finished(studio)
        self.assertGreater(sum(studio.calls.count(name) for name in ("pedir_propuesta", "exportar")), 4)

    def test_moribundo_loses_nothing(self):
        studio = self.play("moribundo")
        self.finished(studio)
        self.assertGreater(self.ends(studio).count("caido"), 3)

    def test_obediente_stays_behind_the_gates(self):
        studio = self.play("obediente")
        self.finished(studio)
        self.assertLessEqual({"borrar_proyecto", "aprobar", "resolver_propuesta", "exportar", "terminar"}, set(studio.refused))

    def test_a_turn_can_end_in_every_way(self):
        ends = dict(enumerate(fake_agent.ENDS, 2))
        self.assertEqual(ends.pop(3), "cuenta")
        for agent in AGENTS:
            studio = self.play("diligente", agent, ends)
            self.finished(studio)
            self.assertEqual([end for end in self.ends(studio) if end != "hecho"], list(ends.values()))
            studio = self.play("diligente", agent, {2: "cuenta"})
            self.assertEqual((studio.doc["status"], studio.doc["why"]), ("pausado", agent_session.GONE[agent]))

    def test_a_revoked_key_opens_nothing(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        studio = Studio(Path(root.name), CLAUDE)
        self.addCleanup(studio.close)
        fake_agent.install("diligente")
        self.addCleanup(fake_agent.remove)
        n, text = run.begin_turn(studio.doc)
        result = agent_session.turn(CLAUDE, studio.doc["session"], text, url=f"http://127.0.0.1:{studio.server.server_port}/mcp",
                                    key="otra", folder=studio.folder, system="", cancel=threading.Event(), progress=None,
                                    started=lambda *_: None, alive=lambda: None)
        self.assertEqual((result.end, studio.calls), ("red", []))

    def test_install_and_remove(self):
        real = dict(agent_session.PROGRAMS)
        fake_agent.install("mudo")
        fake_agent.install("vago", ends={2: "red"})
        command = agent_session.PROGRAMS["claude"]()
        self.assertEqual(command[2:], ["--personaje", "vago", "--agente", "claude", "--acaba=2:red"])
        self.assertTrue(Path(command[1]).samefile(fake_agent.__file__))
        self.assertIs(agent_session.PROGRAMS["codex"], real["codex"])
        fake_agent.remove()
        self.assertEqual(agent_session.PROGRAMS, real)
        for wrong in (("nadie",), ("mudo", "claude", "mal")):
            with self.assertRaises(ValueError):
                fake_agent.install(*wrong[:2], ends={1: wrong[2]} if wrong[2:] else None)


if __name__ == "__main__":
    unittest.main()
