"""Vista previa de Codex con coordenadas sintéticas y sin iniciar Tk."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from codex_lane import DraftLane


class DraftLaneTests(unittest.TestCase):
    def setUp(self):
        self.editor = SimpleNamespace(view=[10, 20])
        self.editor._t2x = lambda t, g: g[0] + (t - self.editor.view[0]) * g[1] / self.editor.view[1]
        self.open = Mock()
        self.draft = DraftLane(SimpleNamespace(w=SimpleNamespace(editor=self.editor), review_issue=self.open))
        self.g = (4, 400)
        self.y = 20

    def draw(self):
        self.lane, = self.draft.lanes()
        self.canvas = Mock()
        self.lane["dibujar"](self.canvas, self.g, self.y)

    def boxes(self, tag):
        return [call.args for call in self.canvas.create_rectangle.call_args_list if call.kwargs.get("tags") == tag]

    def click(self, x, y):
        self.open.reset_mock()
        event = SimpleNamespace(x=x, y=y)
        for phase in ("press", "motion", "release", "doble"):
            self.assertTrue(self.lane["gesto"](phase, event, self.g, self.y))
        self.open.assert_called_once()
        return self.open.call_args.args[0]

    def test_preview_clips_to_visible_source_and_does_not_modify_cuts(self):
        self.assertEqual(self.draft.lanes(), [])
        cuts = [(28, 34), (2, 11), (0, 3), (32, 35), (12, 13)]
        self.draft.set_preview(cuts, [])
        self.draw()
        spans = [(a, b) for a, _, b, _ in self.boxes("codex-draft-cut")]
        self.assertEqual(spans, [(4, 24), (44, 64), (364, 404)])
        self.assertEqual(cuts[0], (28, 34))
        self.assertIsNone(self.click(50, self.y + 10))
        self.draft.set_preview([], [])
        self.assertEqual(self.draft.lanes(), [])

    def test_colliding_badges_keep_source_indices_and_ranges(self):
        issues = [
            {"start": 29.9, "end": 30, "note": "Cierre"},
            {"start": 15, "end": 18, "note": "Corte"},
            {"start": 15.01, "end": None, "note": "Unión"},
            {"start": 40, "end": 41, "note": "Fuera"},
        ]
        self.draft.set_preview([(13, 22)], issues, selected=2)
        self.draw()
        badges = self.boxes("codex-draft-issue")
        self.assertEqual(len(badges), 3)
        self.assertLess(badges[0][2], badges[1][0])
        self.assertLessEqual(badges[-1][2], sum(self.g))
        for (left, top, right, bottom), expected in zip(badges, [1, 2, 0], strict=True):
            self.assertEqual(self.click((left + right) / 2, (top + bottom) / 2), expected)
        self.assertEqual(self.click(150, self.y + 24), 1)
        self.assertIsNone(self.click(200, self.y + 10))
        self.editor.view = [38, 10]
        self.draw()
        self.assertEqual(len(self.boxes("codex-draft-issue")), 1)
        self.assertIsNone(self.click(400, self.y + 10))
        self.assertEqual(self.click(84, self.y + 10), 3)

    def test_missing_times_display_text_without_inventing_an_anchor(self):
        self.draft.set_preview([], [{"start": None, "end": None, "note": "Sin referente"}])
        self.draw()
        self.assertIn("Aviso 1 sin tiempo", self.canvas.create_text.call_args.kwargs["text"])
        self.assertEqual(self.boxes("codex-draft-issue"), [])
        self.canvas.create_line.assert_not_called()
        self.assertEqual(self.click(50, self.y + 8), 0)
        self.assertIsNone(self.click(50, self.y + 35))

    def test_selected_badge_survives_dense_overlaps_and_untimed_warning(self):
        issues = [{"start": None, "end": None, "note": "General"}]
        issues.extend({"start": 0, "end": 1, "note": "Inicio"} for _ in range(30))
        self.editor.view = [0, 100]
        self.draft.set_preview([], issues, selected=30)
        self.draw()
        self.assertEqual(self.click(50, self.y + 8), 0)
        left, top, right, bottom = self.boxes("codex-draft-issue")[-1]
        self.assertEqual(self.click((left + right) / 2, (top + bottom) / 2), 30)
