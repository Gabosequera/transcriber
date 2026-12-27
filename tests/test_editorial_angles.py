import copy
import tempfile
import unittest
from pathlib import Path

from test_projects import fixture

import editorial_angles as angles
import editorial_layers
import sequence_retime
from editorial_angles import Shot

FP = {"size": 1, "hash_muestreado": "a", "inventario_sha256": "b"}


def document(cameras=3, duration=100.0, **fields):
    return dict(angles.new_document(FP, duration, cameras), **fields)


def master(words, **track):
    """{track: [(speaker, start, end)]}"""
    tracks = {}
    for tid, rows in words.items():
        tracks[tid] = {"label": "Micro " + tid, "words": [
            {"word_id": f"{tid}-{i}", "speaker_id": who, "text": "x", "t_ini": a, "t_fin": b}
            for i, (who, a, b) in enumerate(rows)], **track}
    return {"tracks": tracks, "speakers": {}, "conversation": {"utterances": []}}


class Decisions(unittest.TestCase):
    def test_a_wide_camera_holds_several_voices(self):
        doc = document(cameras=2)
        for voice in ("B", "C", "B"):
            doc = angles.with_voice(doc, 0, voice, True)
        self.assertEqual(doc["cameras"], [["C", "B"], []])
        self.assertEqual(angles.with_voice(doc, 0, "C", False)["cameras"], [["B"], []])

    def test_corrections_replace_what_they_cover(self):
        doc = angles.with_fix(document(), 10, 20, 1)
        doc = angles.with_fix(doc, 14, 16, 2)
        self.assertEqual([(f["t_ini"], f["t_fin"], f["camera"]) for f in doc["fixes"]],
                         [(10, 14, 1), (14, 16, 2), (16, 20, 1)])
        self.assertEqual(angles.with_fix(doc, 14, 16, 1)["fixes"], [{"t_ini": 10, "t_fin": 20, "camera": 1}])
        self.assertEqual([(f["t_ini"], f["t_fin"]) for f in angles.with_fix(doc, 0, 16, None)["fixes"]], [(16, 20)])
        self.assertEqual(angles.with_fix(doc, 0, 100, None)["fixes"], [])

    def test_a_leftover_too_short_to_be_seen_disappears(self):
        doc = angles.with_fix(document(), 10, 20, 1)
        self.assertEqual(len(angles.with_fix(doc, 10.1, 20, 2)["fixes"]), 1)
        with self.assertRaises(ValueError):
            angles.with_fix(doc, 5, 5.1, 1)
        self.assertEqual(angles.with_fix(doc, 90, 130, 0)["fixes"][-1]["t_fin"], 100)

    def test_damaged_documents_are_rejected(self):
        good = angles.with_fix(document(), 10, 20, 1)
        for change in ({"schema": "x"}, {"pace": "fast"}, {"active": 1}, {"cameras": [1]}, {"cameras": [["A"]]},
                       {"fixes": [{"t_ini": 5, "t_fin": 9, "camera": 0}, {"t_ini": 8, "t_fin": 10, "camera": 1}]},
                       {"fixes": [{"t_ini": 5, "t_fin": 900, "camera": 0}]}, {"duration": float("nan")}):
            with self.assertRaises(ValueError, msg=str(change)):
                angles.validate_document(dict(good, **change))
        for change in ({"fixes": [{"t_ini": 5}]}, {"fixes": 7}, {"media": [1]}, {"people": {"A": {}}},
                       {"duration": 10 ** 400}, {"people": [1]}, {"revision": "x"}):
            with self.assertRaises(ValueError, msg=str(change)):
                angles.validate_document(dict(good, **change), fingerprint=FP)
        with self.assertRaises(ValueError):
            angles.validate_document(good, fingerprint=dict(FP, size=2))
        with self.assertRaises(ValueError):
            angles.validate_document(good, duration=99)

    def test_saving_counts_revisions_and_reads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "views" / angles.FILE
            self.assertIsNone(angles.load_document(path))
            doc = angles.with_fix(document(), 10, 20, 1)
            angles.save_document(path, doc)
            angles.save_document(path, doc)
            self.assertEqual(doc["revision"], 2)
            self.assertEqual(angles.load_document(path, fingerprint=FP, duration=100), doc)

    def test_first_proposal_and_what_is_missing(self):
        rows = [{"id": i, "label": i.lower()} for i in "AB"]
        self.assertEqual(angles.suggest(rows, 2), [["A"], ["B"]])
        self.assertEqual(angles.suggest(rows, 3), [["A"], ["B"], ["A", "B"]])
        self.assertEqual(angles.suggest(rows, 1), [["A", "B"]])  # Nobody is left without a camera.
        self.assertEqual(angles.suggest([*rows, {"id": "C"}], 2), [["A"], ["B", "C"]])
        doc = document(cameras=0)
        doc["cameras"] = [["A"], ["A"]]
        self.assertEqual(angles.problems(doc, rows, 2), ["b no sale en ninguna cámara."])
        self.assertTrue(angles.ready(doc, rows, 2))
        doc["cameras"] = [["A", "B"], []]
        self.assertFalse(angles.ready(doc, rows, 2))
        self.assertEqual(angles.problems(doc, rows, 2), ["Conecta al menos dos cámaras."])


class Voices(unittest.TestCase):
    def test_people_sharing_a_microphone_are_separate_voices(self):
        data = master({"A": [("A-1", 0, 1), ("A-2", 2, 3)], "B": [("B-MIC", 4, 5)]})
        self.assertEqual([(r["id"], r["track"], r["microphone"]) for r in angles.voices(data)],
                         [("A-1", "A", "Micro A"), ("A-2", "A", "Micro A"), ("B-MIC", "B", "Micro B")])

    def test_a_clip_does_not_start_or_end_with_a_flash(self):
        rows = [angles.Shot(0, 10, 0, "voice"), angles.Shot(10, 20, 1, "voice"), angles.Shot(20, 30, 0, "voice")]
        self.assertEqual(angles.split(rows, 9.8, 20.3), [(9.8, 10, 0), (10, 20, 1), (20, 20.3, 0)])
        self.assertEqual(angles.split(rows, 9.8, 20.3, shortest=.6), [(9.8, 20.3, 1)])
        self.assertEqual(angles.split(rows, 9, 21, shortest=.6), [(9, 10, 0), (10, 20, 1), (20, 21, 0)])
        self.assertEqual(angles.split(rows, 9.9, 10.1, shortest=.6), [(9.9, 10.1, 1)])
        self.assertEqual(angles.split(rows, 9.8, 9.9, shortest=.6), [(9.8, 9.9, 0)])
        rows[0] = rows[0]._replace(reason="manual")
        self.assertEqual(angles.split(rows, 9.8, 20.3, shortest=.6), [(9.8, 10, 0), (10, 20.3, 1)])

    def test_a_corrected_word_does_not_duplicate_a_person(self):
        data = master({"A": [("B-MIC", 0, 1), ("A-MIC", 2, 3)], "B": [("B-MIC", 5, 6)]})
        data["speakers"] = {"B-MIC": {"label": "Mami", "track_id": "B"}}
        self.assertEqual([(r["id"], r["label"], r["microphone"]) for r in angles.voices(data)],
                         [("A-MIC", "Micro A", "Micro A"), ("B-MIC", "Mami", "Micro B")])
        self.assertEqual(angles.speech(data)["B-MIC"], [(0, 1), (5, 6)])

    def test_a_track_without_speakers_is_one_voice(self):
        data = master({"A": [(None, 0, 1)]})
        self.assertEqual([r["id"] for r in angles.voices(data)], ["A"])
        self.assertEqual(angles.speech(data), {"A": [(0, 1)]})

    def test_phrases_ignore_bleed_and_stretched_words(self):
        data = master({"A": [("A", 0, 0.4), ("A", 0.6, 1), ("A", 5, 30)], "B": [("B", 0.1, 0.9)]})
        data["conversation"]["utterances"] = [{"duplicate_secondary": True, "word_ids": ["B-0"]}]
        self.assertEqual(angles.speech(data), {"A": [(0, 1), (5, 5 + angles.WORD_MAX)], "B": []})


class SamePeople(unittest.TestCase):
    """The ids of the voices change, the people do not."""

    TALK = {"ana": [(0, 1), (10, 11), (20, 21)], "bruno": [(5, 6), (15, 16)], "camara": [(30, 31)]}

    def recording(self, **tracks):
        """{track: (microphone, {voice id: person})}"""
        data = master({tid: sorted((voice, a, b) for voice, who in people.items() for a, b in self.TALK[who])
                       for tid, (_, people) in tracks.items()})
        info = {"pistas": []}
        for i, (tid, (file, _)) in enumerate(tracks.items()):
            data["tracks"][tid]["stream_index"] = i
            info["pistas"].append({"source_fp": dict(FP, hash_muestreado=file), "source_index": 0})
        return info, data

    def decided(self, cameras, *recording):
        doc = document(cameras=0)
        doc["cameras"] = cameras
        angles.remember(doc, *recording, "uno")
        return angles.validate_document(doc)

    def test_processing_other_tracks_does_not_swap_the_cameras(self):
        before = self.recording(A=("cam", {"A-MIC": "camara"}), B=("m1", {"B-MIC": "ana"}), C=("m2", {"C-MIC": "bruno"}))
        after = self.recording(A=("m1", {"A-MIC": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        doc = self.decided([["C-MIC"], ["B-MIC"], ["A-MIC", "B-MIC", "C-MIC"]], *before)
        moved = angles.follow(doc, *after, "dos")
        self.assertEqual(moved["cameras"], [["B-MIC"], ["A-MIC"], ["A-MIC", "B-MIC"]])
        self.assertIs(angles.follow(doc, *before, "uno"), doc)

    def test_a_new_name_keeps_its_cameras_and_undo_too(self):
        before = self.recording(A=("m1", {"A-MIC": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        named = self.recording(A=("m1", {"manual-1": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        doc = angles.follow(self.decided([["A-MIC"], ["B-MIC"]], *before), *named, "uno")
        self.assertEqual(doc["cameras"], [["manual-1"], ["B-MIC"]])
        angles.remember(doc, *named, "uno")
        self.assertEqual(angles.follow(doc, *before, "uno")["cameras"], [["A-MIC"], ["B-MIC"]])

    def test_people_of_one_microphone_are_told_apart_by_when_they_speak(self):
        before = self.recording(A=("mesa", {"A-0": "ana", "A-1": "bruno"}))
        after = self.recording(A=("mesa", {"A-0": "bruno", "A-1": "ana"}))
        doc = self.decided([["A-0"], ["A-1"]], *before)
        self.assertEqual(angles.follow(doc, *after, "dos")["cameras"], [["A-1"], ["A-0"]])
        one = self.recording(A=("mesa", {"manual-1": "ana", "A-1": "bruno"}))
        self.assertEqual(angles.follow(doc, *one, "uno")["cameras"], [["manual-1"], ["A-1"]])

    def test_part_of_a_voice_given_to_someone_else_leaves_the_rest(self):
        before = self.recording(A=("m1", {"A-MIC": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        doc = self.decided([["A-MIC"], ["B-MIC"]], *before)
        after = self.recording(A=("m1", {"A-MIC": "camara", "manual-2": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        self.assertIs(angles.follow(doc, *after, "uno"), doc)

    def test_someone_who_is_gone_does_not_leave_the_camera_to_another(self):
        before = self.recording(A=("m1", {"A-MIC": "ana"}), B=("m2", {"B-MIC": "bruno"}))
        after = self.recording(A=("m2", {"A-MIC": "bruno"}))
        doc = angles.follow(self.decided([["A-MIC"], ["B-MIC"]], *before), *after, "dos")
        self.assertEqual(doc["cameras"], [[], ["A-MIC"]])
        nobody = {"pistas": []}, {"tracks": {}}
        self.assertIs(angles.follow(doc, *nobody, "tres"), doc)  # Not processed yet.


class Shots(unittest.TestCase):
    ROWS = [Shot(0, 10, 0, "voice"), Shot(10, 30, 1, "voice"), Shot(30, 100, 0, "voice")]

    def test_lookup_and_division_of_a_kept_stretch(self):
        track = angles.Track(self.ROWS)
        self.assertEqual([track.at(t).camera for t in (0, 9.999, 10, 99, 500)], [0, 0, 1, 0, 0])
        self.assertIsNone(angles.Track([]).at(3))
        self.assertEqual(angles.split(self.ROWS, 5, 40), [(5, 10, 0), (10, 30, 1), (30, 40, 0)])
        self.assertEqual(angles.split(self.ROWS, 12, 20), [(12, 20, 1)])
        self.assertEqual(angles.split([], 12, 20), [(12, 20, None)])

    def test_summary_measures_the_program_after_the_cuts(self):
        total = angles.summary(self.ROWS, [(10, 30)], 2)
        self.assertEqual((total["changes"], total["seconds"], total["share"]), (0, 80, [1, 0]))
        self.assertEqual(angles.summary(self.ROWS, (), 2)["changes"], 2)
        self.assertEqual(angles.summary([], (), 2)["share"], [0, 0])

    def camera(self, end=100):
        return {"path": "x", "parts": [{"path": "x", "offset": 0, "duration": end}]}

    def test_what_a_cut_leaves_of_a_correction_is_not_a_flash(self):
        info = {"videos": [self.camera(), self.camera()], "duracion": 100}
        data = master({"A": [("A", t, t + .9) for t in range(0, 100)], "B": [("B", 98, 99)]})
        doc = angles.with_fix(dict(document(cameras=0), cameras=[["A"], ["B"]]), 20, 30, 1)
        self.assertIn(1, [s.camera for s in angles.shots(doc, info, data) if s.reason == "manual"])
        self.assertEqual({s.camera for s in angles.shots(doc, info, data, [(20.08, 40)])}, {0})

    def test_a_correction_only_counts_where_its_camera_has_picture(self):
        late = {"path": "y", "parts": [{"path": "y", "offset": 25, "duration": 75}]}
        info = {"videos": [self.camera(), late], "duracion": 100}
        doc = angles.with_fix(document(cameras=2), 20, 30, 1)
        self.assertEqual([(s.t_ini, s.t_fin, s.camera) for s in angles.shots(doc, info, {})],
                         [(0, 25, 0), (25, 30, 1), (30, 100, 0)])
        self.assertEqual([angles.recorded(late, a, a + 5) for a in (10, 20.1, 23, 60)], [False, False, True, True])
        self.assertEqual([angles.recorded(late, a, a + 0.1) for a in (24.9, 24.95, 25)], [False, False, True])

    def test_with_only_corrections_the_rest_is_the_camera_of_the_sequence(self):
        info = {"videos": [self.camera()] * 3, "duracion": 100, "sequence": {"camera": 2}}
        doc = angles.with_fix(document(), 20, 30, 1)
        self.assertEqual([s.camera for s in angles.shots(doc, info, {})], [2, 1, 2])

    def test_montage_decides_with_what_its_clips_use(self):
        import editorial_montaje

        doc = editorial_montaje.new_document({}, 100.0)
        for a, b, at in ((60, 70, 0), (25, 55, 12), (50, 62, 50), (5, 8, 70)):
            doc, _ = editorial_montaje.add_clip(doc, a, b, at=at)
        doc["clips"][-1]["camera"] = 1  # It already has its camera, so it asks for nothing.
        self.assertEqual(angles.unused(doc, 100), [(0.0, 25), (70, 100.0)])
        self.assertEqual(angles.unused(None, 100), [(0.0, 100.0)])

    def test_nothing_to_direct(self):
        info = {"videos": [{}, {}], "duracion": 100}
        data = master({"A": [("A", 0, 1)], "B": [("B", 2, 3)]})
        doc = document(cameras=2)
        self.assertEqual(angles.shots(doc, info, data), [])
        doc["cameras"] = [["A"], ["B"]]
        self.assertEqual(angles.shots(dict(doc, active=False), info, data), [])
        self.assertEqual(angles.shots(doc, dict(info, videos=[{}]), data), [])


class Sessions(unittest.TestCase):
    def info(self, *cameras, duration=100):
        return {"videos": [{"path": files[0], "parts": [{"path": f} for f in files]} for files in cameras],
                "duracion": duration, "sequence_fp": dict(FP, size=9)}

    def test_cameras_keep_their_voices_after_reordering(self):
        doc = document(cameras=0)
        doc["cameras"] = [["A"], ["B"], ["A", "B"]]
        doc = angles.with_fix(angles.with_fix(doc, 0, 5, 2), 10, 20, 1)
        old = self.info(["a.mov"], ["b1.mp4", "b2.mp4"], ["c.mov"])
        moved = angles.remap(doc, old, self.info(["c.mov"], ["b2.mp4"], ["new.mov"]))
        self.assertEqual(moved["cameras"], [["A", "B"], ["B"], []])
        self.assertEqual([(f["t_ini"], f["camera"]) for f in moved["fixes"]], [(0, 0), (10, 1)])
        self.assertEqual(moved["media"]["size"], 9)

    def test_separating_a_camera_keeps_its_people_and_corrections(self):
        def part(path, at, length):
            return {"path": path, "offset": at, "duration": length}

        doc = dict(document(cameras=0), cameras=[["A"], ["B"]])
        doc = angles.with_fix(angles.with_fix(doc, 35, 45, 1), 80, 85, 1)
        one, two, whole = part("b1", 0, 40), part("b2", 40, 60), part("a", 0, 100)
        joined = {"videos": [{"parts": [whole]}, {"parts": [one, two]}]}
        apart = {"videos": [{"parts": [whole]}, {"parts": [one]}, {"parts": [two]}]}
        rest = {"duracion": 100, "sequence_fp": FP}
        moved = angles.remap(doc, joined, dict(apart, **rest))
        self.assertEqual(moved["cameras"], [["A"], ["B"], ["B"]])
        self.assertEqual([(f["t_ini"], f["t_fin"], f["camera"]) for f in moved["fixes"]],
                         [(35, 40, 1), (40, 45, 2), (80, 85, 2)])
        back = angles.remap(moved, apart, dict(joined, **rest))
        self.assertEqual((back["cameras"], back["fixes"]), (doc["cameras"], doc["fixes"]))

    def test_corrections_of_a_removed_camera_go_with_it(self):
        doc = angles.with_fix(angles.with_fix(document(cameras=2), 0, 5, 1), 90, 100, 0)
        moved = angles.remap(doc, self.info(["a"], ["b"]), self.info(["a"], duration=95))
        self.assertEqual(moved["fixes"], [{"t_ini": 90, "t_fin": 95, "camera": 0}])

    def test_adding_a_camera_carries_the_decisions_to_the_new_session(self):
        data = fixture()
        data["media"]["duration"] = 24
        fp = data["media"]["fingerprint"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracks = [{"source_path": f"/tmp/mic{i}.wav", "source_index": 0, "source_fp": fp, "delta": 0,
                       "offset": 0, "scale": 1} for i in range(2)]
            old = {"sequence_fp": fp, "pistas": tracks, "videos": [{"path": "a.mov"}]}
            new = dict(copy.deepcopy(old), path=str(root / "Secuencia.tseq"), duracion=24,
                       sequence_fp=dict(fp, hash_muestreado="con cámara"),
                       videos=[{"path": "b.mov"}, {"path": "a.mov"}],
                       sequence={"tracks": [{"kind": "audio"}, {"kind": "audio"}]})
            store = editorial_layers.LayerStore(root / "old", data)
            doc = angles.new_document(fp, 24, 1)
            doc["cameras"] = [["A-MIC"]]
            angles.save_document(root / "old/views" / angles.FILE, angles.with_fix(doc, 2, 4, 0))
            before = (root / "old/views" / angles.FILE).read_bytes()
            state = {"processed": True, "marks": [], "trims": None, "order": []}
            sequence_retime.publish_edits(old, new, state, store, None, None)
            moved = angles.load_document(root / "editorial/views" / angles.FILE,
                                         fingerprint=new["sequence_fp"], duration=24)
            self.assertEqual(moved["cameras"], [[], ["A-MIC"]])
            self.assertEqual(moved["fixes"], [{"t_ini": 2, "t_fin": 4, "camera": 1}])
            self.assertEqual((root / "old/views" / angles.FILE).read_bytes(), before)
            # A damaged file does not stop the change of the sequence.
            (root / "old/views" / angles.FILE).write_text('{"schema": "editorial-angles/1"}')
            new["path"] = str(root / "otra" / "Secuencia.tseq")
            sequence_retime.publish_edits(old, new, state, store, None, None)
            self.assertTrue(state["angles_lost"])
            self.assertFalse((root / "otra/editorial/views" / angles.FILE).exists())


if __name__ == "__main__":
    unittest.main()
