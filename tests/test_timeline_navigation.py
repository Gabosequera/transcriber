import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import keymap
from timeline_navigation import TimelineNavigation, scroll_action, unpack_scroll


class ScrollTests(unittest.TestCase):
    def scroll(self, x, y, state=0, *, precise=True, overflow=True, horizontal=False):
        return scroll_action(
            x,
            y,
            state,
            aqua=True,
            precise=precise,
            overflow=overflow,
            horizontal=horizontal,
        )

    def test_signed_trackpad_coordinates(self):
        for x in (-32768, -239, 0, 1, 32767):
            for y in (-32768, -1, 0, 442, 32767):
                packed = (x << 16) | (y & 65535)
                self.assertEqual(unpack_scroll(packed), (x, y))
                self.assertEqual(unpack_scroll(packed & 0xFFFFFFFF), (x, y))

    def test_dominant_axis_and_modifier_priority(self):
        self.assertEqual(self.scroll(0, 0), (None, 0))
        self.assertEqual(self.scroll(-22, 1), ("time", 22))
        self.assertEqual(self.scroll(1, 22), ("tracks", -22))
        self.assertEqual(self.scroll(-1, 22, overflow=False), ("time", -22))
        for state in (1, 8):
            self.assertEqual(self.scroll(0, -29, state), ("time", 29))
        self.assertEqual(
            self.scroll(0, 1, precise=False, horizontal=True), ("time", -72)
        )
        self.assertEqual(self.scroll(0, 1, horizontal=True), ("tracks", -1))

    def test_scrub_and_access_to_tracks_in_horizontal_mode(self):
        self.assertEqual(self.scroll(0, -1, 17, precise=False), ("frames", 1))
        self.assertEqual(self.scroll(24, 1, 17), ("frames", -3))
        self.assertEqual(
            self.scroll(0, -1, 1, precise=False, horizontal=True), ("tracks", 36)
        )

    def test_zoom_is_reversible_and_fine_mode_is_slower(self):
        for state in (4, 16, 24):
            kind, factor = self.scroll(0, 42, state)
            self.assertEqual(kind, "zoom")
            self.assertGreater(factor, 1)
            self.assertAlmostEqual(factor * self.scroll(0, -42, state)[1], 1.0)
        self.assertLess(self.scroll(0, 42, 24)[1], self.scroll(0, 42, 16)[1])


class HelpTests(unittest.TestCase):
    def test_the_help_shows_the_keys_that_review_a_draft(self):
        nav = object.__new__(TimelineNavigation)
        nav.editor, nav.help_window = SimpleNamespace(aqua=True, tl=Mock()), None
        with patch("timeline_navigation.tk") as tk, patch.object(keymap, "_CURRENT", keymap.Keymap({"edit.toggle": ["U"]})), \
                patch.object(keymap.sys, "platform", "darwin"):
            nav.show_help()
        said = [call.kwargs["text"] for call in tk.Label.call_args_list]
        rows = dict(zip(said[::2], said[1::2]))
        for keys, label in (("U", "Conservar"), ("P", "Quitar"), ("E  /  ⇧E", "Visto / Visto y siguiente"),
                            ("Supr", "Volver a la propuesta"), ("Tab  /  ⇧Tab", "Siguiente / anterior"),
                            ("[  /  ]", "Llevar el inicio / el fin al cabezal"), ("⇧⌘M", "Original / Con cortes"),
                            ("Espacio", "Reproducir o pausar")):
            self.assertEqual(rows[keys], label)
        self.assertEqual([title for title, label in zip(said[::2], said[1::2]) if not label], ["REVISAR CORTES", "RATÓN Y TRACKPAD", "TECLADO"])
