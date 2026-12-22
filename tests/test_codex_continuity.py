"""Empalmes y correcciones locales sobre una conversación sintética, sin consultas al modelo."""

import unittest
from copy import deepcopy

import codex_continuity as continuity
import codex_editor as editor


def rows(*ranges):
    return [[{"start": a, "end": b, "turns": []} for a, b in ranges]]


def cut(a, b, title="Pausa"):
    return {"title": title, "reason": "Ritmo", "first": a, "last": b}


def response(action, first, last):
    return {
        "action": action,
        "first": first,
        "last": last,
        "reason": "Recuperar la pregunta",
    }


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
        self.assertIn("join=1", continuity.audit_prompt(kept))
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


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.source = [
            {"t_ini": i, "t_fin": i + 0.5, "text": f"voz{i + 1}", "speaker_id": "A"}
            for i in range(220)
        ]
        self.draft = {
            "summary": "Resumen original",
            "items": [
                cut(1, 2, "Apertura"),
                cut(100, 110),
                cut(125, 132, "Corte ajeno"),
            ],
        }
        self.issue = {"start": 99, "end": 109.5, "note": "Pregunta perdida"}

    def request(self, issue=None):
        return continuity.repair_request(
            self.source, self.draft, issue or self.issue, "Recupera contexto"
        )

    def merge(self, scope, repair):
        return continuity.merge_repair(self.source, self.draft, scope, repair)

    def test_prompt_is_local_and_merge_changes_one_decision_without_mutation(self):
        original = deepcopy(self.draft)
        prompt, shape, scope = self.request()
        for wanted in (
            "Pregunta perdida",
            "Recupera contexto",
            '"voz99"',
            '"voz111"',
            '"voz103"',
        ):
            self.assertIn(wanted, prompt)
        for unrelated in (
            "Resumen original",
            "Corte ajeno",
            "Apertura",
            '"voz2"',
            '"voz125"',
            '"voz219"',
        ):
            self.assertNotIn(unrelated, prompt)
        self.assertFalse(shape["additionalProperties"])
        self.assertIn("shorten", shape["properties"]["action"]["enum"])
        repaired = self.merge(scope, response("shorten", 103, 109))
        self.assertEqual(
            repaired["items"],
            [
                original["items"][0],
                dict(cut(103, 109), reason="Recuperar la pregunta"),
                original["items"][2],
            ],
        )
        self.assertEqual(repaired["summary"], "Recuperar la pregunta")
        repaired["items"][0]["title"] = "Cambio posterior"
        self.assertEqual(self.draft, original)

    def test_restore_opening_or_closing_without_touching_other_cuts(self):
        for time, slot in ((1.5, 0), (124, 2)):
            with self.subTest(time=time):
                _, _, scope = self.request(dict(self.issue, start=time, end=time))
                items = self.draft["items"].copy()
                original = items.pop(slot)
                result = self.merge(
                    scope, response("restore", original["first"], original["last"])
                )
                self.assertEqual(result["items"], items)

    def test_manual_loop_must_identify_one_complete_draft_cut(self):
        for a, b in (
            (None, None),
            (3, 5),
            (100, 109),
            (0, 200),
            (-1, 0),
            (112, 111),
            (False, 2),
            (1, float("inf")),
        ):
            with self.subTest(start=a, end=b), self.assertRaises(ValueError):
                self.request(dict(self.issue, start=a, end=b))
        _, _, scope = self.request(dict(self.issue, start=95, end=115))
        self.assertEqual(
            len(self.merge(scope, response("restore", 100, 110))["items"]), 2
        )

    def test_untrusted_response_cannot_expand_duplicate_or_replace_the_plan(self):
        _, _, scope = self.request()
        for repair in (
            response("shorten", 99, 102),
            response("shorten", 110, 111),
            response("shorten", 102, 101),
            response("shorten", 100, 110),
            response("shorten", True, 105),
            response("shorten", 100.0, 104),
            response("restore", 102, 104),
            response("unchanged", 100, 110),
            response("replace", 100, 110),
            dict(response("restore", 100, 110), items=[]),
            dict(response("shorten", 101, 105), reason=" "),
            {},
            None,
        ):
            with self.subTest(repair=repair), self.assertRaises(ValueError):
                self.merge(scope, repair)

    def test_rejects_stale_source_or_draft(self):
        _, _, scope = self.request()
        self.source[100]["text"] = "Corregida"
        with self.assertRaises(ValueError):
            self.merge(scope, response("restore", 100, 110))
        _, _, scope = self.request()
        self.draft["items"].reverse()
        with self.assertRaises(ValueError):
            self.merge(scope, response("restore", 100, 110))

    def test_simultaneous_speech_cannot_be_shortened_to_same_actual_span(self):
        self.source[98]["t_fin"] = 112.7
        _, _, scope = self.request(dict(self.issue, start=98, end=112.7))
        with self.assertRaisesRegex(ValueError, "recupera"):
            self.merge(scope, response("shorten", 100, 101))

    def test_silence_uses_gap_not_word_interval(self):
        self.draft["items"] = [cut(2, 3)]
        issue = dict(self.issue, start=1.66, end=1.88, editorial_pass="Silencios")
        _, shape, scope = self.request(issue)
        self.assertNotIn("shorten", shape["properties"]["action"]["enum"])
        self.assertEqual(self.merge(scope, response("restore", 2, 3))["items"], [])
        with self.assertRaises(ValueError):
            self.merge(scope, response("shorten", 2, 2))

    def test_old_silence_requires_exact_gap_when_pass_is_unknown(self):
        self.draft["items"] = [cut(2, 3)]
        issue = dict(self.issue, start=1.66, end=1.88)
        _, shape, _ = self.request(issue)
        self.assertNotIn("shorten", shape["properties"]["action"]["enum"])
        with self.assertRaises(ValueError):
            self.request(dict(issue, end=1.90))
        with self.assertRaises(ValueError):
            self.request(dict(issue, editorial_pass="General"))

    def test_long_cut_can_only_be_shortened_at_visible_edges(self):
        self.draft["items"] = [cut(1, 220)]
        prompt, _, scope = self.request(dict(self.issue, start=0, end=219.5))
        self.assertNotIn('"voz111"', prompt)
        with self.assertRaises(ValueError):
            self.merge(scope, response("shorten", 111, 217))
        self.assertEqual(
            self.merge(scope, response("shorten", 2, 219))["items"][0]["first"], 2
        )
