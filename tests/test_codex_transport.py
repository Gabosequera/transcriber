"""Transporte JSONL con un proceso local de prueba, sin sesión ni llamadas a Codex."""

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

import codex_local
from agent_process import LoginRequired

_CLI = """
import json
from pathlib import Path
import sys
import time

marker = Path(sys.argv[1])

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

def answer():
    emit("item.completed", item={"type": "agent_message", "text": '{"title":"RESULTADO"}'})
"""


class TransportTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.marker = self.folder / "signal"
        self.cancel = threading.Event()

    def ask(self, script, *, prompt="Prueba", timeout=5, cancel_silent=False, **kwargs):
        schema = {"type": "object", "properties": {"title": {"type": "string"}}}
        popen = subprocess.Popen

        def launch(args, **options):
            self.assertEqual(args[:2], ["fake-codex", "exec"])
            self.assertIn("--json", args)
            self.assertIn("--ephemeral", args)
            self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
            path = Path(args[args.index("--output-schema") + 1])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), schema)
            self.assertTrue(options["start_new_session"])
            command = [
                sys.executable,
                "-IBu",
                "-c",
                _CLI + dedent(script),
                str(self.marker),
            ]
            process = popen(command, **options)
            if cancel_silent:
                timer = threading.Timer(0.15, self.cancel.set)
                self.addCleanup(timer.join)
                self.addCleanup(timer.cancel)
                timer.start()
            return process

        with (
            patch.object(codex_local, "_check_login", return_value="fake-codex"),
            patch.object(codex_local, "TURN_TIMEOUT", timeout),
            patch.object(subprocess, "Popen", side_effect=launch),
        ):
            return codex_local.ask(
                self.folder,
                prompt,
                schema,
                "test-model",
                "medium",
                self.cancel,
                **kwargs,
            )

    def test_public_summary_arrives_before_result_without_raw_events(self):
        updates = []

        def receive(update):
            updates.append(update)
            if update.kind == "summary":
                self.marker.touch()

        # La CLI retiene el resultado hasta que el consumidor recibe el resumen.
        result = self.ask(
            """
            emit("turn.started")
            emit("item.started", item={"type": "reasoning", "text": "BORRADOR"})
            emit("item.completed", item={"type": "reasoning", "text": "Revisando la apertura",
                                         "encrypted_content": "INTERNO"})
            deadline = time.monotonic() + 3
            while not marker.exists():
                if time.monotonic() > deadline:
                    sys.exit(2)
                time.sleep(0.01)
            answer()
            emit("turn.completed", usage={"metadata": "PRIVADO"})
            """,
            progress=receive,
        )
        self.assertEqual(result, {"title": "RESULTADO"})
        self.assertEqual([u.kind for u in updates], ["started", "summary", "completed"])
        self.assertIn("Revisando la apertura", updates[1].text)
        for update in updates:
            self.assertNotRegex(
                update.text, "RESULTADO|BORRADOR|INTERNO|PRIVADO|item.completed"
            )

    def test_slow_reader_receives_all_450000_bytes(self):
        result = self.ask(
            """
            time.sleep(0.5)
            emit("thread.started", thread_id="x" * 200000)
            assert sys.stdin.buffer.read() == ("voz á" * 75000).encode("utf-8")
            answer()
            emit("turn.completed")
            """,
            prompt="voz á" * 75_000,
        )
        self.assertEqual(result, {"title": "RESULTADO"})

    def test_sign_in_waits_for_the_browser(self):
        popen = subprocess.Popen

        def sign_in(script):
            def launch(args, **options):
                self.assertEqual(args, ["fake-codex", "login"])
                return popen([sys.executable, "-IBc", "import sys, time; " + script], **options)

            with (patch.object(codex_local, "binary", return_value="fake-codex"),
                  patch.object(subprocess, "Popen", side_effect=launch)):
                codex_local.login(self.cancel)

        sign_in("time.sleep(0.3)")
        with self.assertRaisesRegex(LoginRequired, "Terminal"):
            sign_in("sys.exit(1)")
        with patch.object(codex_local, "LOGIN_TIMEOUT", 0.2), self.assertRaisesRegex(LoginRequired, "a tiempo"):
            sign_in("time.sleep(3)")
        self.cancel.set()
        with self.assertRaisesRegex(LoginRequired, "cancelado"):
            sign_in("time.sleep(3)")

    def test_without_a_session_the_app_can_offer_the_sign_in(self):
        for code, text in ((1, "Not logged in"), (0, "Logged in using an API key")):
            status = subprocess.CompletedProcess([], code, stdout=text, stderr="")
            with (patch.object(codex_local, "binary", return_value="fake-codex"),
                  patch.object(subprocess, "run", return_value=status), self.assertRaises(LoginRequired)):
                codex_local.models()

    def test_retry_does_not_expose_network_details_or_imply_failure(self):
        updates = []
        result = self.ask(
            """
            emit("error", message="Reconnecting to PRIVATE_NETWORK")
            answer()
            emit("turn.completed")
            """,
            progress=updates.append,
        )
        self.assertEqual(result, {"title": "RESULTADO"})
        self.assertEqual([u.kind for u in updates], ["retry", "completed"])
        self.assertNotIn("PRIVATE_NETWORK", updates[0].text)

    def test_cancel_while_stdout_is_silent(self):
        with self.assertRaises(InterruptedError):
            self.ask("time.sleep(3)\nmarker.touch()", cancel_silent=True)
        self.assertFalse(
            self.marker.exists(), "La CLI siguió hasta el final tras cancelar."
        )

    def test_nothing_survives_the_app(self):
        """Los hilos mueren con ella sin llegar a parar el programa que siguen."""
        app = dedent("""
            import subprocess, sys, threading, time
            from agent_process import follow
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            threading.Thread(target=follow, args=(p, "", threading.Event(), 60, print), kwargs={"name": "x"}, daemon=True).start()
            time.sleep(0.3)
            print(p.pid)
        """)
        root = Path(codex_local.__file__).parent
        pid = subprocess.run([sys.executable, "-c", app], cwd=root, capture_output=True, text=True, check=True).stdout
        with self.assertRaises(ProcessLookupError):
            for _ in range(40):  # Lo recoge el sistema.
                os.kill(int(pid), 0)
                time.sleep(0.05)

    def test_deadline_while_stdout_is_silent(self):
        with self.assertRaises(TimeoutError):
            self.ask("time.sleep(3)\nmarker.touch()", timeout=0.2)
        self.assertFalse(self.marker.exists(), "La CLI siguió tras superar el límite.")

    def test_rejects_tools_even_with_valid_answer(self):
        for kind in ("command_execution", "file_change", "web_search", "mcp_tool_call"):
            with (
                self.subTest(kind=kind),
                self.assertRaisesRegex(ValueError, "herramientas"),
            ):
                self.ask(f"""
                    emit("item.completed", item={{"type": {kind!r}}})
                    answer()
                    emit("turn.completed")
                """)

    def test_requires_completed_turn_and_successful_exit(self):
        for script in ("answer()", 'answer()\nemit("turn.completed")\nsys.exit(1)'):
            with self.subTest(script=script), self.assertRaises(ValueError):
                self.ask(script)

    def test_classifies_error_and_failed_turn(self):
        with self.assertRaisesRegex(ValueError, "Límite de uso"):
            self.ask('emit("error", message="Rate limit reached")')
        with self.assertRaisesRegex(ValueError, "contexto"):
            self.ask(
                'emit("turn.failed", error={"message": "context length exceeded"})'
            )
