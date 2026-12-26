"""Transporte de Claude con un proceso local de prueba, sin sesión ni consumo de la cuenta.

Los eventos reproducen los que emite Claude Code 2.1.355 contra una API simulada.
"""

import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

import ai_agents
import claude_local
from agent_process import LoginRequired

_CLI = """
import json
from pathlib import Path
import sys
import time

marker, argv = Path(sys.argv[1]), sys.argv[2:]
if argv == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
    sys.exit()

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

def say(*blocks, **fields):
    emit("assistant", message={"role": "assistant", "content": list(blocks)}, **fields)

def finish(code=0, **fields):
    emit("result", **{"subtype": "success", "is_error": False, "terminal_reason": "completed", **fields})
    sys.exit(code)

def fail(text, error=None, **fields):
    say({"type": "text", "text": text}, error=error)
    finish(1, is_error=True, result=text, **{"terminal_reason": "api_error", **fields})
"""

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}}
MODELS = [
    {"value": "default", "resolvedModel": "claude-opus-5-6", "supportedEffortLevels": ["low", "medium", "high"]},
    {"value": "opus", "resolvedModel": "claude-opus-5-6", "supportedEffortLevels": ["low", "medium", "high"]},
    {"value": "haiku", "resolvedModel": "claude-haiku-5-5"},
]


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.marker = self.folder / "signal"
        self.cancel = threading.Event()
        self.launched = []

    def run_cli(self, script, call):
        popen = subprocess.Popen

        def launch(args, **options):
            self.assertEqual(args[0], "fake-claude")
            self.launched.append((args[1:], options))
            return popen([sys.executable, "-IBu", "-c", _CLI + dedent(script), str(self.marker), *args[1:]], **options)

        with (
            patch.object(claude_local, "binary", return_value="fake-claude"),
            patch.object(subprocess, "Popen", side_effect=launch),
        ):
            return call()

    def ask(self, script, *, prompt="Prueba", model="claude-opus-5-6", effort="high", timeout=5, **kwargs):
        with patch.object(claude_local, "TURN_TIMEOUT", timeout):
            return self.run_cli(script, lambda: claude_local.ask(
                self.folder, prompt, SCHEMA, model, effort, self.cancel, **kwargs))

    def test_public_summary_without_raw_content(self):
        updates = []
        result = self.ask(
            """
            emit("system", subtype="init", cwd="PRIVADO")
            emit("system", subtype="thinking_tokens", estimated_tokens=40)
            emit("stream_event", event={"delta": {"thinking": "BORRADOR"}})
            say({"type": "thinking", "thinking": "Comparo los\\ndos cierres", "signature": "INTERNO"})
            say({"type": "thinking", "thinking": ""})
            say({"type": "tool_use", "id": "1", "name": "StructuredOutput", "input": {"title": "RESULTADO"}})
            finish(structured_output={"title": "RESULTADO"}, result="RESULTADO")
            """,
            progress=updates.append,
        )
        self.assertEqual(result, {"title": "RESULTADO"})
        # Las señales de vida se agrupan para no llenar la cola de eventos.
        self.assertEqual([u.kind for u in updates], ["started", "pulse", "summary", "completed"])
        self.assertEqual(updates[2].text, "Comparo los dos cierres")
        for update in updates:
            self.assertNotRegex(update.text, "RESULTADO|BORRADOR|INTERNO|PRIVADO")

    def test_isolated_turn_without_project_paths_or_foreign_keys(self):
        foreign = {"ANTHROPIC_API_KEY": "ajena", "CLAUDE_CODE_EFFORT_LEVEL": "low", "ANTHROPIC_BASE_URL": "http://x"}
        with patch.dict(os.environ, foreign):
            self.ask('finish(structured_output={"title": "Listo"})', prompt="Texto privado")
        args, options = self.launched[-1]
        for flag, value in (("--tools", ""), ("--setting-sources", ""), ("--effort", "high"),
                            ("--model", "claude-opus-5-6"), ("--json-schema", json.dumps(SCHEMA))):
            self.assertEqual(args[args.index(flag) + 1], value)
        for flag in ("--strict-mcp-config", "--safe-mode", "--no-session-persistence", "--disable-slash-commands"):
            self.assertIn(flag, args)
        self.assertNotIn("Texto privado", " ".join(args))
        self.assertFalse(foreign.keys() & options["env"].keys())
        self.assertNotIn(str(self.folder), options["cwd"])
        self.assertFalse(Path(options["cwd"]).exists(), "La carpeta temporal quedó en el disco.")

    def test_slow_reader_receives_a_long_prompt(self):
        result = self.ask(
            """
            time.sleep(0.4)
            emit("system", subtype="hook", text="x" * 200000)
            assert sys.stdin.buffer.read() == ("voz á" * 200000).encode("utf-8")
            finish(structured_output={"title": "Completo"})
            """,
            prompt="voz á" * 200_000,
        )
        self.assertEqual(result, {"title": "Completo"})

    def test_explains_each_failure(self):
        cases = {
            "sesión de Claude ya no es válida": 'fail("Not logged in", "authentication_failed")',
            "Límite de uso de Claude.*24/12 a las 18:00": """
                emit("rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": RESET})
                fail("You've hit your limit", "rate_limit", api_error_status=429)""",
            "Límite de uso de Claude.*más tarde": 'fail("Usage exhausted", "billing_error")',
            "contexto del modelo": 'fail("Prompt is too long", "invalid_request", terminal_reason="prompt_too_long")',
            "no puede usar este modelo": 'fail("There is an issue with the model", "model_not_found", api_error_status=404)',
            "saturado": 'fail("API Error: 529", "server_error", api_error_status=529)',
            "formato que necesita Transcriptor. Vuelve": """
                finish(1, subtype="error_max_structured_output_retries", is_error=True,
                       errors=["Output does not match"], terminal_reason="structured_output_retry_exhausted")""",
            "rechazó esta petición": 'finish(stop_reason="refusal", result="")',
            "sin el formato .*«No puedo hacerlo»": 'finish(result="No puedo\\nhacerlo", stop_reason="end_turn")',
            "no completó el turno.*Algo nuevo": 'fail("Algo nuevo")',
            "no completó el turno": "sys.exit(1)",
        }
        reset = str(__import__("datetime").datetime(2026, 12, 24, 18, 0).timestamp())
        for expected, script in cases.items():
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                self.ask(dedent(script).replace("RESET", reset))

    def test_discards_a_result_reported_as_an_error(self):
        with self.assertRaises(ValueError):
            self.ask('finish(1, is_error=True, structured_output={"title": "Parcial"})')

    def test_retry_and_model_change_are_visible(self):
        updates = []
        self.ask(
            """
            emit("system", subtype="api_retry", attempt=2, max_retries=10, error="overloaded")
            emit("system", subtype="model_refusal_fallback", fallback_model="claude-opus-4-8")
            finish(structured_output={"title": "Listo"})
            """,
            progress=updates.append,
        )
        self.assertEqual([u.kind for u in updates], ["retry", "retry", "completed"])
        self.assertIn("2 de 10", updates[0].text)
        self.assertIn("claude-opus-4-8", updates[1].text)

    def test_rejects_unexpected_tools(self):
        with self.assertRaisesRegex(ValueError, "herramientas"):
            self.ask("""
                say({"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "ls"}})
                finish(structured_output={"title": "Listo"})
            """)

    def test_cancel_and_deadline_while_stdout_is_silent(self):
        with self.assertRaisesRegex(TimeoutError, "Claude"):
            self.ask("time.sleep(3)\nmarker.touch()", timeout=0.2)
        timer = threading.Timer(0.4, self.cancel.set)
        timer.start()
        self.addCleanup(timer.join)
        with self.assertRaises(InterruptedError):
            self.ask("time.sleep(3)\nmarker.touch()")
        self.assertFalse(self.marker.exists(), "El CLI siguió hasta el final.")
        self.launched.clear()
        with self.assertRaises(InterruptedError):
            self.ask("")
        self.assertFalse(self.launched, "Una petición cancelada no debe arrancar Claude.")

    def test_limits_before_launching(self):
        for kwargs in ({"model": "--help"}, {"effort": "alto;"}, {"prompt": "á" * 1_000_001}):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(ValueError):
                self.ask("", **kwargs)
        self.assertFalse(self.launched)

    def test_catalog_lists_each_model_once_with_its_default_effort_first(self):
        catalog = self.run_cli(
            f"""
            hello = json.loads(sys.stdin.readline())
            assert hello["request"]["subtype"] == "initialize"
            emit("system", subtype="ui_invalidate")
            emit("control_response", response={{"response": {{"models": {MODELS!r}}}}})
            sys.stdin.read()
            """,
            claude_local.models,
        )
        self.assertEqual(catalog, {"claude-opus-5-6": ["medium", "low", "high"], "claude-haiku-5-5": ["auto"]})
        self.ask('finish(structured_output={"title": "Listo"})', model="claude-haiku-5-5", effort="auto")
        self.assertNotIn("--effort", self.launched[-1][0])

    def test_catalog_joins_the_levels_of_the_same_model_and_finds_its_variants(self):
        catalog = claude_local._catalog([
            {"value": "default", "resolvedModel": "claude-opus-5-6[1m]"},
            {"value": "opus[1m]", "resolvedModel": "claude-opus-5-6[1m]", "supportedEffortLevels": ["low", "medium", "high"]},
            {"value": "haiku", "resolvedModel": "claude-haiku-5-5-20260301"},
        ])
        self.assertEqual(catalog, {"claude-opus-5-6[1m]": ["medium", "low", "high"], "claude-haiku-5-5-20260301": ["auto"]})
        self.assertEqual(claude_local.variant(catalog, "claude-opus-5-6"), "claude-opus-5-6[1m]")
        self.assertEqual(claude_local.variant(catalog, "claude-haiku-5-5"), "claude-haiku-5-5-20260301")
        self.assertIsNone(claude_local.variant(catalog, "claude-opus-5"))
        self.ask('finish(structured_output={"title": "Listo"})', model="claude-opus-5-6[1m]")
        args = self.launched[-1][0]
        self.assertEqual((args[args.index("--model") + 1], args[args.index("--effort") + 1]), ("claude-opus-5-6[1m]", "high"))

    def test_outdated_cli_asks_for_an_update(self):
        for script in ("sys.exit(1)", 'emit("control_response", response={"subtype": "error"})', "print('hola')"):
            with self.subTest(script=script), self.assertRaisesRegex(ValueError, "Actualiza"):
                self.run_cli(script, claude_local.models)

    def test_missing_session_offers_to_sign_in(self):
        signed_out = 'print(json.dumps({"loggedIn": False}))'
        with patch(f"{__name__}._CLI", _CLI.replace('"loggedIn": True', '"loggedIn": False')):
            for call in (claude_local.models, lambda: claude_local.ask(
                    self.folder, "x", SCHEMA, "claude-opus-5-6", "low", self.cancel)):
                with self.assertRaises(LoginRequired):
                    self.run_cli(signed_out, call)

    def test_sign_in_waits_for_the_browser(self):
        self.run_cli("assert argv == ['auth', 'login', '--claudeai']; time.sleep(0.3)",
                     lambda: claude_local.login(self.cancel))
        with self.assertRaisesRegex(LoginRequired, "Terminal"):
            self.run_cli("sys.exit(1)", lambda: claude_local.login(self.cancel))
        with patch.object(claude_local, "LOGIN_TIMEOUT", 0.2), self.assertRaisesRegex(LoginRequired, "a tiempo"):
            self.run_cli("time.sleep(3)", lambda: claude_local.login(self.cancel))
        self.cancel.set()
        with self.assertRaisesRegex(LoginRequired, "cancelado"):
            self.run_cli("time.sleep(3)", lambda: claude_local.login(self.cancel))


class LocationTests(unittest.TestCase):
    def test_prefers_an_installed_cli_and_then_the_newest_inside_the_app(self):
        with TemporaryDirectory() as root:
            home = Path(root)
            bundled = home / "Library/Application Support/Claude/claude-code"
            inside = "claude.app/Contents/MacOS/claude"
            files = [bundled / "2.1.99/aa" / inside, bundled / "2.1.355/bb" / inside, home / ".local/bin/claude"]
            for path in files:
                path.parent.mkdir(parents=True)
                path.write_text("")
                path.chmod(0o755)
            real = Path.is_file
            with (
                patch.object(Path, "home", return_value=home),
                patch.object(claude_local.shutil, "which", return_value=None),
                patch.object(claude_local.sys, "platform", "darwin"),
                patch.object(Path, "is_file", lambda p: p.is_relative_to(home) and real(p)),
            ):
                self.assertEqual(claude_local.binary(), str(files[2]))
                files[2].unlink()
                self.assertEqual(claude_local.binary(), str(files[1]))
                files[1].unlink()
                self.assertEqual(claude_local.binary(), str(files[0]))
                files[0].unlink()
                with self.assertRaisesRegex(ValueError, "Instala"):
                    claude_local.binary()


class AgentTests(unittest.TestCase):
    def test_old_turns_belong_to_codex(self):
        self.assertEqual(ai_agents.name({"model": "gpt"}), "Codex")
        self.assertEqual(ai_agents.name({"agent": "claude"}), "Claude")
        self.assertEqual(ai_agents.name({"agent": "desconocido"}), "Codex")

    def test_each_agent_uses_its_own_transport(self):
        with patch("codex_local.ask", return_value="C") as codex, patch("claude_local.ask", return_value="A") as claude:
            self.assertEqual(ai_agents.ask(None, "x"), "C")
            self.assertEqual(ai_agents.ask("claude", "x", progress=print), "A")
        codex.assert_called_once_with("x")
        claude.assert_called_once_with("x", progress=print)


if __name__ == "__main__":
    unittest.main()
