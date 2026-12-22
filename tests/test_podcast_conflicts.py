"""Recuperación de borradores de Podcast sin medios ni acceso al servicio."""

import unittest
from copy import deepcopy

import editorial_trims as trims
import premiere_json as cep
from test_timeline_ai import make_store

import codex_editor as edit


def item(first, last, title):
    return {"title": title, "first": first, "last": last, "reason": "Repetición"}


def episode():
    tracks = {"A": {"words": []}, "B": {"words": []}}
    for i in range(1, 1100):
        if i < 875:
            a, b = i / 2, i / 2 + 0.25
        elif i <= 880:
            a = 503.954 + (i - 875) * 0.03
            b = a + 0.025
        elif i <= 907:
            a = 504.134 + (i - 881) * 0.64
            b = a + 0.7 if i < 907 else 521.441
        elif i <= 909:
            a, b = (521.5, 522) if i == 908 else (522.1, 522.901)
        else:
            a, b = i - 380, i - 379.6
        tid = "AB"[i % 2]
        tracks[tid]["words"].append({
            "t_ini": round(a, 3), "t_fin": round(b, 3), "track_id": tid,
            "word_id": str(i), "text": f"palabra{i}",
        })
    fingerprint = {"size": 12, "hash_muestreado": "h", "inventario_sha256": "i"}
    store = make_store({
        "media": {"path": "ensayo.wav", "duration": 3600, "fingerprint": fingerprint},
        "conversation": {"utterances": []}, "tracks": tracks,
    })
    items = [item(i, i, f"Inicio {i}") for i in range(10, 60, 10)]
    items += [item(875, 881, "Prueba de micro"), item(907, 909, "Segunda toma")]
    items += [item(i, i, f"Cierre {i}") for i in range(960, 1016)]
    return store, trims.new_document(fingerprint, 3600), {"summary": "Pasada completa", "items": items}


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.source = cep.words(self.store.master)
        self.options = {"editorial_pass": "General", "target_seconds": 2700}

    def check_plan(self, items, zones=()):
        original = deepcopy(self.cuts)
        report = edit.podcast_plan(self.store.master, self.cuts, self.options, self.source, zones, items)
        self.assertEqual(original, self.cuts)
        self.assertEqual(bool(report.document), not report.problems)
        return report

    def test_transitive_overlap_across_mics_and_duration_union(self):
        items = self.result["items"]
        self.assertEqual(len(items), 63)
        self.options["target_seconds"] = 3550
        report = self.check_plan(items)
        self.assertEqual(report.ranges[6], (503.954, 521.441))
        self.assertEqual(report.ranges[7], (504.134, 522.901))
        self.assertEqual(report.affected, {6, 7})
        problem, = report.problems
        self.assertEqual(problem["numbers"], [6, 7])
        self.assertIn("simultáneas", problem["note"])
        self.assertEqual((problem["start"], problem["end"]), (503.954, 522.901))
        with self.assertRaisesRegex(ValueError, "solapan"):
            edit.plan(self.store, self.cuts, "Podcast", self.options, self.source, [], {}, self.result)

    def test_multiple_groups_and_distinct_constraints_in_one_pass(self):
        trims.add_cut(self.cuts, 5, 6, enabled=False)
        zones = [{"state": "accepted", "label": "Introducción", "ranges": [{"t_ini": 10, "t_fin": 11}]}]
        self.options.update(target_seconds=3599, region=[3, 45])
        items = [item(a, b, f"Prueba {a}") for a, b in (
            (10, 14), (14, 17), (17, 20), (50, 60), (53, 56), (1, 1), (False, 6), (2000, 2000),
        )]
        items.append({"title": "", "reason": "", "first": 22, "last": 23})
        report = self.check_plan(items, zones)
        self.assertEqual({p["code"] for p in report.problems}, {
            "overlap", "indices", "fixed", "zone", "duration", "region", "title", "reason",
        })
        self.assertEqual([p["numbers"] for p in report.problems if p["code"] == "overlap"],
                         [[1, 2, 3], [4, 5]])
        for p in report.problems:
            if p["code"] in {"indices", "duration"}:
                self.assertIsNone(p["start"])
                self.assertIsNone(p["end"])
        self.assertNotIn(7, report.ranges)
        self.assertNotIn(8, report.ranges)

    def test_touching_edges_safe_rounding_into_voice_or_zone_blocked(self):
        self.source[10]["t_ini"] = self.source[9]["t_fin"]
        self.assertIsNotNone(self.check_plan([item(10, 10, "Uno"), item(11, 11, "Dos")]).document)
        self.source[9].update(t_ini=5.0004, t_fin=5.2494)
        zones = [{"state": "accepted", "ranges": [{"t_ini": 4, "t_fin": 5.0003}]}]
        report = self.check_plan([item(10, 10, "Uno")], zones)
        self.assertEqual({p["code"] for p in report.problems}, {"speech", "zone"})
