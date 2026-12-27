"""Lanzar programas sin quedarse parado. En macOS ninguno usa fork: con Tcl cargado, el hijo puede no arrancar nunca."""

import os
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import agent_process
import medios


@unittest.skipUnless(sys.platform == "darwin", "solo macOS")
class LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve() / "carpeta ñ"
        self.folder.mkdir()
        self.fork = Mock(side_effect=AssertionError("fork"))
        self.enterContext(patch.object(subprocess, "_fork_exec", medios._sin_fork(self.fork)))

    def test_the_app_and_its_libraries_use_it(self):
        import _posixsubprocess

        self.assertEqual(_posixsubprocess.fork_exec.__module__, "medios")

    def test_an_agent_gets_its_folder_its_session_and_its_input(self):
        with subprocess.Popen(["/bin/sh", "-c", "pwd; echo $A; cat; ps -o pgid= -p $$"], cwd=self.folder,
                              env={"A": "ñ", "PATH": "/bin:/usr/bin"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True) as p:
            said = p.communicate("más\n".encode())[0].decode().split("\n")
        self.assertEqual([*said[:3], int(said[3])], [str(self.folder), "ñ", "más", p.pid])
        # Python ignora SIGPIPE, pero un programa tiene que poder acabar por ella.
        self.assertEqual(subprocess.run(["/bin/sh", "-c", "kill -PIPE $$"]).returncode, -signal.SIGPIPE)

    def test_no_program_keeps_the_pipe_of_another(self):
        read, write = os.pipe()
        os.set_inheritable(write, True)  # Como queda un instante la de otro hilo.
        with subprocess.Popen(["/bin/sleep", "20"]) as p:
            os.close(write)
            ended = select.select([read], [], [], 5)[0]
            p.kill()
        os.close(read)
        self.assertTrue(ended)

    def test_errors_name_what_is_missing(self):
        plain = self.folder / "nota.txt"
        plain.touch()
        for error, name, command, cwd in (
                (FileNotFoundError, "no-existe", ["no-existe"], None),
                (FileNotFoundError, str(self.folder / "nada"), ["echo"], self.folder / "nada"),
                (PermissionError, str(plain), [plain], self.folder)):
            with self.subTest(name), self.assertRaises(error) as raised:
                subprocess.run(command, cwd=cwd)
            self.assertEqual(os.fspath(raised.exception.filename), name)

    def test_a_program_keeps_what_it_is_given(self):
        read, write = os.pipe()
        with subprocess.Popen(["/bin/sh", "-c", f"echo dentro >&{write}"], pass_fds=[write]) as p:
            os.close(write)
            self.assertEqual(p.wait(5), 0)
        with open(read, "rb") as given:
            self.assertEqual(given.read(), b"dentro\n")
        # Sin redirigir, habla por donde habla la app.
        code = ("import subprocess, medios; subprocess._fork_exec = medios._sin_fork(None); "
                "subprocess.run(['/bin/sh', '-c', 'cat; echo error >&2'])")
        said = subprocess.run([sys.executable, "-c", code], input=b"entrada", capture_output=True,
                              cwd=Path(medios.__file__).parent, timeout=60)
        self.assertEqual((said.stdout, said.stderr), (b"entrada", b"error\n"))

    def test_what_it_does_not_know_goes_to_python(self):
        with self.assertRaisesRegex(AssertionError, "fork"):
            subprocess.run(["/bin/echo"], umask=0o77)
        with self.assertRaisesRegex(AssertionError, "fork"):  # La salida es la entrada, que ya se habría cambiado.
            subprocess.run(["/bin/echo"], stdin=subprocess.DEVNULL, stdout=0)
        self.fork.side_effect = None
        for n in (22, 24):  # Otra versión de Python que pase otros argumentos.
            self.assertIs(subprocess._fork_exec(*range(n)), self.fork.return_value)
            self.fork.assert_called_with(*range(n))

    def test_opening_the_app_never_forks(self):
        code = """
import ctypes, os, sys
forks, seen = [], []
note = ctypes.CFUNCTYPE(None)(lambda: forks.append(1))
ctypes.CDLL(None).pthread_atfork(note, None, None)
def audit(event, args):
    if event == "subprocess.Popen":
        seen.append(str(args[1][0]).rsplit("/")[-1])
        if seen[-1] in ("claude", "codex"):
            raise PermissionError(seen[-1])
sys.addaudithook(audit)
from app import App
App()
print("lanza", *seen, "· forks", len(forks), flush=True)
os._exit(0)
"""
        # Con otra raíz y otra carpeta personal, nada de lo que se crea al abrirla cae entre lo de verdad.
        env = {**os.environ, "HOME": str(self.folder), "TRANSCRIPTOR_ROOT": str(self.folder), "PYTHONDONTWRITEBYTECODE": "1"}
        run = subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(medios.__file__).parent,
                             capture_output=True, text=True, timeout=120)
        self.assertRegex(run.stdout, r"lanza \w.* · forks 0\n$", run.stderr[-2000:])
        self.assertTrue((self.folder / "state").is_dir())


@unittest.skipUnless(os.name == "posix", "solo macOS y Linux")
class AgentTests(unittest.TestCase):
    def follow(self, script, cancel, prompt="hola"):
        said = []
        with subprocess.Popen(["/bin/sh", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              start_new_session=True) as p:
            start = time.monotonic()
            try:
                agent_process.follow(p, prompt, cancel, 60, said.append, name="Agente")
            finally:
                self.assertLess(time.monotonic() - start, 10)
        self.group = p.pid
        return said

    def test_what_an_agent_leaves_behind_does_not_hold_the_turn(self):
        script = """echo '{"a": 1}'; sleep 30 & exit 0"""
        with patch.object(agent_process, "LEFTOVER", 0.5):
            self.assertEqual(self.follow(script, threading.Event()), [{"a": 1}])
        time.sleep(0.3)
        with self.assertRaises(ProcessLookupError):  # Tampoco sigue en marcha.
            os.killpg(self.group, 0)
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        with patch.object(agent_process, "LEFTOVER", 30), self.assertRaises(InterruptedError):
            self.follow(script, cancel)

    def test_neither_does_a_process_that_left_for_its_own_session(self):
        # No la alcanza la señal al grupo, y se queda también con la entrada a medio leer.
        code = ("import subprocess, sys; [print('{\"a\": %d}' % i) for i in range(3000)]; sys.stdout.flush(); "
                "subprocess.Popen(['/bin/sleep', '15'], start_new_session=True)")
        script = f"exec {shlex.quote(sys.executable)} -c {shlex.quote(code)}"
        with patch.object(agent_process, "LEFTOVER", 0.5):
            self.assertEqual(self.follow(script, threading.Event(), "hola" * 50_000), [{"a": i} for i in range(3000)])
        cancel = threading.Event()
        threading.Timer(1, cancel.set).start()
        with self.assertRaises(InterruptedError):
            self.follow(script, cancel)

    def test_stopping_an_agent_that_has_just_ended_is_not_an_error(self):
        with subprocess.Popen(["/usr/bin/true"], start_new_session=True) as p:
            time.sleep(0.3)
            with patch.object(p, "poll", return_value=None):  # Acaba entre la pregunta y la señal.
                agent_process.stop(p)


if __name__ == "__main__":
    unittest.main()
