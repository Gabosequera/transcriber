import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from timeline_sync import TimelineSync, blocked, group_indices


class LinkedTracks(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"kind": "video", "label": "V1", "path": "camera.mov", "offset": 2},
            {"kind": "audio", "label": "A1", "path": "camera.mov", "offset": 2},
            {"kind": "audio", "label": "A2", "path": "mic.wav", "offset": 0},
        ]
        sources = Mock(loading=False)
        sources.snapshot.return_value = self.rows
        self.sync = TimelineSync(
            SimpleNamespace(sources=sources, worker=None, processing=False, editor=Mock(), info=True)
        )

    def test_dispatch_waits_until_tk_has_applied_the_result(self):
        self.sync.w.processing = True
        self.sync.auto()
        self.sync.precise(0)
        self.sync.w.sources.add.assert_not_called()


    def test_lock_option_and_unlink(self):
        self.assertEqual(group_indices(self.rows, 0), {0, 1})
        self.assertEqual(group_indices(self.rows, 1), {1})
        self.rows[1]["locked"] = True
        self.assertTrue(blocked(self.rows, group_indices(self.rows, 0)))
        self.assertEqual(group_indices(self.rows, 0, independent=True), {0})
        self.sync.auto()
        self.sync.precise(0)
        self.sync.w.sources.add.assert_not_called()
        self.rows[0]["linked"] = False
        self.assertEqual(group_indices(self.rows, 0), {0})

    def test_relink_preserves_relative_offset_on_numeric_edit(self):
        self.rows[0]["linked"] = self.rows[1]["linked"] = True
        self.rows[1]["offset"] = 3
        with patch("timeline_sync.simpledialog.askfloat", return_value=1.25):
            self.sync.precise(1)
        self.assertEqual([r["offset"] for r in self.rows], [0.25, 1.25, 0])
        self.sync.w.sources.add.assert_called_once()
