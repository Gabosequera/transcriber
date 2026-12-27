import unittest
from math import ceil, floor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import codex_editor as edit
import editorial_trims as trims
from codex_drafts import DraftStore
from codex_podcast import Request


class RegionTests(unittest.TestCase):
    def setUp(self):
        fp = {"size": 12, "hash_muestreado": "h", "inventario_sha256": "i"}
        self.words = [
            {
                "t_ini": i,
                "t_fin": i + 0.4,
                "word_id": str(i),
                "speaker_id": "A",
                "text": f"palabra{i}",
            }
            for i in range(1, 11)
        ]
        master = {
            "media": {"path": "source.wav", "duration": 12, "fingerprint": fp},
            "conversation": {"utterances": []},
            "tracks": {"A": {"words": self.words}},
        }
        self.store = SimpleNamespace(master=master, layers={})
        self.doc = trims.new_document(fp, 12)
        self.opts = {"region": [3, 8], "target_seconds": 3, "editorial_pass": "Ritmo"}

    def plan(self, first, last, zones=()):
        items = [{"first": first, "last": last, "title": "Pausa", "reason": "Ritmo"}]
        return edit.podcast_plan(self.store.master, self.doc, self.opts, self.words, zones, items)

    def apply(self, first, last):
        report = self.plan(first, last)
        self.assertEqual(report.problems, [])
        return report.document

    def assertAside(self, report, *codes):
        """El recorte queda fuera y las decisiones anteriores siguen igual."""
        self.assertEqual({p["code"] for p in report.problems}, set(codes))
        self.assertEqual(report.intervals, [])
        kept = [c for c in self.doc["cuts"] if edit.preserve(c, self.opts)]
        self.assertEqual(report.document["cuts"], trims.validate_document({**self.doc, "cuts": kept})["cuts"])

    def podcast(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        archive = DraftStore(folder / "podcast")
        turn = {"options": self.opts, "model": "mock", "effort": "medium", "feedback": ""}
        saved = Request(archive, {"turn": turn}).run(
            self.store, [], self.doc, [], folder, Event(), lambda _: None,
        )
        self.assertEqual(archive.active(), saved)
        return saved

    def test_scope_in_both_model_calls_and_original_indices(self):
        draft = {
            "summary": "test",
            "items": [{"first": 4, "last": 4, "title": "Quitar", "reason": "Ritmo"}],
        }
        with patch(
            "codex_local.ask",
            side_effect=[draft, {"approved": True, "note": "", "issues": []}],
        ) as ask:
            saved = self.podcast()
        self.assertEqual(saved["status"], "approved")
        self.assertEqual(saved["turn"]["options"]["region"], [3, 8])
        prompt, audit = [call.args[1] for call in ask.call_args_list]
        self.assertIn("4:palabra4", prompt)
        self.assertNotIn("palabra4", audit)
        for text in (prompt, audit):
            self.assertIn("palabra5", text)
            self.assertNotIn("palabra2", text)
            self.assertNotIn("palabra9", text)
        self.assertEqual(saved["document"]["cuts"][0]["t_ini"], 3.92)
        self.assertEqual(saved["intervals"], [[3.92, 4.48]])
        self.assertEqual(self.doc["cuts"], [])

    def test_out_of_scope_proposal_is_saved_and_set_aside_without_retry(self):
        draft = {
            "summary": "Fuera de alcance",
            "items": [{"first": 2, "last": 4, "title": "Quitar", "reason": "Ritmo"}],
        }
        with patch("codex_local.ask", side_effect=[draft, {"approved": True, "note": "", "issues": []}]) as ask:
            saved = self.podcast()
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(saved["result"], draft)
        self.assertEqual(saved["intervals"], [])
        self.assertEqual(self.doc["cuts"], [])

    def test_outside_crossing_rejected_and_different_pass_remain(self):
        for a, b, name, enabled in [
            (1, 1.4, "Ritmo", True),
            (2, 3.1, "Ritmo", True),
            (4, 4.4, "Ritmo", False),
            (5, 5.4, "Muletillas", True),
            (6, 6.4, "Ritmo", True),
        ]:
            cut = trims.add_cut(self.doc, a, b, origin="ai", enabled=enabled)
            cut.update(codex=True, editorial_pass=name)
        doc = self.apply(7, 7)
        self.assertEqual([c["t_ini"] for c in doc["cuts"]], [1, 2, 4, 5, 6.92])
        self.assertAside(self.plan(2, 2), "region")
        self.assertAside(self.plan(8, 8), "region")
        self.assertAside(self.plan(4, 4), "fixed")
        # Otra pasada ya quita este tramo. No hay nada que discutir ni que duplicar.
        self.assertAside(self.plan(5, 5))

    def test_a_long_word_before_the_range_does_not_block_it_but_a_zone_does(self):
        self.words[1]["t_fin"] = 3.2
        self.assertEqual(self.plan(3, 4).intervals, [[3, 4.48]])  # Sin salir del rango por la izquierda.
        zones = [{"state": "accepted", "ranges": [{"t_ini": 4, "t_fin": 5}]}]
        self.assertAside(self.plan(4, 4, zones), "zone")

    def test_nested_short_reaction_cannot_split_longer_speaker(self):
        self.words[1]["t_fin"] = 5.3
        index = edit.cep.WordIndex(self.words)
        self.assertTrue(index.crosses(3.9))
        self.assertFalse(index.crosses(5.4))
        span = edit.span(self.words, {"first": 3, "last": 3}, index)
        self.assertEqual(span, {"t_ini": 2, "t_fin": 5.4})
        self.assertEqual(index.inside(3, 5.2), self.words[2:4])
        # Zonas y Shorts siguen con el bloque entero. Un recorte de Podcast solo quita lo que señala.
        self.assertEqual(self.plan(3, 3).intervals, [[3, 3.4]])

    def test_premiere_context_excludes_active_and_overlapping_cuts(self):
        trims.add_cut(self.doc, 2.2, 4)
        trims.add_cut(self.doc, 3, 5)
        trims.add_cut(self.doc, 6, 7, enabled=False)
        plan = edit.cep.podcast(self.store.master, self.doc, 5)
        self.assertEqual(len(plan["cuts"]), 2)
        for cut in plan["cuts"]:
            self.assertTrue(
                cut["junction_note"].startswith("palabra1 → palabra5 palabra6")
            )

    def test_cuts_that_touch_leave_no_frame_between_them_in_premiere(self):
        """El panel lleva el inicio de cada corte al fotograma siguiente y el final al anterior."""
        borders = (1, 2.231, 2.96, 4.013), (5, 6.004, 6.11)
        for row in borders:
            for a, b in zip(row, row[1:]):
                trims.add_cut(self.doc, a, b)
        trims.add_cut(self.doc, 2.958, 3.5)  # Se pisa con el anterior menos de un fotograma.
        plan = edit.cep.podcast(self.store.master, self.doc, 5)
        self.assertEqual(len(plan["cuts"]), 6)  # Cada uno conserva su marca y su motivo.
        for rate in (24000 / 1001, 25, 30000 / 1001, 50, 60):
            frames = {n for c in plan["cuts"]
                      for n in range(ceil(c["start"] * rate - 1e-8), floor(c["end"] * rate + 1e-8))}
            whole = {n for a, *_, b in borders for n in range(ceil(a * rate - 1e-8), floor(b * rate + 1e-8))}
            self.assertEqual(frames, whole, rate)
        self.assertEqual(trims.merge_intervals((c["start"], c["end"]) for c in plan["cuts"]),
                         trims.enabled_intervals(self.doc))

    def test_a_cut_too_short_for_the_panel_is_left_out_and_the_rest_travels(self):
        """El panel rechaza el archivo entero si un corte se queda sin ningún fotograma."""
        rates = 24000 / 1001, 24, 25, 30000 / 1001, 30, 50, 60
        for a in range(40):  # Uno de 50 a 100 ms en cualquier punto, suelto o pegado a otro por uno o los dos lados.
            for length in (0.05, 0.06, 0.083, 0.084, 0.1):
                start, end = round(1 + a / 1000, 3), round(1 + a / 1000 + length, 3)
                for near in ((), ((0.5, start),), ((end, 1.5),), ((0.5, start), (end, 1.5))):
                    doc = {**self.doc, "cuts": []}
                    for x, y in (*near, (start, end), (6, 7)):
                        trims.add_cut(doc, x, y)
                    plan = edit.cep.podcast(self.store.master, doc, 5)
                    for c in plan["cuts"]:
                        for rate in rates:
                            self.assertGreater(floor(c["end"] * rate + 1e-8), ceil(c["start"] * rate - 1e-8), (c, rate))
                    whole = trims.enabled_intervals(doc)
                    self.assertEqual(trims.merge_intervals((c["start"], c["end"]) for c in plan["cuts"]),
                                     whole if near or length >= 0.084 else whole[1:])
        alone = {**self.doc, "cuts": []}
        trims.add_cut(alone, 1.01, 1.06)
        self.assertRaisesRegex(ValueError, "menos de dos fotogramas", edit.cep.podcast, self.store.master, alone, 5)
        self.assertEqual(edit.cep.podcast(self.store.master, alone, 5, allow_empty=True)["cuts"], [])

    def test_silence_respects_laughter_and_unlisted_interjections_on_other_mics(self):
        self.opts["editorial_pass"] = "Silencios"
        other = {"words": [], "laughter": [{"t_ini": 3.6, "t_fin": 3.7}]}
        self.store.master["tracks"]["B"] = other
        def skipped():
            report = self.plan(3, 4)
            self.assertAside(report)
            self.assertEqual([p["code"] for p in report.notices], ["skipped"])

        skipped()
        other["laughter"].clear()
        self.assertEqual(self.plan(3, 4).intervals, [[3.56, 3.88]])
        other["words"].append(dict(self.words[0], t_ini=3.62, t_fin=3.65))
        skipped()
        self.assertFalse(self.doc["cuts"])

    def test_laughter_context_is_clipped_and_cuts_cannot_bisect_reactions(self):
        self.store.master["tracks"]["A"]["laughter"] = [
            {"t_ini": 1.1, "t_fin": 1.6}, {"t_ini": 2.8, "t_fin": 3.2},
            {"t_ini": 4.3, "t_fin": 4.8}, {"t_ini": 7.9, "t_fin": 9.0},
        ]
        prompt, *_ = edit.prepare(self.store, [], self.doc, "Podcast", self.opts, [], "")
        self.assertIn('"laughter":[[3,3.2],[4.3,4.8],[7.9,8]]', prompt)
        for i in [3, 4]:
            self.assertAside(self.plan(i, i), "laughter")
        self.assertEqual(self.apply(5, 5)["cuts"][0]["t_ini"], 5)

    def test_pause_keeps_both_words_and_rejects_overlap(self):
        self.opts["editorial_pass"] = "Silencios"
        cut = self.apply(3, 4)["cuts"][0]
        self.assertEqual((cut["t_ini"], cut["t_fin"]), (3.56, 3.88))
        self.words[1]["t_fin"] = 3.7
        self.assertAside(self.plan(3, 4))
