"""Validación de los recortes de Podcast sobre conversaciones sintéticas, sin consultas."""

import unittest
from copy import deepcopy

from test_timeline_ai import make_store

import codex_editor as edit
import editorial_trims as trims
import premiere_json as cep


def item(first, last, title):
    return {"title": title, "first": first, "last": last, "reason": "Repetición"}


def episode(*, stretched=False):
    """Voces que se pisan de verdad entre 881 y 907, o una sola palabra mal alineada de 17 s."""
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
            if stretched:
                b = 521.2 if i == 881 else a + 0.3
        elif i <= 909:
            a, b = (521.5, 522) if i == 908 else (522.1, 522.901)
        else:
            a, b = i - 380, i - 379.6
        tid = "AB"[i % 2]
        if stretched and 875 <= i <= 909:
            tid = "B" if i <= 881 else "A"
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


class MisalignedWordTests(unittest.TestCase):
    """El caso real. MMS alargó una palabra corta sobre el silencio de su micro."""

    def setUp(self):
        self.store, self.cuts, self.result = episode(stretched=True)
        self.source = cep.words(self.store.master)

    def plan(self, source, target=2700):
        options = {"editorial_pass": "General", "target_seconds": target}
        return edit.podcast_plan(self.store.master, self.cuts, options, source, [], self.result["items"])

    def test_one_long_word_neither_joins_other_voices_nor_removes_them(self):
        aligned = [{**w, "t_fin": w.get("aligned_end", w["t_fin"])} for w in self.source]
        before = self.plan(aligned)
        self.assertEqual([p["numbers"] for p in before.notices if p["code"] == "overlap"], [[6, 7]])
        self.assertEqual(before.ranges[6], (503.954, 521.2))
        report = self.plan(self.source)
        self.assertEqual(report.problems, [])
        self.assertEqual(len(report.document["cuts"]), 63)
        # Termina con la palabra ajena que se pisa con el margen, no 16 s después.
        self.assertEqual(report.ranges[6], (503.954, 505.714))
        removed = {w["text"] for w in self.source if any(
            a <= w["t_ini"] and w["t_fin"] <= b for a, b in report.ranges.values())}
        self.assertFalse(removed & {f"palabra{i}" for i in range(884, 907)})

    def test_misaligned_word_does_not_fake_a_duration_deficit(self):
        kept = 3600 - sum(b - a for a, b in self.plan(self.source).ranges.values())
        self.assertIsNotNone(self.plan(self.source, kept - 0.5).document)

    def test_bound_keeps_indices_normal_words_and_the_master(self):
        rows = [w for t in self.store.master["tracks"].values() for w in t["words"]]
        self.assertEqual([w["word_id"] for w in self.source],
                         [w["word_id"] for w in sorted(rows, key=lambda w: (w["t_ini"], w["t_fin"]))])
        bounded = [w for w in self.source if "aligned_end" in w]
        self.assertEqual([(w["word_id"], w["t_fin"], w["aligned_end"]) for w in bounded], [("881", 505.634, 521.2)])
        self.assertEqual(max(w["t_fin"] - w["t_ini"] for w in rows), 521.2 - 504.134)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.source = cep.words(self.store.master)
        self.options = {"editorial_pass": "General", "target_seconds": 2700}

    def check_plan(self, items, zones=()):
        original = deepcopy(self.cuts)
        report = edit.podcast_plan(self.store.master, self.cuts, self.options, self.source, zones, items)
        self.assertEqual(original, self.cuts)
        self.assertEqual(bool(report.document), not report.blocked)
        return report

    @staticmethod
    def codes(rows):
        return [(p["code"], p["numbers"]) for p in rows]

    def test_overlap_is_a_union_and_never_blocks_the_other_61(self):
        report = self.check_plan(self.result["items"])
        self.assertEqual(report.problems, [])
        self.assertEqual(self.codes(report.notices), [("overlap", [6, 7])])
        self.assertEqual(len(report.document["cuts"]), 62)
        joined = next(c for c in report.document["cuts"] if c["t_ini"] == 503.954)
        self.assertEqual(joined["t_fin"], 522.901)
        self.assertEqual(joined["title"], "Prueba de micro + Segunda toma")
        self.assertEqual(len(cep.podcast(self.store.master, report.document, 2700)["cuts"]), 62)

    def test_nested_and_chained_cuts_remove_shared_time_once(self):
        items = [item(10, 100, "Largo"), item(11, 15, "Primero"), item(80, 104, "Segundo"), item(200, 201, "Aparte")]
        report = self.check_plan(items)
        self.assertEqual(self.codes(report.notices), [("overlap", [1, 2, 3])])
        self.assertEqual(report.intervals, [[5.0, 52.25], [100.0, 100.75]])

    def test_an_unusable_cut_is_set_aside_with_its_reason(self):
        trims.add_cut(self.cuts, 5, 6, enabled=False)
        zones = [{"state": "accepted", "label": "Introducción", "ranges": [{"t_ini": 30, "t_fin": 31}]}]
        items = [item(10, 14, "Rechazado antes"), item(60, 63, "Zona"), item(False, 6, "Roto"),
                 item(2000, 2001, "Fuera"), "texto", item(300, 305, "Bueno")]
        report = self.check_plan(items, zones)
        self.assertEqual(self.codes(report.problems), [
            ("fixed", [1]), ("zone", [2]), ("indices", [3]), ("indices", [4]), ("indices", [5])])
        self.assertIn("Introducción", report.problems[1]["note"])
        self.assertEqual((report.problems[1]["start"], report.problems[1]["end"]), report.ranges[2])
        self.assertIsNone(report.problems[2]["start"])
        self.assertEqual([c["title"] for c in report.document["cuts"] if c["enabled"]], ["Bueno"])

    def test_previous_cut_is_subtracted_without_touching_it(self):
        fixed = trims.add_cut(self.cuts, 10, 12, accepted=True)
        report = self.check_plan([item(16, 30, "Alrededor"), item(21, 22, "Dentro")])
        self.assertEqual(self.codes(report.notices), [("overlap", [1, 2]), ("covered", [1, 2])])
        self.assertEqual(report.intervals, [[8.0, 10.0], [12.0, 15.25]])
        self.assertIn(fixed, report.document["cuts"])
        inside = self.check_plan([item(21, 22, "Dentro")])
        self.assertEqual((inside.problems, inside.intervals), ([], []))
        self.assertEqual(inside.document["cuts"], [fixed])

    def test_missing_texts_and_submillisecond_rounding_are_not_editorial_problems(self):
        self.source[9].update(t_ini=5.0004, t_fin=5.2494)
        zones = [{"state": "accepted", "ranges": [{"t_ini": 4, "t_fin": 5.0003}]}]
        report = self.check_plan([{"first": 10, "last": 10, "title": "", "reason": None}], zones)
        self.assertEqual(report.problems, [])
        self.assertEqual({p["code"] for p in report.notices}, {"title", "reason"})
        cut, = report.document["cuts"]
        self.assertEqual((cut["title"], cut["reason"]), ("Recorte 1", "Sin motivo guardado"))
        long = self.check_plan([{**item(10, 10, "T" * 400), "reason": "R" * 7000}]).document["cuts"][0]
        self.assertEqual((len(long["title"]), len(long["reason"])), (300, 6000))

    def test_only_global_limits_stop_the_plan(self):
        self.options["target_seconds"] = 3599
        report = self.check_plan([item(10, 20, "Uno"), item(80, 90, "Dos")])
        self.assertEqual(self.codes(report.problems), [("duration", [])])
        self.assertIsNone(report.document)
        self.assertIn("recuperar 9.5 s", report.problems[0]["note"])
        self.options["target_seconds"] = 0
        self.assertEqual(self.codes(self.check_plan([]).problems), [("target", [])])
        self.assertEqual(self.codes(self.check_plan(None).problems), [("format", [])])

    def test_last_word_beyond_the_document_is_clipped_to_its_end(self):
        self.cuts["duration"] = 3599.8
        self.source[-1].update(t_ini=3599.5, t_fin=3599.95)
        report = self.check_plan([item(len(self.source), len(self.source), "Final")])
        self.assertEqual(report.intervals, [[3599.5, 3599.8]])
        self.source[-1].update(t_ini=3601, t_fin=3602)
        self.assertEqual(self.codes(self.check_plan([item(len(self.source), len(self.source), "Final")]).problems),
                         [("bounds", [1])])


if __name__ == "__main__":
    unittest.main()
