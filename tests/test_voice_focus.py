"""Regression checks without model downloads, hardware or microphone access."""

import threading
import unittest
from importlib.util import find_spec
from unittest.mock import patch

import numpy as np

from vmix_director import Director, Route, VMix


class DirectorTests(unittest.TestCase):
    def test_debounce_shared_shot_overlap_and_silence(self):
        director = Director([Route(i + 1, i // 2 + 1, str(i)) for i in range(4)], wide=3)
        changes = []
        for tick in range(150):
            # Both people in the left shot, a brief interruption, sustained
            # overlap between shots, the right shot alone, then silence.
            active = [tick < 60, tick < 26, 15 <= tick < 17 or 45 <= tick < 94, False]
            cut = director.step(tick / 10, active)
            if cut:
                changes.append((tick, cut))
        self.assertEqual([cam for _, cam in changes], [1, 3, 2, 3])
        self.assertTrue(all(b[0] - a[0] >= 24 for a, b in zip(changes, changes[1:])))

    def test_manual_override_and_stop_take_priority(self):
        mixer = VMix("localhost:8088")
        inputs = {1: {"key": "one"}, 2: {"key": "two"}}
        stop = threading.Event()
        with (
            patch.object(mixer, "read", return_value=(inputs, 1)) as read,
            patch.object(mixer, "_request") as send,
        ):
            mixer.arm([1, 2])
            mixer.cut(2, stop)
            send.assert_called_once_with({"Function": "CutDirect", "Input": "two"})
            with self.assertRaisesRegex(ValueError, "manual"):
                mixer.cut(1, stop)
            read.return_value = (inputs, 2)
            stop.set()
            mixer.cut(1, stop)
            self.assertEqual(send.call_count, 1)


@unittest.skipUnless(find_spec("scipy"), "Requiere las dependencias de audio")
class AudioTests(unittest.TestCase):
    def test_streamed_envelope_matches_memory_and_honors_cancel(self):
        import tempfile
        from pathlib import Path

        from voice_sync import RATE, AudioWindows, _envelope

        samples = np.random.default_rng(20).normal(size=RATE * 61 + 43).astype("<f4")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sound.f32"
            samples.tofile(path)
            cancel = threading.Event()
            reader = AudioWindows(path, cancel)
            np.testing.assert_allclose(_envelope(reader), _envelope(samples))
            self.assertIs(_envelope(reader), reader.levels())
            np.testing.assert_equal(reader[-300:], samples[-300:])
            cancel.set()
            with self.assertRaises(InterruptedError):
                reader[1:100]

    def test_signed_delay_and_drift(self):
        from scipy.signal import resample_poly

        from voice_sync import RATE, estimate

        rng = np.random.default_rng(217)
        voice = rng.normal(size=RATE * 40).astype(np.float32)
        voice *= np.repeat(rng.uniform(0.01, 1, 400), RATE // 10)
        source = resample_poly(voice, 2499, 2500)
        reference = np.pad(voice, (RATE, 0))
        clock = estimate(reference, -source)
        self.assertAlmostEqual(clock.offset, 1, delta=0.002)
        self.assertAlmostEqual(clock.at(len(source) / RATE), 41, delta=0.002)
        self.assertLess(estimate(-source, reference).offset, -0.99)
        with self.assertRaises(ValueError):
            estimate(reference, np.zeros_like(source))

    def test_leakage_is_not_a_gain_reference(self):
        from voice_focus import calibrate, evidence

        levels = np.tile(np.array([-25.0, -38.0, -42.0, -90.0])[:, None], (1, 100))
        levels[:, :20] = -80
        probs = (levels > -60).astype(float)
        cal = calibrate(levels, probs, online=True)
        risk, _ = evidence(levels, probs, cal, [(0, 1, np.full(100, 0.78))])
        self.assertGreater(risk[1, 50], 0.6)
        self.assertEqual(risk[0, 50], 0)

    @unittest.skipUnless(find_spec("soundfile"), "Se necesita soundfile")
    def test_streaming_mic_masks_match_in_memory_for_unequal_tracks(self):
        import tempfile
        from pathlib import Path

        import soundfile as sf

        import voice_focus as focus

        rng = np.random.default_rng(316)
        with tempfile.TemporaryDirectory() as root, patch.object(focus, "Speech") as speech:
            speech.return_value.step.return_value = np.array([.9,.9])
            paths = {key: Path(root) / (key + ".flac") for key in "AB"}
            for key, length in zip(paths, (155037, 98231)):
                sf.write(paths[key], rng.normal(0, .03, length), focus.RATE)
            audio = [sf.read(p, dtype="float32")[0] for p in paths.values()]
            protected = {"A": [(1, 1.3)]}
            expected, masks = focus._analyze_windows(
                audio, list(paths), [0,1], None, {}, False, protected, lambda _: None)
            with patch.object(sf, "read", side_effect=AssertionError("full file")):
                report, actual = focus.analyze(paths, list(paths), None, embeddings=False,
                                               protected=protected)
            self.assertEqual(report, expected)
            for key in paths:
                for name, field in masks[key].items():
                    np.testing.assert_array_equal(actual[key][name], field)
            self.assertTrue(actual["A"]["active"][32:40].all())
            with sf.SoundFile(paths["B"]) as stream:
                x=focus.SpeechWindows("B", stream)
                np.testing.assert_array_equal(x[-512:],audio[1][-512:])
                np.testing.assert_array_equal(x[:961],audio[1][:961])

    def test_windows_checked_at_once_land_where_they_belong(self):
        import time

        from voice_focus import HOP, _verify

        blocks = 48 * 150 + 7
        prob = np.where(np.arange(blocks) // 48 % 5 == 3, 0.1, 0.9).astype("float32")
        wav = np.repeat(np.arange(1, blocks + 1, dtype="float32"), HOP)
        wav[48 * HOP * 10:48 * HOP * 12] = 0
        lock, running, most = threading.Lock(), 0, 0

        def encode(clip):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            time.sleep(0.001 * (int(clip[0]) % 3))    # terminan en otro orden
            with lock:
                running -= 1
            return np.array([clip.mean() / blocks, clip[0] / blocks])

        marks, profiles = [], [np.array([1.0, 0.0]), np.array([0.0, 1.0]), None]
        with patch("hardware.cpu_threads", return_value=6):
            cosine, rival = _verify(wav, prob, profiles, 0, encode, marks.append)
        self.assertEqual(marks, sorted(marks))
        self.assertGreater(most, 1)
        self.assertLessEqual(most, 4)
        for a in range(0, blocks, 48):
            b = min(blocks, a + 48)
            clip = wav[max(0, a - 9) * HOP:(b + 9) * HOP]
            heard = (prob[a:b] > 0.3).sum() >= 4 and clip.any()
            self.assertAlmostEqual(cosine[a], clip.mean() / blocks if heard else 0, places=5)
            self.assertAlmostEqual(rival[b - 1], clip[0] / blocks if heard else 0, places=5)

    def test_overlapping_reply_inside_rival_embedding_window(self):
        from voice_focus import decide, independent_reply

        n = 48
        level = np.full(n, -32.0)
        prob, risk, sim = np.ones((3, n))
        overlap = np.ones(n, dtype=bool)
        for region in (slice(3, 5), slice(13, 21), slice(30, 34), slice(39, 45)):
            level[region], risk[region], sim[region] = -17, 0.07, 0.05
        sim[30:34] = 0.9
        overlap[39:45] = False
        active, _ = decide(level, prob, risk, sim, prob * 0.11, prob * 0.74, (-62, -18), True)
        self.assertFalse(active.any())
        rescued = independent_reply(level, prob, risk, sim, -18, overlap)
        np.testing.assert_array_equal(np.flatnonzero(rescued), np.arange(13, 21))
        self.assertFalse(independent_reply(level, prob, risk * 0, sim, -18, overlap).any())

    def test_manual_enrollment_wins_over_stronger_voice(self):
        from voice_focus import HOP, enroll

        x = np.repeat([0.2, 0.8], HOP * 100)
        prob = np.ones(200)
        zero = np.zeros(200)
        vector, ranges = enroll(x, zero, prob, zero, lambda wav: wav.mean(), [0.0, 2.0])
        self.assertAlmostEqual(vector, 0.2)
        self.assertEqual(ranges, [[0.0, 2.0]])
        with self.assertRaises(ValueError):
            enroll(x, zero, zero, zero, lambda wav: wav.mean(), [0.0, 2.0])

    def test_keep_real_overlap_remove_only_secondary_word(self):
        from voice_focus import clean_words

        words = [dict(start=0.2, end=0.4, word="Sí"), dict(start=1, end=1.2, word="¡Sí!")]
        tracks = {k: (words, [dict(end=1.3)]) for k in "AB"}
        masks = {k: dict(risk=np.zeros(50), active=np.ones(50, bool)) for k in tracks}
        masks["B"]["risk"][25:] = 0.9
        masks["B"]["active"][25:] = False
        clean, audit = clean_words(tracks, masks)
        self.assertEqual([len(clean[k][0]) for k in "AB"], [2, 1])
        self.assertEqual(clean["B"][1][0]["word_indices"], [0])
        figure = [dict(start=0.2, end=0.4, word="2"), dict(start=0.4, end=0.6, word=".400", glued=True), dict(start=0.6, end=0.8, word="euros")]
        clean, _ = clean_words({"A": (figure, [dict(end=1.3)])}, masks)
        self.assertEqual(clean["A"][1][0]["text"], "2.400 euros")
        self.assertEqual(audit[0]["primary_track"], "A")
