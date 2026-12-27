import copy
import tempfile
import unittest
from pathlib import Path

from test_timeline_ai import conversation, make_store

import codex_editor
import editorial_trims
import timeline_ai
from editorial_io import atomic_write_json, forget_project, read_json, watch_project
from transcript_ui import TranscriptIndex
from voice_review import REJECT, UNKNOWN, Review, follow, reviewed_master, voice_name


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

    def again(self):
        """Otra transcripción del mismo audio, con otra numeración y tiempos algo distintos."""
        new = copy.deepcopy(self.base)
        for i, tid in enumerate("AB"):
            self.base["tracks"][tid]["stream_index"] = new["tracks"][tid]["stream_index"] = i
            for n, word in enumerate(new["tracks"][tid]["words"]):
                word.update(word_id=f"{tid}-w-{n:03d}", t_ini=word["t_ini"] + 0.1, t_fin=word["t_fin"] + 0.1)
        for turn in new["conversation"]["utterances"]:
            turn["word_ids"] = [f"{wid[0]}-w-{int(wid[1:]):03d}" for wid in turn["word_ids"]]
        self.info = {"path": "x.tseq", "pistas": [{"idx": i, "source_path": f"{i}.wav", "source_index": 0}
                                                  for i in range(2)]}
        self.published = self.root / "Secuencia.editorial.master.json"
        atomic_write_json(self.published, self.base)
        return new

    def test_corrections_follow_their_words_to_another_transcription(self):
        new = self.again()
        review = Review(self.root, self.base)
        self.assertEqual(follow(self.root, self.published, new, self.info), [])
        review.save({"A0": "B-MIC", "A1": "B-MIC", "B1": "@Eva", "B2": "@Eva", "B3": "@Eva", "B5": REJECT})
        new["tracks"]["B"]["words"][2]["text"] = "algún"  # La frase corregida sigue siendo la misma.
        new["tracks"]["B"]["words"][5].update(t_ini=7.6, t_fin=7.9)  # Y esa palabra ya no está ahí.
        messages = follow(self.root, self.published, new, self.info)
        self.assertEqual(messages, ["Correcciones de voz conservadas · 5 palabras"])
        after = Review(self.root, new)
        self.assertEqual(after.edits, {"A-w-000": "B-MIC", "A-w-001": "B-MIC", "B-w-001": "@Eva", "B-w-002": "@Eva",
                                       "B-w-003": "@Eva"})
        self.assertEqual(after.lost, [])
        self.assertEqual(len(Review(self.root, self.base).edits), 6)
        # Nada que llevar si las palabras son las mismas.
        atomic_write_json(self.published, new)
        self.assertEqual(follow(self.root, self.published, new, self.info), [])

    def test_a_renamed_voice_keeps_its_name_and_what_is_lost_is_told(self):
        new = self.again()
        review = Review(self.root, self.base)
        review.save({**review.change_name("B-MIC", "Eva"), "A2": UNKNOWN, "A3": UNKNOWN})
        for n, word in enumerate(new["tracks"]["B"]["words"]):
            word["text"] = f"otra{n}" if n < 4 else word["text"]
        for word in new["tracks"]["A"]["words"][2:]:
            word["text"] = "nada"
        messages = follow(self.root, self.published, new, self.info)
        after = Review(self.root, new)
        self.assertEqual(after.edits, {f"B-w-{n:03d}": "@Eva" for n in range(6)})
        self.assertEqual([(r["track"], r["t"], r["text"], r["voice"]) for r in after.lost],
                         [("Mic A", 5, "¿Y luego?", "Sin identificar")])
        self.assertIn("Mic A 0:05.0 «¿Y luego?» → Sin identificar", messages[1])
        after.save(after.changed(["A-w-000"], UNKNOWN))
        self.assertEqual(Review(self.root, new).lost, after.lost)  # Corregir otra cosa no las da por hechas.
        self.assertEqual(len(after.unsolved()), 1)
        spoken = after.row_at("A", 5)["word_ids"]
        after.save(after.changed(spoken, UNKNOWN))
        self.assertEqual(Review(self.root, new).unsolved(), [])

    def test_a_correction_still_to_repeat_survives_another_transcription(self):
        for edits in ({}, {"A0": "B-MIC"}):
            with self.subTest(edits=edits):
                self.base = copy.deepcopy(self.original)
                new = self.again()
                review = Review(self.root, self.base)
                review.lost = [{"track": "Mic B", "t": 6.0, "t_fin": 6.9, "voice": "Eva", "text": "Lo publiqué."},
                               {"track": "Mic B", "t": 3.0, "t_fin": 4.4, "voice": "Eva", "text": "Grabé un piloto."}]
                review.save(edits)
                messages = follow(self.root, self.published, new, self.info)
                self.assertIn("Mic B 0:03.0 «Grabé un piloto.» → Eva; Mic B 0:06.0 «Lo publiqué.»", messages[-1])
                after = Review(self.root, new)
                self.assertEqual((len(after.edits), [r["t"] for r in after.lost]), (len(edits), [3, 6]))
                after.save(after.changed(["B-w-001", "B-w-002", "B-w-003"], "@Eva"))
                self.assertEqual([row["t"] for row, _, _ in after.unsolved()], [6])
                # La que ya se repitió no vuelve a pedirse.
                atomic_write_json(self.published, new)
                again = copy.deepcopy(new)
                again["tracks"]["A"]["words"][3]["text"] = "después?"
                follow(self.root, self.published, again, self.info)
                self.assertEqual([r["t"] for r in Review(self.root, again).lost], [6])
                review.path.unlink()

    def test_a_sentence_corrected_halfway_is_not_solved_yet(self):
        review = Review(self.root, self.base)
        review.lost = [{"track": "Mic B", "t": 3.0, "t_fin": 4.4, "voice": "Eva", "text": "Grabé un piloto."}]
        for ids, left in ((["B1"], "un piloto."), (["B3"], "un"), (["B2"], None)):
            review.save(review.changed(ids, "@Eva"))
            self.assertEqual([here["text"] for _, _, here in review.unsolved()], [left] if left else [])
        # Las que se anotaron sin su final se dan por hechas con la palabra que señalan.
        review.lost = [{"track": "Mic B", "t": 3.0, "voice": "Eva", "text": "Grabé un piloto."}]
        self.assertEqual(review.unsolved(), [])

    def test_the_corrections_of_the_voices_that_remain_wait_in_the_earlier_session(self):
        new = self.again()
        first, second = self.root / "uno", self.root / "dos"
        atomic_write_json(first / "Secuencia.tseq", {"tracks": [
            {"kind": "video", "path": "v.mov", "stream": 0}, {"kind": "audio", "path": "0.wav", "stream": 0},
            {"kind": "audio", "path": "1.wav", "stream": 0, "offset": 1.0}]})
        atomic_write_json(first / "editorial/Secuencia.editorial.master.json", self.base)
        before = Review(first / "editorial", self.base)
        before.lost = [{"track": f"Mic {t}", "t": 5.9, "t_fin": 6.9, "voice": "Eva", "text": "Lo publiqué."} for t in "AB"]
        before.save({"A0": REJECT, "B1": "@Eva"})
        atomic_write_json(second / "editorial/views/voice-review.json",
                          {"schema": "voice-review/1", "sources": {}, "from": "uno"})
        del new["tracks"]["A"]
        new["conversation"]["utterances"].pop(0)
        track = new["tracks"].pop("B")
        track["stream_index"] = 0
        for word in track["words"]:  # El micro que queda es ahora el primero y empieza un segundo antes.
            word.update(word_id=word["word_id"].replace("B", "A"), speaker_id="A-MIC", t_ini=word["t_ini"] - 1,
                        t_fin=word["t_fin"] - 1)
        new["conversation"]["utterances"][0].update(track_id="A", word_ids=[w["word_id"] for w in track["words"]])
        new["tracks"]["A"], new["speakers"] = track, {"A-MIC": {"label": "Luis", "track_id": "A"}}
        info = {"path": "x.tseq", "pistas": [{"idx": 0, "source_path": "1.wav", "source_index": 0}]}
        messages = follow(second / "editorial", second / "editorial/Secuencia.editorial.master.json", new, info)
        self.assertEqual(messages[0], "Correcciones de voz conservadas · 1 palabra")
        after = Review(second / "editorial", new)
        self.assertEqual(after.edits, {"A-w-001": "@Eva"})
        self.assertEqual([(r["track"], r["t"], r["t_fin"]) for r in after.lost], [("Mic B", 4.9, 5.9)])

    def test_stale_window_does_not_overwrite(self):
        first = Review(self.root, self.base)
        second = Review(self.root, self.base)
        first.save({"A0": REJECT})
        with self.assertRaisesRegex(ValueError, "Otra ventana"):
            second.save({"A1": UNKNOWN})
        contents = read_json(first.path)
        self.assertEqual(contents["sources"][first.key], {"A0": REJECT})

    def test_a_missing_project_folder_is_not_another_window(self):
        project, away = self.root / "Episodio", self.root / "Movido"
        project.mkdir()
        manifest = atomic_write_json(project / "Episodio.json", {})
        watch_project(manifest)
        self.addCleanup(forget_project, manifest)
        review = Review(project / "editorial", self.base)
        review.save({"A0": REJECT})
        project.rename(away)
        with self.assertRaisesRegex(OSError, "No se encuentra la carpeta del proyecto «Episodio»"):
            review.save({"A0": UNKNOWN})
        self.assertFalse(project.exists())
        away.rename(project)
        review.save({"A0": UNKNOWN})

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
