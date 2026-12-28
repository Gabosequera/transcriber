"""La cola de eventos de la app sigue viva aunque falle quien atiende uno, y los diálogos del sistema se notan."""

import json
import queue
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import automatico_ui
import dialogs
import podcast_export


class PumpTests(unittest.TestCase):
    def setUp(self):
        self.seen, self.failed = [], []
        root = Mock(report_callback_exception=lambda *error: self.failed.append(str(error[1])))
        self.w = SimpleNamespace(events=queue.Queue(), listeners={"flow": self.attend}, codex=Mock(), _poll_counter=0,
                                 f=Mock(_root=lambda: root))

    def attend(self, event):
        self.seen.append(event["n"])
        if event.get("bad"):
            raise RuntimeError(event["bad"])

    def drain(self, *events):
        for event in events:
            self.w.events.put(event)
        automatico_ui.AutomaticWorkspace._drain(self.w)

    def test_one_event_that_fails_does_not_stop_the_others(self):
        self.drain({"tipo": "flow:x", "n": 1}, {"tipo": "flow:x", "n": 2, "bad": "roto"}, {"tipo": "flow:x", "n": 3})
        self.assertEqual((self.seen, self.failed), ([1, 2, 3], ["roto"]))
        self.w.codex.tick.assert_called_once()  # Y lo que va después de los eventos también.

    def test_someone_can_see_every_event_before_it_is_handled(self):
        order = []
        self.w.listeners["*"] = lambda event: order.append(("*", event["n"]))
        self.w.listeners["flow"] = lambda event: order.append(("flow", event["n"]))
        self.drain({"tipo": "flow:x", "n": 1}, {"tipo": "flow:x", "n": 2})
        self.assertEqual(order, [("*", 1), ("flow", 1), ("*", 2), ("flow", 2)])

    def test_exporting_the_same_again_is_not_an_error_and_offers_the_file(self):
        workspace = automatico_ui.AutomaticWorkspace
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "001.mp4").touch()
            (folder / "exports.json").write_text(json.dumps({"files": [{"file": "001.mp4"}]}), encoding="utf-8")
            for label in ("export:trims", "export:montage", "export:blocks"):
                w = Mock(events=queue.Queue(), listeners={}, _poll_counter=0, cancel=threading.Event(), worker=None,
                         processing=False)
                w._offer_open_export = lambda path, w=w: workspace._offer_open_export(w, path)
                workspace._background(w, Mock(side_effect=lambda: podcast_export._check_new(folder)), label=label)
                w.worker.join()
                workspace._drain(w)
                w.activity.error.assert_not_called()
                self.assertEqual(w.editor.status.call_args.args, (f"Ya estaba exportado · {folder.name}",))
                self.assertEqual(w._export_child, None if label == "export:blocks" else (folder / "001.mp4", None))


class DialogTests(unittest.TestCase):
    def test_a_system_dialog_counts_while_it_is_open(self):
        from tkinter import commondialog

        inside = []

        def show(_self, **_options):
            inside.append(dialogs.showing())
            if len(inside) == 1:
                commondialog.Dialog.show(_self)  # Un diálogo que abre otro.
                inside.append(dialogs.showing())
            else:
                raise RuntimeError("cerrado")

        with patch.object(commondialog.Dialog, "show", show):
            dialogs.watch()
            dialogs.watch()  # Dos veces no lo cuenta doble.
            self.assertFalse(dialogs.showing())
            with self.assertRaises(RuntimeError):
                commondialog.Dialog.show(object())
            self.assertFalse(dialogs.showing())
        self.assertEqual(inside, [True, True])


if __name__ == "__main__":
    unittest.main()
