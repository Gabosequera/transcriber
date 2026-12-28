"""Teclas de la ventana principal y de las demás, con eventos de verdad y sin abrir la app entera."""

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

import customtkinter as ctk

import automatico_ui
import workspace_controls


class Windows(unittest.TestCase):
    def setUp(self):
        try:
            self.app = ctk.CTk()
        except tk.TclError as error:
            self.skipTest(f"No hay pantalla: {error}")
        self.addCleanup(self.app.destroy)
        self.failures = []
        self.app.report_callback_exception = lambda *args: self.failures.append(args)
        self.addCleanup(lambda: self.assertEqual(self.failures, []))
        self.app.geometry("300x200+40+60")
        self.aqua = self.app.tk.call("tk", "windowingsystem") == "aqua"
        self.w = SimpleNamespace(f=ctk.CTkFrame(self.app), editor=SimpleNamespace(aqua=self.aqua))

    def press(self, widget, keys):
        widget.focus_force()
        self.app.update()
        widget.event_generate(keys)
        self.app.update()


class CloseWithKeys(Windows):
    def setUp(self):
        super().setUp()
        workspace_controls.install_window_keys(self.w)
        self.keys = "<Command-w>" if self.aqua else "<Control-w>"
        self.closed = []

    def window(self, name, close=None):
        win = ctk.CTkToplevel(self.app)
        win.field = tk.Entry(win)
        win.field.pack()
        win.protocol("WM_DELETE_WINDOW", close or (lambda: (self.closed.append(name), win.destroy())))
        self.app.update()
        return win

    def test_any_window_closes_as_its_red_button_does(self):
        win = self.window("una")
        self.press(win.field, self.keys)  # También con el cursor en un campo.
        self.assertEqual((self.closed, win.winfo_exists()), (["una"], 0))

    def test_a_window_that_already_has_the_key_closes_only_once(self):
        win = self.window("suya")
        win.bind(self.keys, lambda _e: (self.closed.append("suya"), win.destroy())[1])
        self.press(win.field, self.keys)
        hidden = self.window("oculta")
        hidden.bind(self.keys, lambda _e: (self.closed.append("oculta"), hidden.withdraw())[1])
        self.press(hidden.field, self.keys)
        self.assertEqual((self.closed, win.winfo_exists(), hidden.winfo_exists()), (["suya", "oculta"], 0, 1))

    def test_the_main_window_and_what_waits_behind_a_question_stay(self):
        self.press(self.app, self.keys)
        behind, question = self.window("detrás"), self.window("pregunta")
        question.grab_set()
        self.press(behind.field, self.keys)
        self.assertEqual((self.closed, self.app.winfo_exists(), behind.winfo_exists()), ([], 1, 1))
        self.press(question.field, self.keys)
        self.assertEqual(self.closed, ["pregunta"])


class NameOfATrack(Windows):
    def test_enter_and_escape_leave_the_name_of_a_track_and_keep_it(self):
        timeline = MagicMock()
        self.w.f.pack()
        w = SimpleNamespace(mics=MagicMock(), info=None, track_widgets=[],
                            editor=SimpleNamespace(tl=timeline, lane_height=46))
        automatico_ui.AutomaticWorkspace._build_track_controls(w, self.w.f, {"titulo": "Micro A", "idx": 0}, 0)
        name = w.track_widgets[0]["label"]
        for keys in ("<Return>", "<Escape>"):
            timeline.focus_set.reset_mock()
            name.insert("end", "b")
            self.press(name._entry, keys)
            timeline.focus_set.assert_called_once()
        self.assertEqual(name.get(), "Micro Abb")


if __name__ == "__main__":
    unittest.main()
