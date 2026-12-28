"""El modo Manual: transcribir, limpiar, extraer y marcar, con los campos de la ventana simulados."""

import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

UI = unittest.skipUnless(find_spec("customtkinter"), "Requiere la interfaz")


class Field:
    """Lo que la app usa de un campo de texto."""

    def __init__(self, text=""):
        self.text = text

    def get(self):
        return self.text

    def delete(self, _start, _end):
        self.text = ""

    def insert(self, _at, text):
        self.text = str(text) + self.text


class Label:
    def __init__(self):
        self.values = {}

    def configure(self, **values):
        self.values.update(values)

    def cget(self, key):
        return self.values.get(key, "")


@UI
class TranscribeTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.w = SimpleNamespace(audio_entry=Field(), out_entry=Field(), _out_auto="")
        self.w._propose_out = lambda audio: app.App._propose_out(self.w, audio)

    def pick(self, path):
        with patch.object(self.app.dialogs, "open_file", return_value=str(path)):
            self.app.App._pick_audio(self.w)

    def test_the_folder_follows_the_audio_until_another_is_chosen(self):
        one, two = Path("uno/voz.wav"), Path("dos/voz.wav")
        self.pick(one)
        self.pick(two)
        self.assertEqual(self.w.out_entry.get(), str(two.parent))
        with patch.object(self.app.dialogs, "open_dir", return_value=str(two.parent)):
            self.app.App._pick_out(self.w)
        self.pick(one)
        self.assertEqual(self.w.out_entry.get(), str(two.parent))  # La eligió la persona, aunque sea la misma.


@UI
class CleanTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.w = SimpleNamespace(g_audio=Field(), g_words=Field(), g_out=Field(), g_words_status=Label())

    def pick(self, name):
        with patch.object(self.app.dialogs, "open_file", return_value=str(self.root / name)):
            self.app.App._g_pick_audio(self.w)

    def test_the_words_of_the_previous_audio_are_not_used_with_the_next(self):
        (self.root / "uno.words.json").write_text("[]", encoding="utf-8")
        self.pick("uno.wav")
        self.assertEqual(self.w.g_words.get(), str(self.root / "uno.words.json"))
        self.pick("dos.wav")
        self.assertEqual(self.w.g_words.get(), "")
        self.assertIn("no encontré", self.w.g_words_status.cget("text"))

    def test_words_chosen_by_hand_before_the_audio_stay(self):
        self.w.g_words.insert(0, "a mano.json")
        self.pick("dos.wav")
        self.pick("dos.wav")
        self.assertEqual(self.w.g_words.get(), "a mano.json")


if __name__ == "__main__":
    unittest.main()
