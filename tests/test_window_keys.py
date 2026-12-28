"""Teclas de la ventana principal y de las demás, con eventos de verdad y sin abrir la app entera."""

import sys
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import customtkinter as ctk

import automatico_ui
import keymap
import workspace_controls
from editor_medios import EditorMedios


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


class KeysInAField(Windows):
    """Con el cursor en un campo, lo que va con ⌘ sigue valiendo y lo demás se escribe."""

    @unittest.skipUnless(sys.platform == "darwin", "Los menús de la app son los del Mac")
    def test_the_menu_shortcuts_answer_while_typing(self):
        control = MagicMock()
        control.cget.return_value = "normal"
        w = MagicMock(f=self.w.f, direct_buttons=[], **{f"{name}_button": control for name in (
            "import", "prepare", "open_project", "output", "timeline_ai", "agent", "trim_export", "accept", "tracks",
            "montage_export", "sync", "layers", "zone", "ai")})
        w.exchange_buttons.__getitem__.return_value = w.mics.launcher = control
        w.view_button.cget.return_value = "normal"
        w.flow.pace = "balanced"
        w.editor.aqua, w.editor._foco_permite_teclas = True, EditorMedios._foco_permite_teclas
        w.f.pack()
        field = ctk.CTkEntry(w.f)
        field.pack()
        self.app._vista_actual, self.app._abrir_ajustes = "automatico", lambda: None
        self.app.mode_switch, self.app._cambiar_modo = MagicMock(), MagicMock()
        with patch.object(keymap, "_CURRENT", keymap.Keymap({"project.new": ["N"]})):
            workspace_controls.install_menus(self.app, w)
            workspace_controls.install_inspector_shortcut(w)
            for keys in ("<Command-s>", "<Command-o>", "<Command-f>", "<Command-Key-4>", "<Control-f>", "<Key-n>"):
                self.press(field._entry, keys)
            self.assertEqual([m.call_count for m in (w.projects.save, w.projects.open, w.view_button.invoke,
                                                     w.inspector.toggle, w.projects.new)], [1, 1, 1, 0, 0])
            self.press(w.f, "<Key-n>")  # Fuera del campo, el atajo de una sola tecla vale.
            w.projects.new.assert_called_once()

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
