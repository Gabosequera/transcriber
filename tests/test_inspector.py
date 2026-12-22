import unittest
from dataclasses import replace

from inspector.state import DEFAULT_WIDTH, MIN_WIDTH, Availability, fitted_width


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.ready = Availability(
            busy=False,
            media=True,
            processed=True,
            child=False,
            plan=True,
            layers=True,
            conversation=True,
            trims_loaded=True,
            active_cuts=True,
            montage=True,
            montage_view=False,
            copy=False,
            synchronized=False,
        )

    def test_fitted_width(self):
        self.assertEqual(fitted_width(None, 1300), DEFAULT_WIDTH)
        self.assertEqual(fitted_width("invalid", 1300), DEFAULT_WIDTH)
        self.assertEqual(fitted_width(10, 1020), MIN_WIDTH)
        self.assertLess(fitted_width(430, 1006), 430)
        self.assertEqual(fitted_width(430, 1440), 430)

    def test_busy(self):
        busy = replace(self.ready, busy=True)
        for feature in (
            "codex",
            "markdown",
            "timeline",
            "blocks",
            "trimmed",
            "render_montage",
        ):
            self.assertTrue(getattr(self.ready, feature))
            self.assertFalse(getattr(busy, feature))

    def test_derivative_and_manual_montage(self):
        child = replace(self.ready, child=True)
        self.assertFalse(child.blocks)
        self.assertTrue(child.trimmed)
        raw = replace(self.ready, processed=False)
        self.assertTrue(raw.render_montage and raw.timeline)
        self.assertFalse(raw.codex or raw.trimmed or raw.blocks)
        self.assertFalse(replace(raw, montage=False, montage_view=True).timeline)

    def test_copy_and_pending_edits(self):
        copy = replace(self.ready, copy=True)
        self.assertTrue(copy.blocks)
        self.assertFalse(copy.trimmed or copy.render_montage)
        self.assertFalse(replace(copy, synchronized=True).blocks)
        self.assertFalse(replace(self.ready, trims_loaded=False).codex)
        self.assertFalse(replace(self.ready, conversation=False).markdown)
