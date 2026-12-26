"""Los medios inventados del ensayo: lo que dice `verdad.json` es lo que se oye y se ve."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import episode_media as media
except ImportError:
    np = None

RATE = 16000


def ready():
    if np is None or not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return False
    try:
        return bool(media.voices())
    except RuntimeError:
        return False


def read(command):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *map(str, command), "-"], check=True,
                          stdout=subprocess.PIPE, timeout=60).stdout


def lag(reference, clip):
    """(segundos, claridad) del punto de `reference` donde mejor encaja `clip`."""
    size = len(reference) + len(clip)
    cross = np.fft.rfft(reference, size) * np.fft.rfft(clip, size).conj()
    curve = np.abs(np.fft.irfft(cross / (np.abs(cross) + np.abs(cross).mean() * 0.05), size))[:len(reference)]
    peak = int(curve.argmax())
    return peak / RATE, float(curve[peak] / np.sqrt(np.mean(curve ** 2)))


@unittest.skipUnless(ready(), "necesita macOS con voces en español, FFmpeg y soundfile")
class EpisodeMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name).resolve()
        cls.truth = media.build(cls.folder, quick=True)
        cls.files = {kind: [r for r in cls.truth["archivos"] if r["tipo"] == kind]
                     for kind in ("micro", "camara", "ajeno")}
        cls.mics = {r["voz"]: sf.read(r["ruta"], dtype="float32")[0] for r in cls.files["micro"]}

    def peak(self, voice, a, b):
        return 20 * np.log10(np.abs(self.mics[voice][round(a * 48000):round(b * 48000)]).max())

    def test_files_last_what_they_say_and_are_reused(self):
        truth = self.truth
        self.assertTrue(60 <= truth["duracion"] <= 90, truth["duracion"])
        self.assertEqual([len(self.files[k]) for k in ("micro", "camara", "ajeno")], [2, 3, 1])
        for row in self.files["micro"]:
            info = sf.info(row["ruta"])
            self.assertEqual((info.samplerate, info.subtype, info.channels), (48000, "PCM_24", 1))
            self.assertAlmostEqual(info.duration, truth["duracion"], places=3)
        for row in self.files["camara"] + self.files["ajeno"]:
            for stream in ("v:0", "a:0"):
                seconds = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries",
                                                   "stream=duration", "-of", "csv=p=0", row["ruta"]], text=True)
                self.assertAlmostEqual(float(seconds), row["duracion"], places=2)
        first, one, two = self.files["camara"]
        self.assertLess(first["offset"], 0)
        self.assertAlmostEqual(one["offset"] + one["duracion"] * one["escala"], two["offset"], places=4)
        before = {p: p.stat().st_mtime_ns for p in self.folder.iterdir()}
        self.assertEqual(media.build(self.folder, quick=True), truth)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.folder.iterdir()}, before)

    def test_offsets_are_heard_and_the_stranger_matches_nothing(self):
        scene = resample_poly(sum(self.mics.values()), 1, 3)
        for row in self.files["camara"] + self.files["ajeno"]:
            sound = np.frombuffer(read(["-i", row["ruta"], "-ac", 1, "-ar", RATE, "-f", "f32le"]), "<f4")
            for part in (0.25, 0.7):
                start = part * row["duracion"]
                found, clear = lag(scene, sound[round(start * RATE):round((start + 3) * RATE)])
                with self.subTest(file=Path(row["ruta"]).name, start=start):
                    if row["tipo"] == "ajeno":
                        self.assertLess(clear, 12)
                    else:
                        self.assertGreater(clear, 20)
                        self.assertAlmostEqual(found, row["offset"] + start * row["escala"], delta=0.002)

    def test_noted_pauses_are_silent_in_both_microphones(self):
        kinds = {p["tipo"] for p in self.truth["pausas"]}
        self.assertEqual(kinds, set(media.WHY))
        for pause in self.truth["pausas"]:
            knock = pause.get("golpe")
            # La voz que se cuela tarda en llegar y en apagarse.
            quiet = [(pause["ini"] + 0.07, knock["ini"]), (knock["fin"], pause["fin"])] if knock else [
                (pause["ini"] + 0.07, pause["fin"])]
            for voice in "AB":
                with self.subTest(pause=pause["tipo"], micro=voice):
                    self.assertLess(max(self.peak(voice, a, b) for a, b in quiet if b > a), -48)
                    if knock:
                        self.assertGreater(self.peak(voice, knock["ini"], knock["fin"]), -35)
        for line in self.truth["frases"] + self.truth["risas"]:
            self.assertGreater(self.peak(line["voz"], line["ini"], line["fin"]), -20)
        # Y no hay ningún otro silencio largo sin anotar.
        window = 4800
        levels = np.maximum(*(np.abs(m[:len(m) // window * window]).reshape(-1, window).max(1)
                              for m in self.mics.values()))
        edges = np.flatnonzero(np.diff(np.concatenate(([0], levels < 10 ** (-48 / 20), [0]))))
        for a, b in edges.reshape(-1, 2) / 10:
            if b - a >= 0.7:
                self.assertTrue(any(p["ini"] - 0.1 <= a and b <= p["fin"] + 0.1 for p in self.truth["pausas"]), (a, b))
        self.assertGreaterEqual(len(self.truth["pisadas"]), 2)

    def test_each_camera_moves_with_its_own_voice(self):
        for row in self.files["camara"]:
            frames = np.frombuffer(read(["-i", row["ruta"], "-vf", "scale=64:36", "-pix_fmt", "gray", "-f", "rawvideo"]),
                                   np.uint8).reshape(-1, 64 * 36).astype(np.int16)
            moved = np.abs(np.diff(frames, axis=0)).mean(1)
            times = row["offset"] + (np.arange(len(moved)) + 1) / 25 * row["escala"]
            solo = {}
            for voice in "AB":
                inside, other = (np.any([(f["ini"] + pad <= times) & (times <= f["fin"] - pad)
                                         for f in self.truth["frases"] + self.truth["risas"] if (f["voz"] == voice) == own],
                                        axis=0) for own, pad in ((True, 0.2), (False, -0.4)))
                solo[voice] = moved[inside & ~other].mean()
            quiet = next(v for v in "AB" if v != row["voz"])
            self.assertGreater(solo[row["voz"]], 4 * solo[quiet], (row["ruta"], solo))


if __name__ == "__main__":
    unittest.main()
