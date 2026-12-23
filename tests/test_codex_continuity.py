"""Empalmes y correcciones locales sobre una conversación sintética, sin consultas al modelo."""

import unittest

import codex_continuity as continuity
import codex_editor as editor


def rows(*ranges):
    return [[{"start": a, "end": b, "turns": []} for a, b in ranges]]


class AuditTests(unittest.TestCase):
    def test_strict_schema(self):
        shape = continuity.audit_schema()
        self.assertEqual(set(shape["required"]), {"approved", "note", "issues"})
        self.assertFalse(shape["additionalProperties"])
        item = shape["properties"]["issues"]["items"]
        self.assertEqual(set(item["required"]), {"join", "note"})
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(item["properties"]["join"]["type"], "integer")

    def test_region_uses_source_times_including_silent_blocks_and_endpoints(self):
        doc = {
            "duration": 100,
            "cuts": [
                {"t_ini": 18, "t_fin": 20, "enabled": True},
                {"t_ini": 29, "t_fin": 37, "enabled": True},
                {"t_ini": 36, "t_fin": 38, "enabled": True},
                {"t_ini": 50, "t_fin": 52, "enabled": False},
                {"t_ini": 75, "t_fin": 80, "enabled": True},
            ],
        }
        kept = editor.projection("Podcast", doc, [], [18, 80])
        prompt = continuity.audit_prompt(kept)
        self.assertIn("[1,29.0,38.0]", prompt)
        problems = [{"join": n, "note": f"Fallo {n}"} for n in (1, 0, 2)]
        issues = continuity.parse_issues(
            {"approved": False, "note": "Revisar", "issues": problems}, kept, 100
        )
        self.assertEqual(
            issues,
            [
                {"start": 29.0, "end": 38.0, "note": "Fallo 1"},
                {"start": 20.0, "end": 20.0, "note": "Fallo 0"},
                {"start": 75.0, "end": 75.0, "note": "Fallo 2"},
            ],
        )

    def test_single_segment_has_two_boundaries(self):
        kept = rows((2, 7))
        self.assertIn("[[0,2,2],[1,7,7]]", continuity.audit_prompt(kept))
        audit = {
            "issues": [{"join": 0, "note": "Apertura"}, {"join": 1, "note": "Cierre"}]
        }
        issues = continuity.parse_issues(audit, kept, 10)
        self.assertEqual([(i["start"], i["end"]) for i in issues], [(2, 2), (7, 7)])
        self.assertEqual(
            continuity.parse_issues({"approved": True, "note": "Bien"}, kept, 10), []
        )

    def test_invalid_anchors_never_pick_a_neighbour(self):
        for anchor in (True, 1.0, -1, 3, "1", None):
            with self.subTest(anchor=anchor):
                audit = {"issues": [{"join": anchor, "note": "No se entiende"}]}
                self.assertEqual(
                    continuity.parse_issues(audit, rows((0, 3), (7, 8)), 10),
                    [{"start": None, "end": None, "note": "No se entiende"}],
                )
        for kept in ([], [[]], rows((0, 3), (7, 8)), rows((0, 3), (1, 2))):
            with self.subTest(kept=kept):
                issue = continuity.parse_issues(
                    {"issues": [{"join": 1, "note": "Algo"}]}, kept, 4
                )[0]
                self.assertIsNone(issue["start"])
                self.assertIsNone(issue["end"])

    def test_legacy_note_matches_an_exact_boundary_only(self):
        kept = rows((3647.360, 3706.479), (3720, 3800))
        note = "La respuesta queda suelta al final del bloque 3647.360–3706.479."
        audit = {"approved": False, "note": note}
        self.assertEqual(
            continuity.parse_issues(audit, kept, 3900),
            [{"start": 3706.479, "end": 3720, "note": note}],
        )
        for text in ("Sin premisa.", note.replace("3647", "3648"), note + " " + note):
            self.assertEqual(
                continuity.parse_issues({"note": text}, kept, 3900),
                [{"start": None, "end": None, "note": text}],
            )

    def test_separate_passages_never_share_a_join(self):
        kept = [rows((0, 3), (7, 9))[0], rows((40, 44), (50, 60))[0]]
        self.assertIn("[[0,0,0],[1,3,7],[2,9,9],[3,40,40],[4,44,50],[5,60,60]]", continuity.audit_prompt(kept))
        issue, = continuity.parse_issues({"issues": [{"join": 4, "note": "Falta la pregunta"}]}, kept, 100)
        self.assertEqual((issue["start"], issue["end"]), (44, 50))
