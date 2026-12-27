"""Ajustes del usuario sobre un borrador, en un archivo temporal."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import draft_edits as edits
import pause_analysis
from editorial_io import atomic_write_json, read_json


class DraftEditsTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "views" / edits.FILE

    def test_every_change_is_a_new_document(self):
        doc = edits.new("huella")
        before = deepcopy(doc)
        moved = edits.with_range(doc, "w10-20", 4.00049, 9)
        self.assertEqual(moved["edits"], {"w10-20": {"t_ini": 4.0, "t_fin": 9.0}})
        kept = edits.with_keep(moved, "w10-20", True)
        self.assertEqual(kept["edits"]["w10-20"], {"t_ini": 4.0, "t_fin": 9.0, "keep": True})
        self.assertEqual(edits.with_range(kept, "w10-20", None, 8)["edits"]["w10-20"], {"t_fin": 8.0, "keep": True})
        self.assertEqual(edits.with_keep(edits.with_keep(doc, "p3-4", False), "p3-4", None), before)
        self.assertEqual(edits.without(kept, "w10-20"), before)
        self.assertEqual(edits.without(doc, "w1-2"), before)
        self.assertEqual((doc, len(moved["edits"]["w10-20"])), (before, 2))

    def test_keys_match_the_ones_of_the_measured_pauses(self):
        for pause in ({"after": 3, "before": 4}, {"after": 3, "before": 4, "part": 2}):
            key = pause_analysis.key(pause)
            self.assertIn(key, edits.with_keep(edits.new("x"), key, True)["edits"])

    def test_impossible_adjustments_are_rejected(self):
        doc = edits.new("huella")
        for key, a, b in (("w1-2", 5, 5.04), ("w1-2", 6, 5), ("w1-2", -1, 5), ("w1-2", float("nan"), 5),
                          ("w1-2", True, 5), ("3", 1, 2), ("p1", 1, 2), ("w1-2-3", 1, 2), (None, 1, 2)):
            with self.subTest(key=key, a=a, b=b), self.assertRaises(ValueError):
                edits.with_range(doc, key, a, b)
        with self.assertRaises(ValueError):
            edits.with_keep(doc, "w1-2", "sí")

    def test_revision_always_grows_even_after_undoing(self):
        self.assertEqual(edits.load(self.path, "huella"), edits.new("huella"))
        first = edits.save(self.path, edits.with_keep(edits.new("huella"), "w1-2", True))
        second = edits.save(self.path, edits.with_range(first, "w1-2", 1, 3))
        undone = edits.save(self.path, first)
        self.assertEqual([d["revision"] for d in (first, second, undone)], [1, 2, 3])
        self.assertEqual(edits.load(self.path, "huella"), undone)
        self.assertEqual(undone["edits"], first["edits"])

    def test_another_transcription_starts_empty_without_going_back(self):
        saved = edits.save(self.path, edits.with_keep(edits.new("huella"), "w1-2", True))
        other = edits.load(self.path, "otra")
        self.assertEqual((other["edits"], other["speech"], other["revision"]), ({}, "otra", saved["revision"]))
        self.assertEqual(edits.load(self.path, "huella"), saved)

    def test_the_settings_of_another_speech_wait_until_it_comes_back(self):
        first = {**edits.with_range(edits.new("uno"), "w1-2", 1, 3), "scope": "voces", "others": {"otras": {"p3-4": {"keep": True}}}}
        edits.save(self.path, first)
        second = edits.save(self.path, edits.with_keep(edits.load(self.path, "dos"), "w8-9", True))
        self.assertEqual((second["edits"], second["away"]), ({"w8-9": {"keep": True}}, {"uno": edits.own(first)}))
        back = edits.save(self.path, edits.load(self.path, "uno"))
        self.assertEqual((edits.own(back), back["away"]), (edits.own(first), {"dos": {"edits": second["edits"]}}))
        for n in range(edits.AWAY + 5):  # Sin ajustar nada no se guarda nada, y las más antiguas dejan sitio.
            edits.save(self.path, edits.load(self.path, f"sin ajustes {n}"))
            edits.save(self.path, edits.with_keep(edits.load(self.path, f"otra {n}"), "w1-2", True))
        self.assertEqual(list(edits.load(self.path, "última")["away"]), [f"otra {n + 5}" for n in range(edits.AWAY)])

    def test_a_damaged_file_is_reported_and_a_failed_save_keeps_the_old_one(self):
        saved = edits.save(self.path, edits.with_keep(edits.new("huella"), "w1-2", True))
        with patch("editorial_io.os.replace", side_effect=OSError("Disco lleno")), self.assertRaises(OSError):
            edits.save(self.path, edits.without(saved, "w1-2"))
        self.assertEqual(read_json(self.path), saved)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], [edits.FILE])
        with self.assertRaises(ValueError):
            edits.save(self.path, {**saved, "edits": {"w1-2": {"volumen": 3}}})
        for bad in ({}, [], {**saved, "revision": -1}, {**saved, "edits": {"w1-2": {}}}, {**saved, "away": []},
                    {**saved, "speech": "otra", "away": {"huella": {"edits": {"w1-2": {}}}}}):
            atomic_write_json(self.path, bad)
            with self.assertRaisesRegex(ValueError, "ajustes del borrador"):
                edits.load(self.path, "huella")

    def test_changes_accepts_the_document_or_its_rows(self):
        rows = {"w1-2": {"keep": True}}
        self.assertEqual(edits.changes({**edits.new("x"), "edits": rows}), rows)
        self.assertEqual((edits.changes(rows), edits.changes(None), edits.changes(edits.new("x"))), (rows, {}, {}))


if __name__ == "__main__":
    unittest.main()
