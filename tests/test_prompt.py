"""El cuadro que pide un dato, con sus botones y sus teclas de verdad."""

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import customtkinter as ctk

from editor_medios import EditorMedios
from project_ui import Prompt
from timeline_sync import seconds


class PromptTests(unittest.TestCase):
    def setUp(self):
        try:
            self.app = ctk.CTk()
        except tk.TclError as error:
            self.skipTest(f"No hay pantalla: {error}")
        self.app.withdraw()
        self.addCleanup(self.app.destroy)

    def prompt(self, initial="-3.37"):
        return Prompt(self.app, "Posición de la pista", "Cámara 2", "Inicio en segundos.", initial, read=seconds)

    def write(self, prompt, text):
        prompt.entry.delete(0, "end")
        prompt.entry.insert(0, text)

    def test_it_speaks_spanish_and_accepts_the_decimal_comma(self):
        prompt = self.prompt()
        self.assertEqual([b.cget("text") for b in prompt.buttons.winfo_children()], ["Aceptar", "Cancelar"])
        self.assertEqual(prompt.entry.get(), "-3.37")
        self.write(prompt, "-3,0")
        prompt.buttons.winfo_children()[0].invoke()
        self.assertEqual((prompt.choice, prompt.winfo_exists()), (-3.0, 0))

    def test_what_is_not_valid_is_explained_without_closing_or_losing_it(self):
        prompt = self.prompt()
        self.write(prompt, "tres")
        prompt.pick(True)
        self.assertTrue(prompt.winfo_exists())
        self.assertIn("Escribe los segundos", prompt.error.cget("text"))
        self.assertEqual((prompt.entry.get(), prompt.choice), ("tres", None))
        self.write(prompt, "2,5")
        prompt.pick(True)
        self.assertEqual(prompt.choice, 2.5)

    def test_every_way_out_cancels(self):
        for name in ("button", "red", "Escape"):
            prompt = self.prompt()
            if name == "button":
                prompt.buttons.winfo_children()[1].invoke()
            elif name == "red":
                prompt.tk.call(prompt.protocol("WM_DELETE_WINDOW"))
            else:
                self.assertTrue(prompt.bind("<Escape>") and prompt.bind("<Return>"))
                prompt.pick(None)
            self.assertEqual((prompt.choice, prompt.winfo_exists()), (None, 0), name)

    def test_go_to_a_time_uses_it_and_moves_the_playhead(self):
        editor, asked = SimpleNamespace(f=Mock(), tl=Mock(), t_play=100.0, _dur=lambda: 5000.0, _mover_playhead=Mock(),
                                        status=Mock()), []
        for text, expected in (("+30", 130.0), ("1:02,5", 62.5), (None, None)):
            editor._mover_playhead.reset_mock()

            def prompt(parent, title, *_, read, text=text):
                asked.append(title)
                return Mock(ask=lambda: text and read(text))

            with patch("project_ui.Prompt", prompt), patch("customtkinter.CTkInputDialog", side_effect=AssertionError):
                EditorMedios._ir_a_tiempo(editor)
            self.assertEqual([call.args[0] for call in editor._mover_playhead.call_args_list], [expected] if text else [])
        self.assertEqual(asked, ["Ir a tiempo"] * 3)


if __name__ == "__main__":
    unittest.main()
