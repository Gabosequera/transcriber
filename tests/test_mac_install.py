"""Abrir Transcriptor.command en un Mac: instala lo que falte antes de abrir la app."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INSTALLER = unittest.skipUnless(
    shutil.which("ffplay", path=f"/opt/homebrew/bin:/usr/local/bin:{os.environ['PATH']}")
    and sys.platform == "darwin" and os.uname().machine == "arm64", "requiere FFmpeg y Apple Silicon")


@unittest.skipUnless(sys.platform == "darwin", "solo macOS")
class MacInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "carpeta ñ"
        shutil.copytree(ROOT / "tools", self.root / "tools")
        for name in ("Transcriptor.command", "setup-macos.command"):
            shutil.copy2(ROOT / name, self.root)
        self.script("run.sh", "echo abre")

    def script(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\n{text}\n", encoding="utf-8")
        path.chmod(0o755)

    def open(self):
        return subprocess.run([self.root / "Transcriptor.command"], capture_output=True, text=True, timeout=60)

    def installed(self):
        self.script(".venv/bin/python", "exit 0")
        self.script("Respiro-en/modules.py", "")

    def test_an_installed_app_just_opens(self):
        self.installed()
        self.script("setup-macos.command", "echo instala")
        self.assertEqual(self.open().stdout, "abre\n")

    def test_an_installation_cut_short_is_resumed(self):
        self.script("setup-macos.command", "echo instala")
        for case, prepare in (("sin nada", lambda: None),
                              ("con el entorno a medias", lambda: self.script(".venv/bin/python", "exit 0")),
                              ("al repetirla", lambda: (self.installed(), self.script(".bootstrap/a-medias", "")))):
            with self.subTest(case):
                prepare()
                self.assertEqual(self.open().stdout, "instala\nabre\n")

    def test_a_folder_that_cannot_be_written_is_explained(self):
        self.installed()
        self.addCleanup(self.root.chmod, 0o755)
        self.root.chmod(0o555)
        said = self.open()
        self.assertEqual((said.returncode, said.stderr), (1, ""))
        self.assertRegex(said.stdout, "^Transcriptor no puede escribir en su carpeta.*\n$")

    @INSTALLER
    def test_an_environment_whose_python_is_gone_is_made_again(self):
        """La carpeta traída de otro Mac: el enlace a su Python no lleva a ninguna parte."""
        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to("/Users/otra/python3.12")
        self.script(".bootstrap/bin/uv", """[[ $1 == venv ]] || { echo sigue; exit 2; }
if [[ -e .venv ]]; then echo 'A virtual environment already exists'; exit 2; fi
mkdir -p .venv/bin; cp /usr/bin/true .venv/bin/python""")
        self.assertIn("sigue", self.open().stdout.splitlines())

    @INSTALLER
    def test_the_installer_says_it_has_not_finished_until_it_has(self):
        self.script(".venv/bin/python", "exit 0")
        self.script(".bootstrap/bin/uv", "echo 'sin red'; exit 2")
        for _ in range(2):
            said = self.open()
            self.installed()  # A la segunda están todos los archivos, pero sigue sin terminar.
            self.assertNotEqual(said.returncode, 0)
            self.assertIn("La instalación no ha terminado", said.stdout)
            self.assertNotIn("abre", said.stdout.splitlines())
        self.script(".bootstrap/bin/uv", "exit 0")
        self.script("LaughterSegmentation/train/model.py", "")
        self.script("shasum", "exit 0")  # Los modelos ya están descargados.
        self.script("tar", "echo modelo")
        for name in (".bootstrap/seg.tar.bz2", "models/sherpa/embedding.onnx"):
            self.script(name, "")
        source = (self.root / "setup-macos.command").read_text(encoding="utf-8")
        self.script("setup-macos.command", source.replace('export PATH="', 'export PATH="$PWD:', 1))
        self.assertEqual(self.open().stdout.splitlines()[-2:], ["Listo. Abre Transcriptor.command.", "abre"])
        self.assertFalse((self.root / ".bootstrap/a-medias").exists())


if __name__ == "__main__":
    unittest.main()
