import importlib.util
import tempfile
import threading
import unittest
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

import speech_windows as speech


class SpeechWindowTests(unittest.TestCase):
    def test_regions_join_pauses_and_pad_across_boundaries(self):
        scores = [0.0] * 5 + [0.6] * 3 + [0.0] * 62 + [0.55] + [0.0] * 90 + [0.7]
        length = len(scores) * speech.FRAME - 32
        self.assertEqual(
            speech.regions(scores, length),
            [(0, 71 * 512 + 6400), (161 * 512 - 6400, length)],
        )
        self.assertEqual(speech.regions([0.1] * 4, 2048), [])

    @unittest.skipUnless(importlib.util.find_spec("faster_whisper"), "faster-whisper")
    def test_real_silero_matches_whole_track_including_recurrent_state(self):
        from faster_whisper.vad import get_vad_model

        model = get_vad_model()
        rng = np.random.default_rng(1)
        for size in (512 * 64, 512 * 64 + 200, 512 * 65 - 1):
            audio = rng.normal(0, 0.05, size=size).astype(np.float32)
            baseline = model(np.pad(audio, (0, 512 - size % 512)))
            with patch.object(speech, "VAD_WINDOW", 512 * 16):
                streamed = list(speech.probabilities(audio, model.session, None, None))
            np.testing.assert_allclose(streamed, baseline.reshape(-1), atol=1e-5)

    def test_continuous_track_uses_quietest_boundary_and_preserves_samples(self):
        rate = speech.RATE
        data = np.ones(381 * rate, dtype=np.float32)
        data[172 * rate : 173 * rate] = 0
        batches = list(speech.batches(data, [(0, len(data))]))
        self.assertGreater(len(batches), 2)
        self.assertTrue(172 * rate < batches[0][0]["end"] < 173 * rate)
        for group in batches:
            self.assertLessEqual(
                sum(p["end"] - p["start"] for p in group), speech.SPEECH_LIMIT
            )
        pieces = [part for group in batches for part in group]
        self.assertEqual(pieces[0]["start"], 0)
        self.assertEqual(pieces[-1]["end"], len(data))
        for a, b in pairwise(pieces):
            self.assertEqual(a["end"], b["start"])

    @unittest.skipUnless(importlib.util.find_spec("faster_whisper"), "faster-whisper")
    def test_multiple_batches_restore_word_and_segment_clocks(self):
        rate = speech.RATE
        calls = []

        def run(audio, **kwargs):
            calls.append((len(audio), kwargs["language"]))
            words = [SimpleNamespace(start=0.2, end=0.6)]
            return [SimpleNamespace(words=words, id=1)], SimpleNamespace(
                language="es", language_probability=0.98
            )

        model = SimpleNamespace(transcribe=run)
        chunks = [
            {"start": rate, "end": 2 * rate},
            {"start": 3 * rate, "end": 4 * rate},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.wav"
            sf.write(path, np.full(4 * rate, 0.1), rate)
            with (
                patch.object(speech, "MIN_LONG", 1),
                patch.object(speech, "SPEECH_LIMIT", rate),
                patch.object(
                    speech,
                    "regions",
                    return_value=[(p["start"], p["end"]) for p in chunks],
                ),
            ):
                segments, info = speech.transcribe_long(model, path, None, None, None)
                output = list(segments)
        self.assertEqual(calls, [(rate, None), (rate, "es")])
        self.assertEqual(info.duration, 4)
        self.assertEqual(
            [(s.id, s.start, s.end) for s in output], [(1, 1.2, 1.6), (2, 3.2, 3.6)]
        )
        self.assertEqual(output[-1].words[0].start, 3.2)

    def test_long_flac_slices_and_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sesion.flac"
            signal = np.arange(2000, dtype=np.int16)
            sf.write(path, signal, speech.RATE)
            with patch.object(speech, "MIN_LONG", 1), speech.samples(path) as wav:
                self.assertEqual(len(wav), 2000)
                np.testing.assert_array_equal(wav[820:837] * 32768, signal[820:837])
                np.testing.assert_array_equal(wav[:30] * 32768, signal[:30])
                cancel = threading.Event()
                cancel.set()
                with self.assertRaises(InterruptedError):
                    next(speech.probabilities(wav, None, cancel, None))
            self.assertTrue(wav.reader.closed)
            self.assertIsNone(speech.large_mono(path))
