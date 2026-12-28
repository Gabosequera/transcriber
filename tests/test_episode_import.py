"""A whole recording at once: microphones, cameras that start apart, a split take and a stranger."""

import json
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

import editorial_layers
import media_sequence as sequence
import medios
import project_store
from editorial_io import explain

try:
    import numpy as np

    from voice_sync import RATE, align_added, align_episode, own_voices
except ImportError:
    np = None

START, STOP = 5, 47  # Seconds of the shared scene that the microphones record.


def scene(rng, seconds):
    """Two people taking turns, each with their own syllables and pauses."""
    count = RATE * seconds
    people = np.zeros((2, count))
    t, who = 0, 0
    while t < count:
        length = int(rng.uniform(1.5, 4) * RATE)
        end = min(count, t + length)
        syllables = np.repeat(rng.uniform(0.05, 1, length // 1600 + 1), 1600)[: end - t]
        people[who, t:end] = rng.standard_normal(end - t) * syllables * 3500
        t, who = end + int(rng.uniform(0.1, 0.5) * RATE), 1 - who
    return people


def delayed(sound, milliseconds):
    n = round(RATE * milliseconds / 1000)
    return np.concatenate([np.zeros(n), sound[: len(sound) - n]])


@unittest.skipUnless(np is not None and shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg and scipy")
class EpisodeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.media = Path(tmp.name).resolve()
        cls.rng = rng = np.random.default_rng(58)
        a, b = scene(rng, 52)
        hiss = lambda level: rng.standard_normal(len(a)) * level
        cls.host = a + 0.2 * delayed(b, 4) + hiss(8)
        cls.guest = b + 0.2 * delayed(a, 4) + hiss(8)
        room = np.exp(-np.arange(1600) / 260) * rng.standard_normal(1600)
        room[0] = 3
        cls.room = np.convolve(0.4 * a + 0.3 * b, room)[: len(a)] / 3 + hiss(90)
        cls.mic_a = cls.sound("Micro 1", cls.host, START, STOP)
        cls.mic_b = cls.sound("Micro 2", cls.guest, START, STOP)
        cls.wide = cls.movie("Plano", "green", cls.room, 3.5, 49)
        cls.parts = [cls.movie("Toma 1", "red", cls.room, 6, 26), cls.movie("Toma 2", "blue", cls.room, 26.02, 50)]
        cls.stranger = cls.movie("Ajeno", "white", scene(rng, 20).sum(0), 0, 20)

    @classmethod
    def sound(cls, name, data, start, stop, folder=None):
        path = (folder or cls.media) / (name + ".wav")
        with wave.open(str(path), "wb") as file:
            file.setparams((1, 2, RATE, 0, "NONE", ""))
            samples = np.clip(data[round(start * RATE) : round(stop * RATE)], -32000, 32000)
            file.writeframes(samples.astype("<i2").tobytes())
        return path

    @classmethod
    def movie(cls, name, color, data, start, stop):
        """A camera. Without data, one that recorded no sound."""
        path = cls.media / (name + ".mov")
        guide = [] if data is None else ["-i", str(cls.sound("." + name, data, start, stop)), "-c:a", "pcm_s16le"]
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"color={color}:size=64x48:rate=25:duration={stop - start}", *guide, "-c:v", "mpeg4", str(path)],
                       check=True, **medios.flags_subprocess())
        return path

    def folder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()


class CollectTests(EpisodeCase):
    def test_camera_sound_is_a_guide_next_to_loose_recordings(self):
        rows = sequence.collect([self.wide, self.mic_a, self.mic_b])
        self.assertEqual([(r["kind"], r["label"]) for r in rows],
                         [("video", "Plano"), ("audio", "Micro 1"), ("audio", "Micro 2")])
        self.assertTrue(all(r["voice"] and r["focus"] for r in rows[1:]))
        self.assertNotIn("focus", sequence.collect([self.wide, self.mic_a])[1])
        self.assertEqual([r["kind"] for r in sequence.collect([self.wide], sequence.collect([self.mic_a]))],
                         ["audio", "video"])

    def test_recordings_with_the_same_name_are_told_apart(self):
        """Two recorders number their files alike, and the name of the track is the name of the person."""
        root, files = self.folder(), []
        for place in ("Ana/SD", "Luis/SD", "Luis/Copia"):
            (root / place).mkdir(parents=True)
            files.append(self.sound("ZOOM0001", self.host, 0, 3, root / place))
        named = lambda rows: [r["label"] for r in rows if r["kind"] == "audio"]
        first = sequence.collect(files[:1])
        self.assertEqual(named(first), ["ZOOM0001"])
        self.assertEqual(named(sequence.collect(files[:2])), ["ZOOM0001 · Ana", "ZOOM0001 · Luis"])
        self.assertEqual(named(sequence.collect(files[1:])), ["ZOOM0001 · SD", "ZOOM0001 · Copia"])
        self.assertEqual(named(sequence.collect(files)), [f"ZOOM0001 · {i}" for i in (1, 2, 3)])
        self.assertEqual(named(sequence.collect(files[1:2], first)), ["ZOOM0001", "ZOOM0001 · Luis"])
        first[0]["label"] = "Ana"  # Somebody already named it.
        self.assertEqual(named(sequence.collect(files[1:2], first)), ["Ana", "ZOOM0001"])

    def test_without_loose_recordings_nothing_changes(self):
        rows = sequence.collect([self.wide, self.parts[0]])
        self.assertEqual([(r["kind"], r.get("voice")) for r in rows],
                         [("video", None), ("audio", True), ("video", None), ("audio", False)])
        both = sequence.collect([self.wide, self.mic_a, self.mic_b], guides=False)
        self.assertEqual([(r["kind"], r.get("focus")) for r in both],
                         [("video", None), ("audio", None), ("audio", True), ("audio", True)])

    def test_microphones_added_as_audio_are_compared_too(self):
        first = sequence.collect([self.mic_a], kind="audio", guides=False)
        pair = sequence.collect([self.mic_b], first, "audio", guides=False)
        self.assertEqual([r.get("focus") for r in pair], [True, True])
        # The sound of a camera that was asked for is not one more microphone.
        self.assertEqual([(r["voice"], r.get("focus")) for r in sequence.collect([self.wide], first, "audio", guides=False)],
                         [(True, None), (False, None)])

    def test_later_microphones_leave_earlier_tracks_alone(self):
        rows = sequence.collect([self.mic_a, self.mic_b], sequence.collect([self.wide]))
        self.assertEqual([r["label"] for r in rows if r["kind"] == "audio"], ["Plano", "Micro 1", "Micro 2"])
        self.assertNotIn("focus", rows[1])
        self.assertEqual([r["label"] for r in sequence.without_guides(rows)], ["Plano", "Micro 1", "Micro 2"])
        first = sequence.collect([self.mic_a])
        first[0]["focus"] = False  # The only choice that a single microphone allows.
        pair = sequence.collect([self.mic_b], first)
        self.assertEqual([r["focus"] for r in pair], [True, True])
        pair[0]["focus"] = False
        third = self.sound("Micro 3", self.room, START, STOP, self.folder())
        self.assertEqual([r["focus"] for r in sequence.collect([third], pair)], [False, True, True])

    def test_the_sound_of_a_placed_camera_starts_with_its_picture(self):
        rows = sequence.collect([self.wide], kind="video")
        sequence.retime(rows[0], -3.25, 1.0001)
        added = sequence.collect([self.wide], rows, "audio", guides=False)[1]
        self.assertEqual((added["kind"], sequence.timing(added)), ("audio", (-3.25, 1.0001)))

    def test_the_cover_of_an_audio_file_is_not_a_camera(self):
        path = self.folder() / "Micro.flac"
        cover = path.with_name("cover.png")
        for command in (["-f", "lavfi", "-i", "color=red:size=64x64", "-frames:v", "1", str(cover)],
                        ["-i", str(self.mic_a), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy",
                         "-disposition:v", "attached_pic", str(path)]):
            subprocess.run(["ffmpeg", "-v", "error", *command], check=True, **medios.flags_subprocess())
        self.assertIsNotNone(medios.inspeccionar(path)["video"])
        self.assertEqual([r["kind"] for r in sequence.collect([path, self.wide])], ["audio", "video"])
        self.assertTrue(sequence.collect([path], sequence.collect([self.mic_b]), "audio", guides=False)[1]["voice"])

    def test_a_folder_brings_notes_and_unreadable_files(self):
        root = self.folder()
        broken, notes, ghost = root / "Rota.mov", root / "notas.txt", root / "._Plano.mov"
        broken.write_bytes(b"0" * 4000)
        notes.write_text("Preguntas\n" * 40)
        ghost.write_bytes(b"0" * 100)
        media, ignored = sequence.sift([ghost, self.mic_a, notes, broken])
        self.assertEqual((media, ignored), ([self.mic_a, broken], [ghost, notes]))
        rejected = []
        rows = sequence.collect(media, rejected=rejected)
        self.assertEqual([r["label"] for r in rows], ["Micro 1"])
        self.assertEqual([(r["path"], r["label"]) for r in rejected], [(str(broken), "Rota")])
        self.assertIn("No se puede leer", rejected[0]["reason"])
        with self.assertRaises(RuntimeError):
            sequence.collect(media)


class AlignTests(EpisodeCase):
    def align(self, *files, **options):
        rows, report = sequence.collect(files), []
        before = json.dumps(rows)
        aligned, outsiders = align_episode(sequence.without_guides(rows), report=report, **options)
        self.assertEqual(json.dumps(rows), before)
        return {r["label"]: r for r in aligned}, {o["label"]: o["reason"] for o in outsiders}, {
            r["label"]: r for r in report}

    def test_cameras_follow_microphones_that_do_not_move(self):
        rows, outsiders, report = self.align(self.wide, *self.parts, self.stranger, self.mic_a, self.mic_b)
        for mic in ("Micro 1", "Micro 2"):
            self.assertEqual(sequence.timing(rows[mic]), (0, 1))
        for camera, start in (("Plano", -1.5), ("Toma 1", 1), ("Toma 2", 21.02)):
            self.assertAlmostEqual(sequence.timing(rows[camera])[0], start, delta=0.006)
        self.assertEqual(list(outsiders), ["Ajeno"])
        self.assertNotIn("Ajeno", rows)
        self.assertEqual({k: r["status"] for k, r in report.items()},
                         {"Micro 1": "reference", "Micro 2": "same", "Plano": "ok", "Toma 1": "ok",
                          "Toma 2": "ok", "Ajeno": "failed"})

    def test_another_recorder_is_placed_without_changing_its_speed(self):
        late = self.sound("Tarde", self.guest, START + 2.4, STOP + 1, self.folder())
        rows, _, report = self.align(self.mic_a, late, self.wide)
        self.assertAlmostEqual(sequence.timing(rows["Tarde"])[0], 2.4, delta=0.01)
        self.assertEqual(sequence.timing(rows["Tarde"])[1], 1)
        self.assertEqual(sequence.timing(rows["Micro 1"]), (0, 1))
        self.assertEqual(report["Tarde"]["status"], "moved")
        self.assertAlmostEqual(sequence.timing(rows["Plano"])[0], -1.5, delta=0.006)

    def test_a_faint_leak_is_enough_to_place_a_recorder(self):
        rng = np.random.default_rng(12)
        a, b = scene(rng, 50)
        root, hiss = self.folder(), lambda: rng.standard_normal(RATE * 50) * 4
        first = self.sound("Uno", a + 0.04 * delayed(b, 5) + hiss(), 0, 45, root)
        second = self.sound("Dos", b + 0.04 * delayed(a, 5) + hiss(), 3.1, 50, root)
        rows, _, report = self.align(first, second)
        self.assertEqual(report["Dos"]["status"], "moved")
        self.assertAlmostEqual(sequence.timing(rows["Dos"])[0], 3.1, delta=0.01)

    def test_a_microphone_that_cannot_be_compared_is_noted_and_kept(self):
        root = self.folder()
        apart = self.sound("Aislado", scene(self.rng, 30)[0], 0, 30, root)
        mute = self.sound("Mudo", np.zeros(RATE * 42), 0, 42, root)
        rows, outsiders, report = self.align(mute, self.mic_a, apart, self.wide)
        self.assertEqual({report[k]["status"] for k in ("Mudo", "Aislado")}, {"silent", "unplaced"})
        self.assertEqual({sequence.timing(rows[k]) for k in ("Mudo", "Micro 1", "Aislado")}, {(0, 1)})
        self.assertTrue(report["Aislado"]["reason"] and report["Mudo"]["reason"])
        self.assertEqual(outsiders, {})
        self.assertAlmostEqual(sequence.timing(rows["Plano"])[0], -1.5, delta=0.006)

    def test_the_microphone_that_starts_first_is_at_zero(self):
        late = self.sound("Tarde", self.host, START + 9, STOP, self.folder())
        rows, _, report = self.align(late, self.mic_b, self.wide)
        clocks = {label: sequence.timing(row)[0] for label, row in rows.items()}
        self.assertEqual(clocks["Micro 2"], 0)
        self.assertAlmostEqual(clocks["Tarde"], 9, delta=0.01)
        self.assertAlmostEqual(clocks["Plano"], -1.5, delta=0.01)
        self.assertEqual({k: r["offset"] for k, r in report.items()}, clocks)

    def test_a_camera_places_the_parts_of_a_split_recording(self):
        root = self.folder()
        for size in (21, 20):  # Equal parts look like two microphones that started together.
            parts = [self.sound(f"{size} {name}{n}", data, START + n * size, START + (n + 1) * size, root)
                     for name, data in (("A", self.host), ("B", self.guest)) for n in (0, 1)]
            rows, _, report = self.align(*parts, self.wide)
            with self.subTest(size=size):
                clocks = [sequence.timing(row) for row in rows.values()][:4]
                self.assertEqual([scale for _, scale in clocks], [1] * 4)
                self.assertEqual(clocks[0][0], clocks[2][0])
                self.assertEqual(clocks[1][0], clocks[3][0])
                self.assertAlmostEqual(clocks[1][0], size, delta=0.01)
                self.assertEqual({r["status"] for r in report.values()}, {"reference", "same", "moved", "ok"})
                self.assertAlmostEqual(sequence.timing(rows["Plano"])[0], -1.5, delta=0.01)
        rows, _, report = self.align(*parts)
        self.assertEqual({k: r["status"] for k, r in report.items()},
                         {"20 A0": "reference", "20 A1": "unplaced", "20 B0": "same", "20 B1": "unplaced"})

    def test_a_camera_follows_the_microphones_placed_by_hand(self):
        root = self.folder()
        parts = [self.sound(f"{name}{n}", data, START + n * 21, START + (n + 1) * 21, root)
                 for name, data in (("A", self.host), ("B", self.guest)) for n in (0, 1)]
        rows = sequence.collect([*parts, *self.parts])  # The second file of the camera only hears the second parts.
        for row in rows:
            if row["label"] in ("A1", "B1"):
                sequence.retime(row, 21.0, 1.0)
        report = []
        clocks = {r["label"]: sequence.timing(r)[0] for r in align_episode(rows, report=report)[0]}
        self.assertEqual((clocks["A1"], clocks["B1"]), (21, 21))
        self.assertEqual({r["status"] for r in report if r["label"] in ("A1", "B1")}, {"kept"})
        self.assertAlmostEqual(clocks["Toma 2"], 21.02, delta=0.01)

    def test_a_microphone_that_stops_before_the_others_is_told(self):
        """Somebody who only listens, or leaves with the rest, still has the noise of the room."""
        after = lambda t, sound, level: np.where(np.arange(len(sound)) < t * RATE, sound,
                                                 self.rng.standard_normal(len(sound)) * level)
        for name, sounds, expected in (("sin batería", (self.host, after(28, self.guest, 0.5)), {"1": 24}),
                                       ("sin señal", (after(28, self.host, 0), self.guest), {"0": 24}),
                                       ("callado", (self.host, after(28, self.guest, 8)), {}),
                                       ("los dos", (after(28, self.host, 0), after(30, self.guest, 0)), {})):
            with self.subTest(name), mock.patch("voice_sync.GONE", 10):
                root = self.folder()
                report = self.align(*(self.sound(str(i), data, START, STOP, root) for i, data in enumerate(sounds)))[2]
                found = {label: entry["stops"] for label, entry in report.items() if "stops" in entry}
                self.assertEqual(found.keys(), expected.keys())
                for label, at in expected.items():
                    self.assertAlmostEqual(found[label], at, delta=1.1)

    def test_the_mix_of_the_recorder_is_not_another_voice(self):
        root = self.folder()
        mix = self.sound("Mezcla", 0.6 * self.host + 0.45 * self.guest, START, STOP, root)
        rows, outsiders, report = self.align(mix, self.mic_a, self.mic_b, self.wide)
        self.assertEqual(outsiders, {"Mezcla": "Es la mezcla de Micro 1 y Micro 2, que ya están por separado."})
        self.assertEqual(report["Mezcla"]["status"], "mix")
        self.assertEqual(set(rows), {"Micro 1", "Micro 2", "Plano"})
        # Chosen by hand, or with something that no other track has, it stays.
        self.assertIn("Mezcla", self.align(mix, self.mic_a, self.mic_b, keep={str(mix)})[0])
        # It also stays when it is the only one marked as a voice.
        rows = sequence.collect([self.mic_a, self.mic_b, mix])
        for row in rows[:2]:
            row["voice"] = False
        self.assertEqual(len(align_episode(rows)[0]), 3)
        # A compressor changes the volume all the time and a codec leaves some noise.
        both = 0.6 * self.host + 0.45 * self.guest
        both *= 1 + 0.4 * np.sin(np.arange(len(both)) / RATE * 5)
        squeezed = self.sound("Comprimida", both + self.rng.standard_normal(len(both)) * 0.02 * both.std(),
                              START, STOP, root)
        self.assertEqual(list(self.align(self.mic_a, self.mic_b, squeezed)[1]), ["Comprimida"])
        third = scene(np.random.default_rng(3), 52)[0]
        more = self.sound("Con otra voz", 0.6 * self.host + 0.45 * self.guest + 0.3 * third, START, STOP, root)
        rows, outsiders, _ = self.align(more, self.mic_a, self.mic_b)
        self.assertEqual((set(rows), outsiders), ({"Con otra voz", "Micro 1", "Micro 2"}, {}))

    def test_a_processed_mix_is_pointed_out_and_stays(self):
        root, sound = self.folder(), scene(np.random.default_rng(7), 52).sum(0)
        turn = (np.arange(len(sound)) // (RATE * 7)) % 4
        people = [sound * (turn == n) for n in range(4)]
        # The three that listen hear the voice at once, later than its own microphone.
        mics = [people[n] + 0.06 * delayed(sound - people[n], 5) + self.rng.standard_normal(len(sound)) * 8 for n in range(4)]
        paths = [self.sound(f"Voz {n}", data, START, STOP, root) for n, data in enumerate(mics, 1)]
        limited = lambda sound: np.tanh(sound / 6000) * 6000
        mix = self.sound("Mezcla", limited(sum(mics)), START, STOP, root)
        rows, outsiders, report = self.align(mix, *paths)
        self.assertEqual((len(rows), outsiders), (5, {}))
        self.assertEqual({k: [p["label"] for p in e["parts"]] for k, e in report.items() if "parts" in e},
                         {"Mezcla": ["Voz 1", "Voz 2", "Voz 3", "Voz 4"]})
        self.assertNotIn("parts", self.align(mix, *paths, keep={str(mix)})[2]["Mezcla"])
        # The same with one microphone. Two that only hear each other are never pointed out.
        copy = self.sound("Copia", limited(1.5 * self.host), START, STOP, root)
        report = self.align(self.mic_a, self.mic_b, copy, self.wide)[2]
        self.assertEqual({k: e["parts"] for k, e in report.items() if "parts" in e},
                         {"Copia": [{"path": str(self.mic_a), "label": "Micro 1"}]})

    def test_the_mix_is_pointed_out_and_not_a_microphone_that_dominates_it(self):
        a, b = scene(np.random.default_rng(3), 52)
        for quiet, leak in ((0.5, 0.06), (0.3, 0.2)):
            root, a_ = self.folder(), a * quiet
            mics = [x + leak * delayed(y, 5) + self.rng.standard_normal(len(a)) * 8 for x, y in ((a_, b), (b, a_))]
            # A limiter looks ahead, so the mix is late and the loud microphone is almost the same.
            mix = self.sound("LR", delayed(np.tanh(sum(mics) / 6000) * 6000, 5), START, STOP, root)
            paths = [self.sound(f"Tr{n}", data, START, STOP, root) for n, data in enumerate(mics, 1)]
            for order in ([mix, *paths], [*paths, mix]):
                with self.subTest(quiet=quiet, first=order[0].stem):
                    rows, outsiders, report = self.align(*order)
                    self.assertEqual((len(rows), outsiders), (3, {}))
                    self.assertEqual({k: [p["label"] for p in e["parts"]] for k, e in report.items() if "parts" in e},
                                     {"LR": ["Tr1", "Tr2"]})

    def test_a_microphone_explained_by_changing_gains_is_not_a_mix(self):
        # Without air between them, each one is the other at another level. Only a mix has always the same.
        a, b = scene(np.random.default_rng(21), 52)
        for hiss in (40, 4):  # With less noise they explain each other even better.
            with self.subTest(hiss=hiss):
                root = self.folder()
                pair = [self.sound(name, data + self.rng.standard_normal(len(a)) * hiss, START, STOP, root)
                        for name, data in (("Uno", a + 0.1 * b), ("Dos", b + 0.1 * a))]
                rows, outsiders, report = self.align(*pair)
                self.assertEqual((len(rows), outsiders, sum("parts" in e for e in report.values())), (2, {}, 0))

    def test_no_camera_fits(self):
        rows, outsiders, _ = self.align(self.stranger, self.mic_a)
        self.assertEqual((list(rows), list(outsiders)), (["Micro 1"], ["Ajeno"]))
        silent = self.movie("Sin sonido", "gray", None, 0, 4)
        rows, outsiders, _ = self.align(silent, self.mic_a, self.wide)
        self.assertEqual((sorted(rows), list(outsiders)), (["Micro 1", "Plano"], ["Sin sonido"]))
        self.assertIn("No grabó audio", outsiders["Sin sonido"])

    def test_without_microphones_a_camera_leads(self):
        rows, outsiders, report = self.align(*self.parts, self.wide, self.stranger)
        self.assertEqual(report["Plano"]["status"], "reference")
        self.assertEqual(list(outsiders), ["Ajeno"])
        self.assertAlmostEqual(sequence.timing(rows["Toma 2"])[0], 22.52, delta=0.006)
        placed = sequence.lead_voice(list(sequence.collect([self.wide, self.parts[0]])), str(self.parts[0]), 0)
        self.assertEqual([r["voice"] for r in placed if r["kind"] == "audio"], [False, True])

    def test_a_voice_unmarked_after_comparing_stays_so_when_another_camera_arrives(self):
        rows = [dict(kind=kind, path=path, stream=i, label=path) for path, kind, i in (
            ("obs", "video", 0), ("obs", "audio", 0), ("obs", "audio", 1), ("c", "video", 0), ("c", "audio", 0))]
        voices = lambda rows: [r["voice"] for r in rows if r["kind"] == "audio"]
        rows[1]["voice"] = True
        self.assertEqual(voices(sequence.lead_voice(rows, "obs", 0, 1)), [True, True, False])
        rows[2]["voice"] = False
        self.assertEqual(voices(sequence.lead_voice(rows, "obs", 0, 1)), [True, False, False])
        rows[1]["voice"] = False  # Without any, the camera speaks again.
        self.assertEqual(voices(sequence.lead_voice(rows, "c", 0)), [False, False, True])

    def test_an_added_microphone_that_shares_no_sound_starts_with_its_twin(self):
        twin = self.sound("Gemelo", scene(self.rng, 42)[0], 0, STOP - START, self.folder())
        rows = sequence.collect([self.mic_a, twin])
        sequence.retime(rows[0], 9.0, 1.0)
        report = []
        rows, lost = align_added(rows, {str(twin)}, {str(self.mic_a)}, report=report)
        self.assertEqual((sequence.timing(rows[1]), report[-1]["status"], lost), ((9, 1), "same", [str(twin)]))

    def test_a_microphone_with_a_drift_is_still_where_the_app_placed_it(self):
        """Colocado por el centro de la toma, su principio no coincide. Eso no es estar fuera de su sitio."""
        a, b = scene(np.random.default_rng(7), 160)
        root, clock = self.folder(), np.arange(round(159 * RATE)) * 1.0009
        mic = self.sound("Uno", a + 0.2 * b, 0, 160, root)
        slow = self.sound("Lento", np.interp(clock, np.arange(len(b)), b + 0.2 * a), 0, 159, root)
        rows, _, report = self.align(mic, slow)
        self.assertEqual(report["Lento"]["status"], "moved")
        self.assertAlmostEqual(report["Lento"]["drift"], 0.143, delta=0.01)
        camera = sequence.collect([self.sound("Otro", a + b, 30, 150, root)])
        both, rows, found = {str(mic), str(slow)}, [*rows.values(), *camera], []
        align_added(rows, {camera[0]["path"]}, both, report=found)
        self.assertEqual([e["label"] for e in found], ["Otro"])
        sequence.retime(rows[1], 0.0, 1.0)  # Transcrito donde cayó, sí le falta la mitad de lo que se separa.
        align_added(rows, {camera[0]["path"]}, both, report=found)
        entry = next(e for e in found if e["path"] == str(slow))
        self.assertEqual((entry["status"], entry["at"], entry["beside"]), ("mismatch", 0.0, {"path": str(mic), "at": 0.0}))
        self.assertAlmostEqual(entry["offset"], 0.0715, delta=0.01)
        self.assertAlmostEqual(entry["drift"], 0.143, delta=0.01)

    def test_cancelling_stops_the_comparison(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            align_episode(sequence.collect([self.mic_a, self.wide]), cancel=cancel)


class ImportTests(EpisodeCase):
    """The controller with a real project and real media. Only the widgets are stand-ins."""

    def setUp(self):
        import sequence_ui

        self.ui = sequence_ui
        for name in ("filedialog", "messagebox"):
            patch = mock.patch.object(sequence_ui, name, mock.Mock(**{
                f"{call}.side_effect": AssertionError("diálogo") for call in
                ("askopenfilename", "askopenfilenames", "showwarning", "showerror", "askyesno")}))
            patch.start()
            self.addCleanup(patch.stop)
        self.w = w = mock.MagicMock()
        w.events, w.cancel = queue.Queue(), threading.Event()
        w.info = w.result = w.trims = w.plan = w.projects.current = None
        w.montage.doc = w.codex.review.pending = w.editor.reg = w.editor.loop = w.layers.store = None
        w.montage.mode, w.layers.lane_order = "source", []
        w.editor.view, w.editor.t_play = [0.0, 10.0], 0.0
        w.editor.timeline_view.yview.return_value = (0.0, 1.0)
        w.mics.options.side_effect = lambda i: {"focus": i in w.mics.enabled, "sample": None, "protected": []}
        w.mics.enabled, w.mics.embeddings = set(), True
        w._background.side_effect = self.background
        w.projects.new.side_effect = self.new
        self.sources = sequence_ui.Sources(w)
        self.done = []
        self.sources.on_ready = self.done.append

    def new(self):
        project = project_store.Project(self.folder())
        project.create()
        self.addCleanup(project.release)
        self.w.projects.current = project
        return True

    def background(self, work, label):
        try:
            work()
        except Exception as error:
            self.w.events.put({"tipo": "ui_error", "error": str(error)})

    def drain(self):
        """Deliver the result as the window does, and return what the import said."""
        w, logs = self.w, []
        while not w.events.empty():
            event = w.events.get()
            if event["tipo"] == "log":
                logs.append(event["message"])
            elif event["tipo"] == "ui_error":
                self.sources.loading = False
                return event["error"]
            else:
                self.assertEqual(event["tipo"], "media_ready")
                w.info = info = event["info"]
                self.sources.pending = event["state"]
                w.track_widgets = [{"idx": p["idx"], "selected": mock.Mock(), "label": mock.Mock()}
                                   for p in info["pistas"]]
                for t, p in zip(w.track_widgets, info["pistas"]):
                    t["label"].get.return_value = p["titulo"]
                w.editor._pista_ui = [{"_mute": False, "_solo": False} for _ in info["pistas"]]
                w.mics.enabled = set()
                w.layers.store = editorial_layers.LayerStore(
                    Path(info["path"]).parent / "editorial", editorial_layers.media_context(info, info["sequence_fp"]))
                w.layers.store.visible = lambda: []
                self.sources.finish()
        return logs

    def test_a_folder_with_things_asks_only_for_another_folder(self):
        import project_ui
        import voice_ui

        busy, projects = self.folder(), self.w.projects
        (busy / "notas.txt").touch()
        projects.fresh.side_effect = lambda: project_ui.Projects.fresh(projects)
        with mock.patch.object(project_ui, "messagebox") as box, mock.patch.object(voice_ui, "filedialog") as dialog:
            projects.choose.side_effect = [str(busy), str(self.folder())]
            self.sources.add([str(self.mic_a)])  # Lo elegido con «＋ Importar» sigue ahí.
            self.assertEqual(self.drain(), [])
            self.assertEqual([p["titulo"] for p in self.w.info["pistas"]], ["Micro 1"])
            projects.choose.side_effect = [str(busy), str(self.folder())]  # Y con «Crear copia sincronizada…».
            dialog.askopenfilenames.return_value, dialog.asksaveasfilename.return_value = [str(self.mic_a)], ""
            mics = voice_ui.Microphones(self.w)
            mics.win = mics.message = mock.Mock()
            mics.sync()
            dialog.asksaveasfilename.assert_called_once()
            projects.choose.side_effect = [str(busy), ""]
            self.assertIsNone(projects.fresh())
        self.assertEqual(box.showerror.call_count, 3)
        self.assertIn("carpeta vacía", box.showerror.call_args.args[1])
        self.assertEqual([path.name for path in busy.iterdir()], ["notas.txt"])

    def test_one_selection_reaches_a_synced_episode(self):
        root = self.folder()
        broken = root / "Rota.mov"
        broken.write_bytes(b"0" * 4000)
        (root / ".oculto.wav").write_bytes(b"")
        files = [self.stranger, self.wide, broken, *self.parts, self.mic_a, root / ".oculto.wav", self.mic_b]
        self.assertTrue(self.sources.import_episode(map(str, files)))
        logs = self.drain()
        info, state = self.w.info, self.done[0]
        self.assertEqual(state["operation"], "episode")
        self.assertEqual([p["titulo"] for p in info["pistas"]], ["Micro 1", "Micro 2"])
        self.assertEqual([[p["label"] for p in v["parts"]] for v in info["videos"]], [["Plano"], ["Toma 1", "Toma 2"]])
        self.assertEqual((info["duracion"], info["sequence"]["program"]), (STOP - START, STOP - START))
        self.assertEqual({o["label"] for o in state["outsiders"]}, {"Ajeno", "Rota"})
        self.assertTrue(all(set(o) == {"path", "label", "reason"} and o["reason"] for o in state["outsiders"]))
        self.assertEqual(state["ignored"], [".oculto.wav"])
        self.assertTrue(any(".oculto.wav" in text for text in logs))
        self.assertEqual([len(c["files"]) for c in state["cameras"]], [1, 2])
        self.assertEqual([v["label"] for v in state["voices"]], ["Micro 1", "Micro 2"])
        json.dumps(state)
        self.assertEqual(self.w.mics.enabled, {0, 1})
        self.assertEqual(sequence.read(info["path"])["program"], STOP - START)
        self.w.timing.loaded.assert_called_once_with({})
        self.assertIsNone(self.sources.cameras.win)

        from cameras_ui import describe

        entries = {e["title"]: e for e in describe(info, state)}
        self.assertEqual(set(entries), {"V1   Plano", "V2   Toma 1  +  Toma 2", "Ajeno", "Rota"})
        self.assertIn("a mano", entries["Ajeno"]["lines"][1])
        self.assertNotIn("a mano", entries["Rota"]["lines"][1])

    def test_a_video_with_one_person_in_each_track_gives_all_their_voices(self):
        """OBS or a camera with two microphones. A mix already has everybody, and two microphones of one camera too.
        The one that the camera has inside only repeats them from afar, unless somebody has no other."""
        a, b = scene(self.rng, 30)
        hiss = lambda level=8: self.rng.standard_normal(len(a)) * level
        music = np.sin(np.arange(len(a)) * 0.2) * 900
        game = hiss(900)
        room = lambda one, two: one * a + two * b + 0.4 * delayed(a + b, self.rng.integers(5, 40)) + hiss(60)
        walls = np.exp(-np.arange(1600) / 260) * self.rng.standard_normal(1600)
        afar = lambda sound: 0.03 * np.convolve(delayed(sound, 6), walls)[: len(a)] + hiss(20)
        lapels = (a + 0.12 * delayed(b, 4) + hiss(), b + 0.12 * delayed(a, 4) + hiss())
        c = np.where(np.arange(len(a)) > 26 * RATE, a + b, 0)  # Somebody without a microphone speaks at the end.
        others = [sound * (c == 0) + 0.2 * delayed(c, 5) for sound in lapels]

        class Speech:  # These people only make noise, so any sound that is not steady counts as speech.
            def __init__(self, count):
                pass

            def step(self, frame):
                return np.maximum(0, frame.std(axis=1) > 0.005) * (abs(frame).max(axis=1) > 2 * frame.std(axis=1))

        cases = {"por persona": ((a + hiss(), b + hiss()), "VV"), "mezcla antes": ((a + b, a, b), "V=="),
                 "mezcla con un juego": ((a + b + game, a, b + game), "V=="), "juego": ((a + hiss(), b + game), "VV"),
                 "mezcla después": ((a + hiss(), b + hiss(), a + b), "VV="), "micro y mezcla": ((a, a + b), "=V"),
                 "música": ((a + hiss(), b + hiss(), music), "VV+"), "cámara": ((room(0.5, 0.4), room(0.4, 0.5)), "V="),
                 "solapas": (lapels, "VV"), "solapas y cámara": ((*lapels, afar(a + b)), "VV="),
                 "solapa y cámara": ((a + hiss(), afar(a)), "V="), "alguien sin micro": ((*others, afar(a + b)), "VV+"),
                 "cámara delante": ((3 * afar(a + b), *lapels), "V++"),  # The clear ones are never taken for the echo.
                 "cables que se cuelan": ((a + 0.03 * b + hiss(2), b + 0.03 * a + hiss(2)), "VV"),
                 "pista de seguridad": ((a + hiss(), 0.08 * a + hiss(2)), "V="),
                 "seguridad delante": ((0.08 * a + hiss(2), a + hiss()), "V="),
                 "dos veces": ((a + hiss(), a + hiss()), "V="), "sin conectar": ((a + hiss(), hiss(2)), "V+")}
        for name, (sounds, expected) in cases.items():
            with self.subTest(name), mock.patch("voice_focus.Speech", Speech):
                root = self.folder()
                inputs = [x for i, data in enumerate(sounds) for x in ("-i", str(self.sound(str(i), data, 0, 30, root)))]
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=25:duration=30",
                                *inputs, *(x for i in range(len(sounds) + 1) for x in ("-map", str(i))), "-c:v", "mpeg4",
                                "-c:a", "pcm_s16le", str(root / "Episodio.mkv")], check=True, **medios.flags_subprocess())
                self.w.info = self.w.projects.current = None
                self.assertTrue(self.sources.import_episode([str(root / "Episodio.mkv")]))
                self.drain()
                rows = [r for r in sequence.read(self.w.info["path"])["tracks"] if r["kind"] == "audio"]
                self.assertEqual("".join("V" if r["voice"] else "=" if r.get("repeats") else "+" for r in rows), expected)
                self.assertEqual([bool(r.get("focus")) for r in rows], [r["voice"] and expected.count("V") > 1 for r in rows])

    def test_without_room_to_compare_the_tracks_it_is_told(self):
        """A full disk is not a track that cannot be read. Going on would transcribe only one person, and say nothing."""
        real = subprocess.Popen

        def failing(text):
            script = f"import sys; sys.stderr.write({text!r}); sys.exit(1)"
            return mock.patch.multiple(subprocess, Popen=lambda _args, **k: real([sys.executable, "-c", script], **k))

        two = {"pistas": [{"delta": 0}, {"delta": 0}]}
        with mock.patch("medios.inspeccionar", return_value=two):
            with failing("Error writing trailer: No space left on device"), self.assertRaises(OSError) as full:
                own_voices(self.wide, 0)
            self.assertEqual(explain(full.exception), "No queda espacio en el disco.")
            with failing("Decoder not found"):
                self.assertEqual(own_voices(self.wide, 0), ([0], []))

    def test_the_other_tracks_of_an_imported_video_are_heard_where_they_are(self):
        """Importing marks only the first one. What somebody marked, compared or moved stays."""
        a, b = scene(self.rng, 30)
        root = self.folder()
        sounds = [self.sound(name, data, 0, 30, root) for name, data in (("0", a), ("1", b), ("2", a + b))]
        inputs = [x for sound in sounds for x in ("-i", str(sound))]
        for name, maps in (("Charla", (1, 2)), ("Mezcla", (3, 1, 2)), ("Muda", (1,))):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=25:duration=30", *inputs,
                            "-map", "0", *(x for i in maps for x in ("-map", str(i))), "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                            str(root / f"{name}.mkv")], check=True, **medios.flags_subprocess())

        class Speech:  # These people only make noise.
            def __init__(self, count):
                pass

            def step(self, frame):
                return (frame.std(axis=1) > 0.005).astype(float)

        class Box:
            def __init__(self, on):
                self.on = on

            def get(self):
                return self.on

            select, deselect = (lambda self: setattr(self, "on", True)), (lambda self: setattr(self, "on", False))

        def boxes(*marked):
            for i, t in enumerate(self.w.track_widgets):
                t["selected"] = Box(i in marked)

        def voices():
            rows = [r for r in sequence.read(self.w.info["path"])["tracks"] if r["kind"] == "audio"]
            return "".join("V" if r["voice"] else "=" if r.get("repeats") else "-" for r in rows)

        for name, expected in (("Charla", "VV"), ("Mezcla", "V==")):
            with self.subTest(name), mock.patch("voice_focus.Speech", Speech):
                self.w.info = self.w.projects.current = None
                self.new()
                self.sources.add([str(root / f"{name}.mkv")])
                self.drain()
                rows, path = self.w.info["sequence"]["tracks"], self.w.info["path"]
                self.assertEqual([r["voice"] for r in rows if r["kind"] == "audio"], [True] + [False] * (len(expected) - 1))
                for row in rows:
                    sequence.retime(row, 4.5, 1.0)  # Somebody moved it.
                boxes(1)
                self.assertIsNone(self.sources.unheard())  # Another choice.
                boxes(0)
                lead = self.sources.unheard()
                self.assertEqual(lead["stream"], 0)
                self.sources.heard(lead, *self.sources.hear(lead))
                self.assertEqual((voices(), self.w.info["path"]), (expected, path))
                self.assertEqual({sequence.timing(r) for r in self.w.info["sequence"]["tracks"]}, {(4.5, 1.0)})
                self.assertEqual(self.w.mics.enabled, {0, 1} if name == "Charla" else set())
                boxes(0)
                self.assertIsNone(self.sources.unheard())  # Unmarking one of them afterwards is a choice too.
        self.w.info = self.w.projects.current = None
        self.new()
        self.sources.add([str(root / "Muda.mkv")])
        self.drain()
        boxes(0)
        self.assertIsNone(self.sources.unheard())  # Nothing to compare it with.

    def test_cameras_imported_first_stop_being_voices(self):
        self.new()
        self.sources.add([str(self.wide)])
        self.drain()
        first = Path(self.w.info["path"])
        self.assertEqual([p["titulo"] for p in self.w.info["pistas"]], ["Plano"])
        saved = first.read_bytes()
        self.assertTrue(self.sources.import_episode([self.mic_a, self.mic_b]))
        self.drain()
        self.assertEqual([p["titulo"] for p in self.w.info["pistas"]], ["Micro 1", "Micro 2"])
        self.assertAlmostEqual(self.w.info["videos"][0]["offset"], -1.5, delta=0.006)
        self.assertNotEqual(first, Path(self.w.info["path"]))
        self.assertEqual(first.read_bytes(), saved)
        # The same button on tracks that are already here only syncs them again.
        self.assertTrue(self.sources.import_episode())
        self.drain()
        self.assertEqual(len(self.w.info["sequence"]["tracks"]), 3)
        self.assertEqual(len(self.done), 3)

    def test_syncing_again_moves_the_camera_and_not_the_microphones(self):
        self.sources.import_episode([self.mic_a, self.mic_b, self.wide])
        self.drain()
        rows = self.sources.snapshot()
        sequence.retime(next(r for r in rows if r["kind"] == "video"), 4.0, 1.0)
        self.sources.add([], rows=rows, operation="move")
        self.drain()
        self.assertEqual(self.w.info["videos"][0]["offset"], 4)
        self.sources.add([], rows=self.sources.snapshot(), operation="sync")
        self.drain()
        clocks = {r["label"]: sequence.timing(r) for r in self.w.info["sequence"]["tracks"]}
        self.assertEqual((clocks["Micro 1"], clocks["Micro 2"]), ((0, 1), (0, 1)))
        self.assertAlmostEqual(clocks["Plano"][0], -1.5, delta=0.006)
        self.assertEqual(self.w.info["duracion"], STOP - START)

    def test_marks_and_zones_go_along_when_an_earlier_microphone_arrives(self):
        late = self.sound("Tarde", self.host, START + 9, STOP, self.folder())
        self.sources.import_episode([late, self.wide])
        self.drain()
        w = self.w
        mark = {"id": "m0001", "tipo": "punto", "t": 11.0, "decision": None}
        zone = editorial_layers.new_layer(w.layers.store.master, "Proteger")
        zone["items"] = [editorial_layers.new_item(11, 15)]
        w.layers.store.save(zone)
        w.editor.reg, w.editor.t_play, w.editor.loop = mock.Mock(marcas=[mark]), 12.0, (11.0, 13.0)
        self.assertTrue(self.sources.import_episode([self.mic_b]))
        self.drain()
        path = Path(w.info["path"])
        lead = next(p["offset"] for p in w.info["pistas"] if p["titulo"] == "Tarde")
        self.assertAlmostEqual(lead, 9, delta=0.01)
        saved = json.loads((path.parent / "Secuencia.marcas.json").read_text())["marcas"]
        self.assertAlmostEqual(saved[0]["t"], 11 + lead, delta=0.001)
        part = next(iter(w.layers.store.layers.values()))["items"][0]["ranges"][0]
        self.assertAlmostEqual(part["t_ini"], 11 + lead, delta=0.001)
        self.assertAlmostEqual(w.editor._set_playhead.call_args.args[0], 12 + lead, delta=0.001)
        self.assertAlmostEqual(w.editor._set_loop.call_args.args[1], 13 + lead, delta=0.001)
        self.assertEqual((mark["t"], zone["items"][0]["ranges"][0]["t_ini"]), (11, 11))

    def test_an_earlier_microphone_put_first_before_syncing_also_takes_the_marks_along(self):
        late = self.sound("Tarde", self.host, START + 9, STOP, self.folder())
        self.sources.import_episode([late, self.wide])
        self.drain()
        w = self.w
        self.sources.add([str(self.mic_b)], "audio")
        self.drain()
        rows = self.sources.snapshot()
        rows.sort(key=lambda row: row["path"] != str(self.mic_b))
        self.sources.add([], rows=rows, operation="order")
        self.drain()
        self.assertEqual([sequence.timing(r)[0] for r in rows if r["kind"] == "audio"][:2], [0, 0])
        w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 11.0, "decision": None}])
        w.flow.arrived = {str(self.mic_b): "Micro 2"}
        self.assertTrue(self.sources.import_episode())
        self.drain()
        self.assertAlmostEqual({p["titulo"]: p["offset"] for p in w.info["pistas"]}["Tarde"], 9, delta=0.01)
        saved = json.loads((Path(w.info["path"]).parent / "Secuencia.marcas.json").read_text())["marcas"]
        self.assertAlmostEqual(saved[0]["t"], 20, delta=0.01)

    def test_only_cameras_keep_the_sound_of_one(self):
        self.sources.import_episode([*self.parts, self.wide])
        self.drain()
        rows = self.w.info["sequence"]["tracks"]
        self.assertEqual({r["label"] for r in rows if r.get("voice")}, {"Plano"})
        self.assertAlmostEqual(self.w.info["duracion"], 45.5, delta=0.05)
        self.assertEqual(len(self.w.info["videos"]), 2)

    def test_next_to_a_transcribed_camera_another_one_is_only_a_picture(self):
        self.sources.import_episode([self.wide])
        self.drain()
        self.transcribe("Plano")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.add([str(self.parts[0])])
            self.drain()
        self.assertEqual([p["titulo"] for p in self.w.info["pistas"]], ["Plano"])
        self.assertEqual([v["label"] for v in self.w.info["videos"]], ["Plano", "Toma 1"])

    def test_microphones_that_reach_a_transcribed_camera_may_take_its_place(self):
        from cameras_ui import _explain, heard

        w, false = self.w, "el de cámara solo ha servido para sincronizar"
        self.sources.import_episode([self.wide])
        self.drain()
        self.transcribe("Plano")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.add([str(self.mic_a), str(self.mic_b)])
            self.assertIsInstance(self.drain(), list)
            self.assertEqual(heard(w.info), ["Plano"])  # Its words are still here, and removing the microphones keeps them.
            said = _explain(self.done[-1], heard(w.info))
            self.assertIn("El sonido de Plano es voz del episodio.", said)
            self.assertNotIn(false, said)
            w.info["sequence"]["tracks"][1]["locked"] = True
            self.sources.cameras.only_microphones()
            self.assertIn("Desbloquea", w.editor.status.call_args.args[0])
            w.info["sequence"]["tracks"][1]["locked"] = False
            self.transcribe("Plano")
            self.sources.cameras.only_microphones()
            self.assertIsInstance(self.drain(), list)
        self.assertEqual([p["titulo"] for p in w.info["pistas"]], ["Micro 1", "Micro 2"])
        self.assertEqual([v["label"] for v in w.info["videos"]], ["Plano"])
        self.assertEqual(heard(w.info), [])
        self.assertIn(false, _explain({"operation": "cameras"}, heard(w.info)))

    def test_cancel_and_failure_leave_the_session_as_it_was(self):
        self.new()
        self.sources.add([str(self.mic_a)])
        self.drain()
        before, sessions = self.w.info, self.w.projects.current.root / "Sequences"
        count = len(list(sessions.iterdir()))
        self.w.cancel.set()
        self.sources.import_episode([self.mic_b, self.wide])
        self.assertIn("cancelada", self.drain())
        self.w.cancel.clear()
        with mock.patch("voice_sync.align_episode", side_effect=ValueError("fallo")):
            self.sources.import_episode([self.mic_b])
        self.assertEqual(self.drain(), "fallo")
        self.assertIs(self.w.info, before)
        self.assertEqual((len(self.done), len(list(sessions.iterdir()))), (1, count))
        notes = self.folder() / "notas.txt"
        notes.write_text("Preguntas\n" * 40)
        self.w.info = None
        self.sources.import_episode([notes])
        self.assertIn("Ningún archivo", self.drain())

    def test_locked_or_transcribed_tracks_are_not_moved(self):
        self.new()
        self.sources.add([str(self.mic_a)])
        self.drain()
        self.w.info["sequence"]["tracks"][0]["locked"] = True
        self.assertFalse(self.sources.import_episode([self.wide]))
        self.w.info["sequence"]["tracks"][0]["locked"] = False
        self.w.result = {"master": "x"}
        self.assertFalse(self.sources.import_episode([self.mic_a]))
        with mock.patch.object(self.sources, "add") as add:
            self.sources.import_episode([self.mic_a, self.wide])
        add.assert_called_once_with([self.wide], operation="cameras")

    def transcribe(self, *stems):
        """A transcription of these microphones, as short as the import needs."""
        info = self.w.info
        indices = [i for i, p in enumerate(info["pistas"]) if p["titulo"] in stems]
        store = self.w.layers.store
        for i in indices:
            tid = chr(65 + i)
            store.master["tracks"][tid] = {"track_id": tid, "stream_index": i, "label": info["pistas"][i]["titulo"],
                                           "words": [], "utterances": [], "laughter": [], "arousal": []}
        self.w.result = {"master": "x"}

    def test_a_transcribed_episode_looks_for_the_place_of_everything_new(self):
        root = self.folder()
        late = self.sound("Tarde", self.guest, START + 2.4, STOP, root)
        other = self.sound("Tarde 2", self.host, START + 2.4, STOP, root)
        self.sources.import_episode([self.mic_a])
        self.drain()
        self.transcribe("Micro 1")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.add([str(late), str(other), str(self.wide), str(self.stranger)])
            self.drain()
            clocks = {r["label"]: sequence.timing(r) for r in self.w.info["sequence"]["tracks"]}
            self.assertEqual(set(clocks), {"Micro 1", "Tarde", "Tarde 2", "Plano"})
            self.assertEqual((clocks["Micro 1"], clocks["Tarde"][1]), ((0, 1), 1))
            self.assertEqual(clocks["Tarde"], clocks["Tarde 2"])  # One recorder starts both at once.
            self.assertAlmostEqual(clocks["Tarde"][0], 2.4, delta=0.01)
            self.assertAlmostEqual(clocks["Plano"][0], -1.5, delta=0.006)
            status = {e["label"]: e["status"] for e in self.done[-1]["sync"]}
            self.assertEqual(status, {"Tarde": "moved", "Tarde 2": "moved", "Plano": "ok", "Ajeno": "failed"})
            # A voice that shares no sound is still wanted, and whoever imports it must know.
            apart = self.sound("Aislado", scene(self.rng, 30)[0], 0, 30, self.folder())
            self.transcribe("Micro 1")
            self.sources.add([str(apart)], "audio")
            self.drain()
        lost = [(e["label"], e["role"], e["offset"]) for e in self.done[-1]["sync"] if e["status"] == "unplaced"]
        self.assertEqual(lost, [("Aislado", "mic", 0.0)])
        self.assertIn("Aislado", [p["titulo"] for p in self.w.info["pistas"]])

    def reopen(self):
        """What the window reads from the session that has just been published."""
        w, folder = self.w, Path(self.w.info["path"]).parent / "editorial"
        master = json.loads((folder / "Secuencia.editorial.master.json").read_text())
        w.layers.store, w.result = editorial_layers.LayerStore(folder, master), {"master": "x"}
        trims = folder / "views/trims.json"
        w.trims = json.loads(trims.read_text()) if trims.is_file() else None
        w.editor.reg = mock.Mock(marcas=json.loads((folder.parent / "Secuencia.marcas.json").read_text())["marcas"])
        return {"words": [x["t_ini"] for x in master["tracks"]["A"]["words"]], "program": w.info["sequence"]["program"],
                "cuts": [(c["t_ini"], c["t_fin"]) for c in w.trims["cuts"]], "mark": w.editor.reg.marcas[0]["t"],
                "places": {r["label"]: sequence.timing(r)[0] for r in w.info["sequence"]["tracks"]}}

    def test_a_microphone_that_started_before_a_transcribed_episode_gets_room(self):
        import editorial_trims

        w, folder = self.w, self.folder()
        late = self.sound("Tarde", self.host, START + 9, STOP, folder)
        first = self.sound("Antes", self.guest, START, STOP - 10, folder)  # También acaba antes que los demás.
        self.sources.import_episode([late, self.wide])
        self.drain()
        self.transcribe("Tarde")
        w.codex.carried.return_value = None
        w.layers.store.master["tracks"]["A"]["words"] = [
            {"word_id": "A-0", "track_id": "A", "text": "hola", "t_ini": 3.25, "t_fin": 3.75}]
        w.layers.store.master.update(conversation={}, project={"name": "x"})
        w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
        editorial_trims.add_cut(w.trims, 0, 1.4)
        w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 5.0, "decision": None}])
        plano = next(sequence.timing(r)[0] for r in self.sources.snapshot() if r["label"] == "Plano")
        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            self.sources.import_episode([first])
            self.assertIsInstance(self.drain(), list)
            state, there = self.done[-1], self.reopen()
            lead = state["lead"]
            self.assertAlmostEqual(lead, 9, delta=0.01)
            self.assertEqual((state["early"], state["speech_moved"], state["reused"]), ("Antes", False, True))
            self.assertTrue(0 <= there["places"]["Antes"] < 0.001)
            self.assertAlmostEqual(there["places"]["Plano"], plano + lead, places=5)
            self.assertEqual(there["places"]["Tarde"], lead)
            self.assertAlmostEqual(there["program"], STOP - START - 9 + lead, places=5)
            self.assertEqual((there["words"], there["cuts"], there["mark"]),
                             ([3.25 + lead], [(lead, round(1.4 + lead, 3))], 5 + lead))
            self.assertAlmostEqual(next(e["offset"] for e in state["sync"] if e["label"] == "Antes"), 0, delta=0.001)

            # Una marca en lo que acaba de aparecer no cabe al deshacer, y no se pierde sin decirlo.
            way = dict(operation="undo", program=state["before_program"], lead=-lead)
            w.editor.reg.marcas.append({"id": "m0002", "tipo": "punto", "t": 2.0, "decision": None})
            self.sources.add([], rows=state["before"], **way)
            self.assertIn("9,0 s más tarde", self.drain())
            w.editor.reg.marcas.pop()
            self.sources.add([], rows=state["before"], **way)
            self.assertIsInstance(self.drain(), list)
            back = self.reopen()
            self.assertEqual({k: back[k] for k in ("words", "program", "cuts", "mark")},
                             {"words": [3.25], "program": STOP - START - 9, "cuts": [(0, 1.4)], "mark": 5})
            self.assertEqual(back["places"], {"Tarde": 0, "Plano": plano})

    def test_without_the_voice_that_started_earlier_the_decisions_follow_the_rest(self):
        import editorial_trims

        w, late = self.w, self.sound("Tarde", self.host, START + 9, STOP, self.folder())

        def place(*marks, cuts=()):
            w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
            for span in cuts:
                editorial_trims.add_cut(w.trims, *span)
            w.editor.reg = mock.Mock(marcas=[{"id": f"m{n:04d}", "tipo": "punto", "t": t, "decision": None}
                                             for n, t in enumerate(marks, 1)])

        def saved():
            folder = Path(w.info["path"]).parent
            marks, trims = folder / "Secuencia.marcas.json", folder / "editorial/views/trims.json"
            return ([round(m["t"], 1) for m in json.loads(marks.read_text())["marcas"]],
                    [(round(c["t_ini"], 1), round(c["t_fin"], 1)) for c in json.loads(trims.read_text())["cuts"]])

        with mock.patch.object(self.sources, "restore"):
            self.sources.import_episode([self.mic_b, late])
            self.drain()
            rows = [r for r in self.sources.snapshot() if r["label"] != "Micro 2"]
            place(12.0, cuts=[(0, 1.4), (8, 11), (20, 22)])
            self.sources.add([], rows=rows)
            self.drain()
            place(3.0, 12.0, cuts=[(0, 1.4), (8, 11), (20, 22)])
            self.sources.import_episode()
            self.assertIn("Sin la voz que empezaba antes, el episodio empieza 9,0 s más tarde. Quita antes las marcas",
                          self.drain())
            w.editor.reg.marcas.pop(0)
            self.sources.import_episode()
            self.assertIsInstance(self.drain(), list)
            self.assertEqual(sequence.timing(self.sources.snapshot()[0])[0], 0)
            self.assertEqual(saved(), ([3], [(0, 2), (11, 13)]))  # The first cut was in the part that is gone.

    def test_removing_what_was_just_added_brings_a_transcribed_episode_back(self):
        import editorial_trims

        w, folder = self.w, self.folder()
        late = self.sound("Tarde", self.host, START + 9, STOP, folder)
        apart = self.sound("Aislado", scene(np.random.default_rng(31), 30)[0], 0, 30, folder)
        self.sources.import_episode([late, self.wide])
        self.drain()
        before = {r["label"]: sequence.timing(r)[0] for r in self.sources.snapshot()}
        self.transcribe("Tarde")
        w.codex.carried.return_value = None
        w.layers.store.master["tracks"]["A"]["words"] = [
            {"word_id": "A-0", "track_id": "A", "text": "hola", "t_ini": 3.25, "t_fin": 3.75}]
        w.layers.store.master.update(conversation={}, project={"name": "x"})
        w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
        editorial_trims.add_cut(w.trims, 0, 1.4)
        w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 5.0, "decision": None}])
        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            self.sources.import_episode([self.mic_b, apart])  # Started 9 s earlier.
            self.assertIsInstance(self.drain(), list)
            self.reopen()
            w.flow.adrift = {str(apart): "Aislado"}
            w.editor.reg.marcas.append({"id": "m0002", "tipo": "punto", "t": 2.0, "decision": None})
            rows = [r for r in self.sources.snapshot() if r["label"] != "Micro 2"]
            self.sources.add([], rows=rows)
            self.assertIn("Sin la voz que empezaba antes, el episodio empieza 9,0 s más tarde. Quita antes", self.drain())
            w.editor.reg.marcas.pop()
            editorial_trims.add_cut(w.trims, 1, 3)  # In the part that is going away.
            self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Micro 2"])
            self.assertIsInstance(self.drain(), list)
            back = self.reopen()
        self.assertEqual(back["places"], {**before, "Aislado": 0})
        self.assertEqual({k: back[k] for k in ("words", "program", "cuts", "mark")},
                         {"words": [3.25], "program": STOP - START - 9, "cuts": [(0, 1.4)], "mark": 5})
        self.assertFalse(self.done[-1]["speech_moved"])

    def test_the_voice_of_a_camera_holds_the_start_when_an_added_microphone_goes(self):
        import editorial_trims

        w, folder, length = self.w, self.folder(), STOP - START - 6
        alone = self.movie("Sola", "green", self.room, START, START + length)
        same, late, early = (self.sound(name, data, START + at, START + length, folder) for name, data, at in (
            ("Igual", self.host, 0), ("Tarde", self.guest, 4), ("Antes", self.host, -4)))
        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            for files, gone, ahead in (((same, late), "Igual", None), ((early, late), "Antes", -4.0)):
                with self.subTest(gone):
                    w.info = w.result = w.layers.store = w.trims = None
                    self.sources.import_episode([alone])
                    self.assertIsInstance(self.drain(), list)
                    self.transcribe("Sola")
                    w.codex.carried.return_value = None
                    w.layers.store.master.update(conversation={}, project={"name": "x"})
                    w.layers.store.master["tracks"]["A"]["words"] = [
                        {"word_id": f"A{t}", "text": "a", "t_ini": t, "t_fin": t + 0.4} for t in (1.0, 3.0, 9.0)]
                    w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
                    editorial_trims.add_cut(w.trims, 6, 7.5)
                    w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 9.0, "decision": None}])
                    for file in files:
                        self.sources.import_episode([file])
                        self.assertIsInstance(self.drain(), list)
                        self.reopen()
                    self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != gone])
                    self.assertIsInstance(self.drain(), list)
                    self.assertEqual(self.done[-1].get("lead"), ahead)
                    now = self.reopen()
                    self.assertAlmostEqual(now["places"].pop("Tarde"), 4.0, delta=0.006)
                    self.assertEqual(now, {"words": [1.0, 3.0, 9.0], "program": length, "cuts": [(6, 7.5)], "mark": 9.0,
                                           "places": {"Sola": 0.0}})

    def test_the_voice_of_a_camera_holds_the_end_when_an_added_microphone_goes(self):
        import editorial_trims

        w, length = self.w, STOP - START - 6
        alone = self.movie("Fija", "green", self.room, START, START + length)
        late = self.sound("Tarde", self.guest, START + 4, STOP, self.folder())
        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            self.sources.import_episode([alone])
            self.assertIsInstance(self.drain(), list)
            self.transcribe("Fija")
            w.codex.carried.return_value = None
            w.layers.store.master.update(conversation={}, project={"name": "x"})
            w.layers.store.master["tracks"]["A"]["words"] = [
                {"word_id": f"A{t}", "text": "a", "t_ini": t, "t_fin": t + 0.4} for t in (1.0, length - 1)]
            w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
            w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 9.0, "decision": None}])
            self.sources.import_episode([late])  # It ends 6 s later.
            self.assertIsInstance(self.drain(), list)
            self.assertEqual(self.reopen()["program"], length + 6)
            rows = self.sources.snapshot()
            for row in rows:
                if row["label"] == "Fija":
                    sequence.retime(row, 3.0, 1.0)
            self.sources.add([], rows=rows, operation="move")
            self.assertIsInstance(self.drain(), list)
            self.reopen()
            self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Tarde"])
            self.assertIsInstance(self.drain(), list)
            now = self.reopen()
        self.assertEqual((now["words"], now["program"]), ([4.0, length + 2], length + 3))

    def test_removing_the_added_voice_that_ended_later_gives_the_episode_its_length_back(self):
        import editorial_trims

        w, folder, length = self.w, self.folder(), STOP - START - 9
        short = self.sound("Corto", self.host, START, START + length, folder)
        late = self.sound("Tarde", self.host, START + 9, STOP - 12, folder)
        other = self.sound("Otro", self.guest, START, STOP - 4, folder)
        program = lambda: round(w.info["duracion"], 3)

        def without(*labels):
            self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] not in labels])
            return self.drain()

        def prepared(*files):
            w.info = w.result = w.layers.store = w.trims = None
            self.sources.import_episode(files)
            self.drain()
            self.transcribe(*(Path(f).stem for f in files if Path(f).suffix == ".wav"))
            w.codex.carried.return_value = None
            w.layers.store.master.update(conversation={}, project={"name": "x"})
            w.layers.store.master["tracks"]["A"]["words"] = []
            w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
            editorial_trims.add_cut(w.trims, 0, 1.4)
            w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 5.0, "decision": None}])

        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            prepared(short, self.wide)  # The camera records until later, and does not count.
            before = w.info["sequence_fp"]
            self.assertEqual(program(), length)
            self.sources.import_episode([self.mic_b])
            self.assertIsInstance(self.drain(), list)
            self.reopen()
            self.assertEqual(program(), STOP - START)
            state = self.done[-1]
            self.sources.add([], rows=state["before"], operation="undo", program=state["before_program"])
            self.drain()
            self.assertEqual((program(), w.info["sequence_fp"]), (length, before))
            self.reopen()
            self.sources.import_episode([self.mic_b])
            self.drain()
            self.reopen()
            # What somebody placed in that time is asked about. What was only cut there goes with it.
            for span in ((length - 2, length + 3), (length + 4, length + 6)):
                editorial_trims.add_cut(w.trims, *span)
            w.editor.reg.marcas.append({"id": "m0002", "tipo": "punto", "t": length + 1.0, "decision": None})
            self.assertIn("Sin la voz que acababa después, el episodio acaba 9,0 s antes. Quita antes las marcas",
                          without("Micro 2"))
            self.assertEqual(program(), STOP - START)
            w.editor.reg.marcas.pop()
            self.assertIsInstance(without("Micro 2"), list)
            self.assertEqual((program(), w.info["sequence_fp"], self.done[-1]["sooner"]), (length, before, 9))
            trims = json.loads((Path(w.info["path"]).parent / "editorial/views/trims.json").read_text())
            self.assertEqual(([(c["t_ini"], c["t_fin"]) for c in trims["cuts"]], trims["duration"]),
                             ([(0, 1.4), (length - 2, length)], length))
            type(self.sources).restore(self.sources, self.done[-1])
            self.assertIn(mock.call("Sin la voz que acababa después, el episodio acaba 9,0 s antes."),
                          w._append_log.call_args_list)
            # Another voice that also ends later holds the end. Without it, both sides go back.
            prepared(late)
            self.sources.import_episode([self.mic_b, other])  # They started 9 s earlier and end later.
            self.drain()
            self.reopen()
            ahead = self.done[-1]["lead"]
            self.assertEqual(program(), STOP - START)
            self.assertIsInstance(without("Micro 2"), list)
            self.assertEqual(program(), STOP - START - 4)
            self.reopen()
            self.assertIsInstance(without("Otro"), list)
            self.assertEqual((program(), self.done[-1]["lead"]), (STOP - START - 21, -ahead))
            # A project that does not say how long it was stays as it is.
            prepared(short)
            self.sources.import_episode([self.mic_b])
            self.drain()
            self.reopen()
            del w.info["sequence"]["base_program"]
            self.assertIsInstance(without("Micro 2"), list)
            self.assertEqual(program(), STOP - START)

    def test_an_added_voice_holds_only_the_end_that_it_reaches_now(self):
        import editorial_trims

        w, length = self.w, STOP - START - 9
        short = self.sound("Corto", self.host, START, START + length, self.folder())
        self.new()
        self.sources.add([str(short), str(self.wide)])
        self.drain()
        # The camera records until later, and somebody wrote something down there before preparing the episode.
        w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": length + 4.0, "decision": None}])
        found = []

        def landed():
            self.assertIsInstance(self.drain(), list)
            self.reopen()
            found.append(round(w.info["duracion"], 3))

        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"):
            self.sources.import_episode()
            self.drain()
            self.transcribe("Corto")
            w.codex.carried.return_value = None
            w.layers.store.master.update(conversation={}, project={"name": "x"})
            w.trims = editorial_trims.new_document(w.info["sequence_fp"], w.info["duracion"])
            editorial_trims.add_cut(w.trims, 0, 1.4)
            self.sources.import_episode([self.mic_b])
            landed()
            for start in (20.0, 2.0, 0.0):  # Somebody drags it too far and comes back.
                rows = self.sources.snapshot()
                sequence.retime(next(r for r in rows if r["label"] == "Micro 2"), start, 1.0)
                self.sources.add([], rows=rows, operation="move")
                landed()
            self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Micro 2"])
            landed()
        whole = STOP - START
        self.assertEqual(found, [whole, whole + 20, whole + 2, whole, length + 4])
        self.assertEqual(w.editor.reg.marcas[0]["t"], length + 4)

    def test_a_voice_that_waits_for_its_place_holds_its_own_end(self):
        """It stays where every import starts while the others make room or go back, and the episode still reaches it."""
        w, folder = self.w, self.folder()
        late = self.sound("Tarde", self.host, START + 9, START + 31, folder)
        first = self.sound("Antes", self.guest, START, START + 30, folder)
        apart = self.sound("Aislado", scene(np.random.default_rng(31), 40)[0], 0, 36, folder)
        with mock.patch.object(self.sources, "restore"), mock.patch.object(self.sources.cameras, "show"), \
                mock.patch("sequence_retime.publish_edits"):
            for files in ([apart, first], [apart]):
                w.info = w.result = None
                self.sources.import_episode([late])
                self.drain()
                self.transcribe("Tarde")
                self.sources.import_episode(files)
                self.assertIsInstance(self.drain(), list)
                self.transcribe("Tarde")
                w.flow.adrift = {str(apart): "Aislado"}
                if len(files) == 1:
                    self.assertEqual(w.info["duracion"], 36)
                    self.sources.import_episode([first])
                    self.assertIsInstance(self.drain(), list)
                    self.transcribe("Tarde")
                self.assertEqual(w.info["duracion"], 36)
                self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Antes"])
                self.assertIsInstance(self.drain(), list)
                self.assertEqual(w.info["duracion"], 36)

    def test_the_zones_of_a_deleted_layer_do_not_hold_a_microphone(self):
        w, folder = self.w, self.folder()
        late = self.sound("Tarde", self.host, START + 9, STOP - 12, folder)
        # Micro 2 starts 9 s earlier. Before the episode is prepared, it also says where it ends.
        for prepared, zone, reason in ((True, (2, 4), "el episodio empieza 9,0 s más tarde"),
                                       (False, (35, 38), "el episodio acabaría en 0:30.0")):
            with self.subTest(prepared=prepared), mock.patch.object(self.sources, "restore"), \
                    mock.patch.object(self.sources.cameras, "show"):
                w.info = w.result = w.layers.store = None
                if prepared:
                    self.sources.import_episode([late])
                    self.drain()
                    self.transcribe("Tarde")
                    w.codex.carried.return_value = None
                    w.layers.store.master.update(conversation={}, project={"name": "x"})
                    self.sources.import_episode([self.mic_b])
                    self.drain()
                    path = Path(w.info["path"]).parent / "editorial"
                    w.layers.store = editorial_layers.LayerStore(
                        path, json.loads((path / "Secuencia.editorial.master.json").read_text()))
                    w.result = {"master": "x"}
                else:
                    self.new()
                    self.sources.add([str(self.mic_b), str(self.sound("Corto", self.host, START, START + 30, folder))])
                    self.drain()
                store = w.layers.store
                layer = editorial_layers.new_layer(store.master, "Ideas", master_digest=store.source_digest)
                layer["items"] = [editorial_layers.new_item(*zone)]
                store.save(layer)
                self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Micro 2"])
                self.assertIn(reason, self.drain())
                store.delete(layer["layer_id"])
                self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Micro 2"])
                self.assertIsInstance(self.drain(), list)
                self.assertEqual(len(w.info["pistas"]), 1)
                # An old answer from an agent still cannot bring it back.
                gone = Path(w.info["path"]).parent / "editorial/layers" / (layer["layer_id"] + ".json")
                self.assertTrue(json.loads(gone.read_text())["deleted"])

    def test_a_microphone_that_goes_back_alone_does_not_take_the_decisions_along(self):
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        rows = self.sources.snapshot()
        sequence.retime(rows[0], 4.0, 1.0)
        with mock.patch.object(self.sources, "restore"):
            self.sources.add([], rows=rows, operation="move")
            self.drain()
            self.w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 6.0, "decision": None}])
            self.sources.import_episode()
            self.assertIsInstance(self.drain(), list)
        self.assertEqual({sequence.timing(r)[0] for r in self.sources.snapshot()}, {0})
        self.assertNotIn("lead", self.done[-1])

    def test_a_microphone_still_without_a_place_does_not_move_with_the_others(self):
        root = self.folder()
        late = self.sound("Tarde", self.host, START + 9, STOP, root)
        apart = self.sound("Aislado", scene(np.random.default_rng(31), 30)[0], 0, 30, root)
        self.sources.import_episode([late])
        self.drain()
        self.transcribe("Tarde")
        self.w.flow.adrift = {str(apart): "Aislado"}
        rows = sequence.collect([apart], self.sources.snapshot())
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.add([], rows=rows, operation="move")
            self.drain()
            self.transcribe("Tarde")
            self.sources.import_episode([self.mic_b])  # Nobody hears the one that waits.
            self.assertIsInstance(self.drain(), list)
        clocks = {r["label"]: sequence.timing(r)[0] for r in self.sources.snapshot()}
        self.assertAlmostEqual(clocks["Tarde"], 9, delta=0.01)
        self.assertEqual(clocks["Aislado"], 0)

    def test_without_the_first_microphone_the_one_that_waited_is_still_without_a_place(self):
        w, root = self.w, self.folder()
        far = scene(np.random.default_rng(31), 40)
        late = self.sound("Tarde", self.host, START + 9, STOP, root)
        other = self.sound("Otro", self.guest, START + 12, STOP - 3, root)
        apart = self.sound("Aislado", far[0], 5, 35, root)
        covers = self.movie("Cubre", "red", (self.room[: far.shape[1]] + far.sum(0)) * 0.6, 0, 40)
        places = lambda: {r["label"]: round(sequence.timing(r)[0], 2) for r in self.sources.snapshot()}

        def lost():
            w.flow.adrift = {e["path"]: e["label"] for e in self.done[-1]["sync"] if e["status"] == "unplaced"}
            return list(w.flow.adrift.values())

        for files in ([late, apart], [apart, late], [late, other, apart]):
            with self.subTest([path.stem for path in files]), mock.patch.object(self.sources, "restore"):
                w.info, w.editor.reg, w.flow.adrift = None, None, {}
                self.sources.import_episode([self.mic_b, *files])
                self.drain()
                self.assertEqual(lost(), ["Aislado"])
                self.sources.add([], rows=[r for r in self.sources.snapshot() if r["label"] != "Micro 2"])
                self.drain()
                self.sources.import_episode()
                self.assertIsInstance(self.drain(), list)
                self.assertAlmostEqual(self.done[-1]["lead"], -9, delta=0.01)  # What was decided goes with the voices.
                self.assertEqual(lost(), ["Aislado"])
                self.assertEqual({k: v for k, v in places().items() if k != "Otro"}, {"Tarde": 0, "Aislado": 0})
                self.sources.import_episode([covers])  # What the strip asks for.
                self.drain()
                self.assertEqual((lost(), places()["Aislado"], places()["Tarde"]), ([], 0, 9))

    def test_a_transcribed_voice_that_moves_back_does_not_shorten_the_episode(self):
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        start = self.sources.snapshot()
        rows = self.sources.snapshot()
        sequence.retime(rows[1], 30.0, 1.0)
        self.sources.add([], rows=rows, operation="move")
        self.drain()
        self.transcribe("Micro 1", "Micro 2")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"):
            self.sources.add([], rows=start, operation="move")
            self.assertIsInstance(self.drain(), list)
        self.assertEqual(self.w.info["duracion"], STOP - START + 30)

    def test_the_older_draft_stays_and_the_moved_one_is_another_version(self):
        w = self.w
        self.sources.receive({"state": {"later_draft": {"status": "pending"}}, "info": {"path": "x"}})
        w.codex.archive().create.assert_called_once_with({"status": "pending"})
        self.assertEqual(self.sources.pending, {})
        w.codex.archive().create.side_effect = OSError(28, "lleno")
        self.sources.receive({"state": {"later_draft": {"status": "pending"}}, "info": {"path": "x"}})
        self.assertIn("Se queda en la versión anterior", w._append_log.call_args.args[0])
        self.assertEqual(w.editor.cargar.call_count, 2)

    def test_syncing_a_transcribed_episode_only_moves_the_voices_without_a_place(self):
        late = self.sound("Tarde", self.guest, START + 2.4, STOP, self.folder())
        self.sources.import_episode([self.mic_a, self.wide])
        self.drain()
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"):
            self.transcribe("Micro 1")
            rows = sequence.collect([late], self.sources.snapshot())
            sequence.retime(next(r for r in rows if r["kind"] == "video"), -3.0, 1.0)
            self.sources.add([], rows=rows, operation="move")
            self.drain()
            self.transcribe("Micro 1")
            self.assertTrue(self.sources.import_episode())
            self.drain()
            clocks = {r["label"]: sequence.timing(r)[0] for r in self.w.info["sequence"]["tracks"]}
            self.assertAlmostEqual(clocks["Tarde"], 2.4, delta=0.01)
            self.assertEqual(clocks["Plano"], -3)  # Somebody chose that place.
            self.assertEqual([e["label"] for e in self.done[-1]["sync"]], ["Tarde"])
            self.transcribe("Micro 1")
            self.assertFalse(self.sources.import_episode())
        self.assertIn("ya está", self.w.editor.status.call_args.args[0])

    def by_hand(self, *files):
        """«＋ Importar» y «Procesar pistas», sin sincronizar nada."""
        self.new()
        self.sources.add([str(f) for f in files])
        self.drain()
        self.transcribe("Micro 1", "Micro 2")
        for patch in (mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_camera_that_cannot_be_compared_leaves_an_episode_transcribed_by_hand(self):
        """Se quedaría en 0 mientras las demás van a su sitio, y Premiere la recibiría descuadrada."""
        self.by_hand(self.mic_a, self.mic_b, self.wide, self.movie("Muda", "gray", None, 3.5, 49), self.stranger)
        self.assertTrue(self.sources.import_episode())
        logs = self.drain()
        self.assertEqual({r["label"]: round(sequence.timing(r)[0], 1) for r in self.w.info["sequence"]["tracks"]},
                         {"Micro 1": 0, "Micro 2": 0, "Plano": -1.5})
        self.assertEqual([(o["label"], o["reason"]) for o in self.done[-1]["outsiders"]], [
            ("Muda", "No grabó audio."), ("Ajeno", "No comparte sonido con el resto de la grabación.")])
        self.assertIn("Apartado · Muda · No grabó audio.", logs)

    def test_an_episode_transcribed_by_hand_does_not_stop_at_its_only_camera(self):
        """Repetir la sincronía fallaría siempre, y no habría pausas ni cortes."""
        self.by_hand(self.mic_a, self.mic_b, self.movie("Muda 2", "gray", None, 3.5, 49))
        self.sources.add([], rows=self.sources.snapshot(), operation="sync")  # «Sincronizar», en el timeline.
        self.assertIn("Sin coincidencias fiables", self.drain())
        self.assertEqual(len(self.w.info["videos"]), 1)
        self.assertTrue(self.sources.import_episode())
        self.assertIsInstance(self.drain(), list)
        self.assertEqual([r["label"] for r in self.w.info["sequence"]["tracks"]], ["Micro 1", "Micro 2"])
        self.assertEqual([o["label"] for o in self.done[-1]["outsiders"]], ["Muda 2"])

    def test_what_was_measured_is_told_although_nothing_moves(self):
        late = self.sound("Micro 2", self.guest, START + 4, STOP, self.folder())
        self.by_hand(self.mic_a, late)
        self.assertTrue(self.sources.import_episode())
        event = [self.w.events.get() for _ in range(self.w.events.qsize())][-1]
        self.assertEqual((event["tipo"], [(e["label"], e["status"], round(e["offset"], 1)) for e in event["sync"]]),
                         ("already_synced", [("Micro 2", "mismatch", 4.0)]))

    def test_a_mix_only_enters_a_transcribed_episode_on_purpose(self):
        mix = self.sound("Mezcla", 0.6 * self.host + 0.45 * self.guest, START, STOP, self.folder())
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        self.transcribe("Micro 1", "Micro 2")
        self.sources.import_episode([mix])
        self.assertIn("Es la mezcla de Micro 1 y Micro 2", self.drain())
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.add([str(mix)], "audio")
            self.drain()
        self.assertEqual([p["titulo"] for p in self.w.info["pistas"]], ["Micro 1", "Micro 2", "Mezcla"])

    def test_a_processed_mix_enters_a_transcribed_episode_and_says_what_it_looks_like(self):
        limited = self.sound("Limitada", np.tanh((self.host + self.guest) / 6000) * 6000, START, STOP, self.folder())
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        self.transcribe("Micro 1", "Micro 2")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"), \
                mock.patch.object(self.sources.cameras, "show"):
            self.sources.import_episode([limited])
            self.assertIsInstance(self.drain(), list)
        self.assertEqual({e["label"]: [p["label"] for p in e.get("parts", ())] for e in self.done[-1]["sync"]},
                         {"Limitada": ["Micro 1", "Micro 2"]})

    def test_without_a_transcribed_voice_the_way_back_is_told(self):
        late = self.sound("Tarde", self.host, START + 9, STOP, self.folder())
        self.sources.import_episode([late, self.mic_b])
        self.drain()
        self.transcribe("Tarde", "Micro 2")
        self.sources.add([], rows=self.sources.snapshot()[:1])
        self.drain()
        self.assertIn("Archivo → Recuperar versión", self.w._append_log.call_args.args[0])
        self.assertAlmostEqual(sequence.timing(self.sources.snapshot()[0])[0], 9, delta=0.01)  # The next import moves it.

    def test_the_menu_for_pictures_still_leaves_a_camera_by_hand(self):
        self.sources.import_episode([self.mic_a])
        self.drain()
        self.transcribe("Micro 1")
        with mock.patch("sequence_retime.publish_edits"), mock.patch.object(self.sources, "restore"):
            self.sources.add([str(self.stranger)], "video")
            self.drain()
        self.assertEqual([v["label"] for v in self.w.info["videos"]], ["Ajeno"])

    def test_copies_are_set_aside(self):
        copy = Path(shutil.copy(self.mic_a, self.folder() / "Otra.wav"))
        self.sources.import_episode([self.mic_a, copy])
        self.drain()
        state = self.done[0]
        self.assertEqual([(o["path"], o["reason"]) for o in state["outsiders"]], [
            (str(copy), f"Es una copia de Micro 1.wav, de la carpeta {self.media.name}.")])
        self.assertEqual([v["label"] for v in state["voices"]], ["Micro 1"])

    def test_the_only_microphone_left_is_not_compared(self):
        quiet = self.sound("Otra", 0.5 * self.host, START, STOP, self.folder())
        self.sources.import_episode([self.mic_a, quiet])
        self.drain()
        self.assertEqual([v["label"] for v in self.done[0]["voices"]], ["Micro 1"])
        self.assertEqual(self.w.mics.enabled, set())
        self.sources.import_episode([self.mic_b])
        self.drain()
        self.assertEqual(self.w.mics.enabled, {0, 1})
        self.w.track_widgets[0]["selected"].get.return_value = False
        self.sources.import_episode()
        self.drain()
        self.assertNotIn(1, self.w.mics.enabled)

    def test_of_two_equal_files_the_one_marked_as_a_voice_stays(self):
        self.new()
        self.sources.add([str(self.mic_a), str(shutil.copy(self.mic_a, self.folder() / "Otra.wav"))])
        self.drain()
        self.w.track_widgets[0]["selected"].get.return_value = False
        self.sources.import_episode()
        self.drain()
        self.assertEqual([v["label"] for v in self.done[-1]["voices"]], ["Otra"])

    def test_moving_a_microphone_changes_the_length_and_undoing_restores_it(self):
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        rows = self.sources.snapshot()
        sequence.retime(rows[1], 30.0, 1.0)
        self.sources.add([], rows=rows, operation="move")
        self.drain()
        self.assertEqual(self.w.info["sequence"]["program"], STOP - START + 30)
        state = self.w.timing.loaded.call_args.args[0]
        self.assertEqual(state["before_program"], STOP - START)
        self.sources.add([], rows=state["before"], operation="undo", program=state["before_program"])
        self.drain()
        self.assertEqual(self.w.info["duracion"], STOP - START)

    def test_a_shorter_episode_still_reaches_the_last_mark(self):
        self.sources.import_episode([self.mic_a, self.mic_b])
        self.drain()
        w, start, later = self.w, self.sources.snapshot(), self.sources.snapshot()
        sequence.retime(later[1], 30.0, 1.0)
        for way in (dict(operation="move"), dict(operation="undo", program=STOP - START)):
            self.sources.add([], rows=later, operation="move")
            self.drain()
            if not w.editor.reg:
                w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 60.0, "decision": None}])
                zone = editorial_layers.new_layer(w.layers.store.master, "Proteger")
                w.layers.store.save(dict(zone, items=[editorial_layers.new_item(61, 62.5)]))
            self.sources.add([], rows=start, **way)
            self.assertIsInstance(self.drain(), list)
            self.assertEqual((w.info["duracion"], w.info["pistas"][1]["offset"]), (62.5, 0))

    def test_before_preparing_a_mark_that_stays_out_is_explained(self):
        self.new()
        self.sources.add([str(self.mic_a), str(self.mic_b)])
        self.drain()
        w, start, rows = self.w, self.sources.snapshot(), self.sources.snapshot()
        w._master_path.return_value = None
        sequence.retime(rows[1], 30.0, 1.0)
        self.assertTrue(self.sources.light(rows))  # Todavía no hay nada que llevar a otra sesión.
        with mock.patch.object(w.projects, "current", None):
            self.assertFalse(self.sources.light(rows))
        self.sources.add([], rows=rows, operation="move")
        self.assertEqual(w.events.get()["tipo"], "timing_ready")
        self.sources.loading = False
        self.sources.add([], rows=rows)
        self.drain()
        w.editor.reg = mock.Mock(marcas=[{"id": "m0001", "tipo": "punto", "t": 60.0, "decision": None}])
        self.assertFalse(self.sources.light(start))
        path = w.info["path"]
        self.sources.add([], rows=start, operation="move")
        self.assertIn("acabaría en 0:42.0 y hay marcas, zonas o cortes hasta 1:00.0", self.drain())
        self.assertEqual(w.info["path"], path)

    def test_the_summary_fits_in_the_header(self):
        for info, text in ((dict(duracion=85.92, videos=[1, 2], pistas=[1, 2]), "1:25.9  ·  2 cámaras"),
                           (dict(duracion=5133.44, videos=[1], pistas=[1]), "1:25:33  ·  1 cámara"),
                           (dict(duracion=85.92, pistas=[1, 2]), "1:25.9  ·  2 audios")):
            self.w.info = info
            self.sources.update_bar()
            self.assertEqual(self.w.project_status.configure.call_args.kwargs["text"], text)


class SummaryTests(unittest.TestCase):
    def test_microphones_to_check_are_explained(self):
        from cameras_ui import describe

        mic = dict(role="mic", offset=0.0)
        state = {"operation": "episode", "sync": [
            dict(mic, path="a", label="a", status="reference"), dict(mic, path="b", label="b", status="same"),
            dict(mic, path="c", label="c", status="moved", offset=2.4),
            dict(mic, path="d", label="d", status="unplaced", reason="Sin coincidencias."),
            dict(mic, path="e", label="e", status="silent", reason="Sin sonido."),
            dict(mic, path="f", label="f", status="same", drift=0.12),
            dict(mic, path="g", label="g", status="moved", offset=-3.0, camera=True),
            dict(mic, path="h", label="h", status="mix", reason="Es la mezcla."),
            dict(mic, path="j", label="j", status="same", parts=[dict(path=k, label=k) for k in "abc"]),
            dict(mic, path="k", label="k", status="same", parts=[dict(path="a", label="a")]),
            dict(mic, path="l", label="l", status="same", stops=70.0),
            dict(path="i", label="i", status="copy", reason="Es una copia.")],
            "outsiders": [dict(path="h", label="h", reason="Es la mezcla."),
                          dict(path="i", label="i", reason="Es una copia.")]}
        entries = describe({"videos": [], "duracion": 100}, state)
        self.assertEqual([(e["title"], e["warning"]) for e in entries],
                         [("c", False), ("d", True), ("e", True), ("f", True), ("g", False), ("j", True), ("k", True), ("l", True),
                          ("h", False), ("i", False)])
        self.assertIn("ajusta la velocidad de esa pista en Premiere", entries[3]["lines"][0])
        self.assertIn("+2.400", entries[0]["lines"][0])
        self.assertIn("otra grabación", entries[4]["lines"][0])
        self.assertIn("primeros 3.0 s", entries[4]["lines"][1])
        self.assertIn("Deja de oírse en 1:10.0 y no vuelve.", entries[7]["lines"][0])
        self.assertIn("añádela desde el menú Secuencia", entries[8]["lines"][1])
        self.assertIn("Parece la mezcla de a, b y c. Si no es otra voz, quítala", entries[5]["lines"][0])
        self.assertIn("Suena casi igual que a.", entries[6]["lines"][0])
        self.assertEqual(len(entries[9]["lines"]), 1)

    def test_an_episode_that_starts_earlier_is_explained(self):
        from cameras_ui import _explain

        state = {"operation": "cameras", "reused": True, "early": "Micro C", "lead": 11.7}
        self.assertIn("empieza ahora 11,7 s antes, con Micro C. La transcripción, los recortes, las zonas y las marcas se han "
                      "movido con las voces.", _explain(state))
        self.assertIn("siguen en su sitio", _explain({"operation": "cameras", "reused": True}))


if __name__ == "__main__":
    unittest.main()
