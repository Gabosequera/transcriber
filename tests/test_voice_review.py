import copy
import tempfile
import unittest
from pathlib import Path

from test_timeline_ai import conversation, make_store

import codex_editor
import editorial_trims
import timeline_ai
from editorial_io import read_json
from transcript_ui import TranscriptIndex
from voice_review import REJECT, UNKNOWN, Review, reviewed_master, voice_name


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = conversation()
        for u in self.base["conversation"]["utterances"]:
            tid = u["word_ids"][0][0]
            track = self.base["tracks"][tid]
            words = track["words"]
            u.update(
                track_id=tid,
                speaker_id=words[0]["speaker_id"],
                t_ini=words[0]["t_ini"],
                t_fin=words[-1]["t_fin"],
                text=" ".join(w["text"] for w in words),
            )
            track["utterances"] = [u]
        self.original = copy.deepcopy(self.base)
        self.cuts = editorial_trims.new_document(self.base["media"]["fingerprint"], 8)

    def test_aligned_turns_seek_and_split_partial_attribution(self):
        review = Review(self.root, self.base)
        self.assertFalse(review.path.exists())
        self.assertEqual(list(review.lanes), ["A", "B"])
        self.assertEqual(review.lanes["A"].at(1)["text"], "¿Cómo empezaste?")
        self.assertIsNone(review.lanes["A"].at(1.9))
        self.assertEqual(len(review.lanes["A"].visible(1.5, 5.1)), 2)
        review.save(review.changed(["A1"], "B-MIC"))
        self.assertEqual(review.lanes["A"].at(1.1)["voice"], "A-MIC")
        self.assertEqual(review.lanes["A"].at(1.5)["voice"], "B-MIC")
        reloaded = Review(self.root, self.base)
        self.assertEqual(reloaded.edits, {"A1": "B-MIC"})
        rows = reloaded.master["conversation"]["utterances"]
        self.assertEqual([r["text"] for r in rows[:2]], ["¿Cómo", "empezaste?"])
        self.assertIn("Luis", TranscriptIndex(reloaded.master, rows).names[1])
        self.assertEqual(self.base, self.original)
        self.assertEqual(reloaded.master["tracks"]["A"]["words"][1]["t_ini"], 1.5)
        md = timeline_ai.Timeline(make_store(reloaded.master), [], self.cuts).markdown()
        self.assertIn('"Luis" · pista A "Mic A" · pista B "Mic B"', md)

    def test_false_positive_reversible_and_absent_from_both_ai_paths(self):
        review = Review(self.root, self.base)
        review.save(review.changed(["B0"], REJECT))
        self.assertEqual(review.lanes["B"].at(2.2)["voice"], REJECT)
        view = reviewed_master(self.root, self.base)
        store = make_store(view)
        result = timeline_ai.Timeline(store, [], self.cuts)
        self.assertNotIn("Pues", result.markdown())
        prompt = codex_editor.prepare(store, [], self.cuts, "Podcast", {}, [], "")[0]
        self.assertNotIn("Pues", prompt)
        self.assertEqual(view["media"], self.original["media"])
        self.assertEqual(len(self.base["tracks"]["B"]["words"]), 6)
        self.assertNotIn("Pues", str(view["conversation"]))
        review.save(review.changed(["B0"], None))
        self.assertIs(review.master, self.base)
        self.assertEqual(self.original, self.base)

    def test_new_name_and_unidentified_override(self):
        review = Review(self.root, self.base)
        review.save(review.changed(["B0"], UNKNOWN))
        review.save(review.change_name("B-MIC", "Paula"))
        self.assertEqual(review.edits["B0"], UNKNOWN)
        self.assertEqual(review.edits["B1"], voice_name("Paula"))
        timeline = timeline_ai.Timeline(make_store(review.master), [], self.cuts).markdown()
        self.assertIn("sin identificar", timeline)
        self.assertIn('"Paula"', timeline)
        self.assertNotIn('"Luis"', timeline)

    def test_no_carry_over_to_another_source_or_different_words(self):
        review = Review(self.root, self.base)
        review.save(review.changed(["A0"], REJECT))
        other = copy.deepcopy(self.base)
        other["tracks"]["A"]["words"][0]["text"] = "Otra"
        changed = Review(self.root, other)
        self.assertEqual(changed.edits, {})
        changed.save(changed.changed(["A1"], UNKNOWN))
        self.assertEqual(Review(self.root, self.base).edits, {"A0": REJECT})
        moved = copy.deepcopy(self.base)
        moved["media"]["path"] = "otra ruta"
        self.assertEqual(Review(self.root, moved).edits, {"A0": REJECT})
        moved["media"]["fingerprint"]["size"] += 123
        self.assertEqual(Review(self.root, moved).edits, {})

    def test_stale_window_does_not_overwrite(self):
        first = Review(self.root, self.base)
        second = Review(self.root, self.base)
        first.save({"A0": REJECT})
        with self.assertRaisesRegex(ValueError, "Otra ventana"):
            second.save({"A1": UNKNOWN})
        contents = read_json(first.path)
        self.assertEqual(contents["sources"][first.key], {"A0": REJECT})

    def test_diarization_and_uncertain_assignment(self):
        track = self.base["tracks"]["A"]
        track.update(focus=False, diarization={"turns": []})
        track["words"][1].update(speaker_id="A-2", speaker_assignment="nearest")
        self.base["speakers"]["A-2"] = {"label": "Otra voz", "track_id": "A"}
        review = Review(self.root, self.base)
        self.assertTrue(review.lanes["A"].at(1.6)["risk"])
        self.assertEqual(review.lanes["A"].at(1.6)["voice"], "A-2")
        review.save({"A1": "A-MIC"})
        self.assertFalse(review.lanes["A"].at(1.6)["risk"])
        self.assertFalse(
            timeline_ai.Timeline(make_store(review.master), [], self.cuts).rows[1].uncertain
        )

    def test_without_speaker_analysis_or_secondary_observations(self):
        self.base["conversation"]["utterances"][0]["duplicate_secondary"] = True
        track = self.base["tracks"]["B"]
        track["focus"] = False
        for w in track["words"]:
            w.pop("speaker_id")
        review = Review(self.root, self.base)
        self.assertFalse(review.lanes)
        self.assertIs(review.master, self.base)
