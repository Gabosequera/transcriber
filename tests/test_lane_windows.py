"""«Añadir capa» y «Organizar carriles», con sus ventanas de verdad."""

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import customtkinter as ctk

import editorial_layers as layers
import editorial_trims
from editorial_layers_ui import LayersController
from test_trims import FINGERPRINT, master_fixture


class LaneWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.app = ctk.CTk()
        except tk.TclError as error:
            self.skipTest(f"No hay pantalla: {error}")
        self.addCleanup(self.app.destroy)
        editor = Mock(aqua=False, tl=self.app)
        self.layers = LayersController(SimpleNamespace(f=ctk.CTkFrame(self.app), editor=editor, worker=None))
        self.layers.store = Mock()
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        editorial_trims.add_cut(document, 1, 2, origin="ai", lane="ai")
        self.lanes = layers.adapters(master_fixture(), trims=document, marks=[])
        self.layers.all = lambda: self.lanes
        self.layers.snapshot = Mock()
        self.layers.rename_lane = Mock()

    def window(self):
        """(ventana, sus textos, sus campos)"""
        win = next(w for w in self.layers.w.f.winfo_children() if isinstance(w, tk.Toplevel))
        win.update()
        found, pending = [], [win]
        while pending:
            widget = pending.pop(0)
            found.append(widget)
            pending += widget.winfo_children()
        return (win, [w.cget("text") for w in found if isinstance(w, tk.Label)],
                [w for w in found if isinstance(w, tk.Entry)], found)

    def test_the_fields_say_what_they_are(self):
        for show in (self.layers.new_lane_dialog, self.layers.manage):
            show()
            win, texts, fields, _ = self.window()
            self.assertEqual(len(fields), 2)
            self.assertLessEqual({"Nombre", "Color"}, set(texts))
            win.destroy()

    def test_organizing_starts_from_what_the_lane_has(self):
        self.layers.manage()
        win, _, (name, color), found = self.window()
        listing = next(w for w in found if isinstance(w, tk.Listbox))
        self.assertEqual(listing.get(0, "end"), ("Zonas IA · 0 elementos", "Recortes · 0 elementos", "Cortes de la IA · 1 elemento"))
        listing.selection_set(2)
        listing.event_generate("<<ListboxSelect>>")
        self.assertEqual((name.get(), color.get()), ("Cortes de la IA", self.lanes[2]["color"]))
        name.selection_range(0, "end")
        self.app.update()
        self.assertEqual(listing.curselection(), (2,))
        save = next(w for w in found if getattr(w, "_text", "") == "Cambiar nombre / color")
        save.invoke()
        self.layers.rename_lane.assert_called_with("trims:ai", None, self.lanes[2]["color"])
        name.delete(0, "end")
        name.insert(0, "Pausas")
        listing.selection_set(2)
        save.invoke()
        self.layers.rename_lane.assert_called_with("trims:ai", "Pausas", self.lanes[2]["color"])


if __name__ == "__main__":
    unittest.main()
