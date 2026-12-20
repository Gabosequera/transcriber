"""Linked imports, stream selection and playback against real local files."""

import io
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import media_sequence as sequence
import medios


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
class SequenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b = self.root / "Mic A.wav", self.root / "Mic B.wav"
        for number, path in enumerate((self.a, self.b), 1):
            with wave.open(str(path), "wb") as file:
                file.setparams((1, 2, 8000, 0, "NONE", ""))
                file.writeframes(bytes([0, number]) * 8000 * number)

    def test_additive_and_batch_import_keep_streams_and_prior_revision(self):
        first = sequence.collect([self.a])
        first[0].update(label="Locutor", solo=True)
        old_path, old = sequence.publish(first, self.root, "Secuencia")
        rows = sequence.collect([self.a, self.b], sequence.tracks(old))
        self.assertEqual([r["label"] for r in rows], ["Locutor", "Mic B"])
        self.assertTrue(rows[0]["solo"])
        self.assertEqual(len(sequence.read(old_path)["tracks"]), 1)
        path, info = sequence.publish(rows, self.root, "Secuencia")
        self.assertNotEqual(path, old_path)
        self.assertEqual(sequence.audio_refs(path), [(str(self.a), 0), (str(self.b), 0)])
        self.assertEqual([p["idx"] for p in info["pistas"]], [0, 1])
        self.assertEqual(info["duracion"], 2)
        self.assertNotEqual(medios.fingerprint(path), medios.fingerprint(old_path))
        with self.assertRaisesRegex(ValueError, "ya están"):
            sequence.collect([self.a], rows)
        with self.assertRaises(ValueError):
            sequence.collect([self.a], rows, "video")

    def test_selection_and_empty_tracks_do_not_change_media_identity(self):
        rows = sequence.collect([self.a, self.b])
        path, info = sequence.publish(rows, self.root, "Secuencia", empty=["video"])
        doc = sequence.read(path)
        doc["tracks"][0].update(voice=False, mute=True, label="A")
        doc["empty"].append("audio")
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(medios.fingerprint(path), info["sequence_fp"])
        self.assertEqual(len(medios.inspeccionar(path)["pistas"]), 2)
        doc["camera"] = 4
        path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cámara"):
            sequence.read(path)

    def test_short_solo_plays_silence_until_end(self):
        path, info = sequence.publish(sequence.collect([self.a, self.b]), self.root, "Secuencia")
        for start in (0.5, 1.5):
            raw = subprocess.check_output(
                medios.comando_mezcla(path, [0], start), **medios.flags_subprocess()
            )
            with wave.open(io.BytesIO(raw), "rb") as f:
                data = f.readframes(16000)
            self.assertEqual(len(data), int((info["duracion"] - start) * 16000))
            self.assertEqual(data[-1000:], bytes(1000))
        out = self.root / "extracted.flac"
        medios.extraer_pista(path, info["pistas"][1], out, mono=True, sample_rate=8000)
        self.assertEqual(medios.inspeccionar(out)["duracion"], 2)

    def test_add_picture_and_sound_from_same_file_independently(self):
        cam = self.root / "Cámara.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=blue:size=64x48:duration=1",
                "-i",
                str(self.a),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-map",
                "1:a",
                "-c:v",
                "ffv1",
                "-c:a",
                "copy",
                str(cam),
            ],
            check=True,
            **medios.flags_subprocess(),
        )
        rows = sequence.collect([cam], kind="video")
        self.assertEqual([r["kind"] for r in rows], ["video"])
        rows = sequence.collect([cam], rows, kind="audio")
        path, info = sequence.publish(rows, self.root, "Secuencia")
        self.assertGreater(medios.frame_preview(path, 0.2, info).getpixel((2, 2))[2], 200)
        self.assertEqual(sequence.audio_refs(path), [(str(cam), 0), (str(cam), 1)])
        cmd = sequence.export_inputs(info, 0, 1)
        self.assertEqual(cmd.count("-i"), 1)
        self.assertEqual(cmd[-6:], ["-map", "0:v:0", "-map", "0:a:0", "-map", "0:a:1"])
