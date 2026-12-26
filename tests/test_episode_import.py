"""A whole recording at once: microphones, cameras that start apart, a split take and a stranger."""

import json
import queue
import shutil
import subprocess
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

try:
    import numpy as np

    from voice_sync import RATE, align_episode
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

    def test_without_loose_recordings_nothing_changes(self):
        rows = sequence.collect([self.wide, self.parts[0]])
        self.assertEqual([(r["kind"], r.get("voice")) for r in rows],
                         [("video", None), ("audio", True), ("video", None), ("audio", False)])
        both = sequence.collect([self.wide, self.mic_a, self.mic_b], guides=False)
        self.assertEqual([r["kind"] for r in both], ["video", "audio", "audio", "audio"])
        self.assertFalse(any("focus" in r for r in both))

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

    def test_the_cover_of_an_audio_file_is_not_a_camera(self):
        path = self.folder() / "Micro.flac"
        cover = path.with_name("cover.png")
        for command in (["-f", "lavfi", "-i", "color=red:size=64x64", "-frames:v", "1", str(cover)],
                        ["-i", str(self.mic_a), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy",
                         "-disposition:v", "attached_pic", str(path)]):
            subprocess.run(["ffmpeg", "-v", "error", *command], check=True, **medios.flags_subprocess())
        self.assertIsNotNone(medios.inspeccionar(path)["video"])
        self.assertEqual([r["kind"] for r in sequence.collect([path, self.wide])], ["audio", "video"])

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

    def test_only_cameras_keep_the_sound_of_one(self):
        self.sources.import_episode([*self.parts, self.wide])
        self.drain()
        rows = self.w.info["sequence"]["tracks"]
        self.assertEqual({r["label"] for r in rows if r.get("voice")}, {"Plano"})
        self.assertAlmostEqual(self.w.info["duracion"], 45.5, delta=0.05)
        self.assertEqual(len(self.w.info["videos"]), 2)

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
        add.assert_called_once_with([self.wide], "video", operation="cameras")


class SummaryTests(unittest.TestCase):
    def test_microphones_to_check_are_explained(self):
        from cameras_ui import describe

        mic = dict(role="mic", offset=0.0)
        state = {"operation": "episode", "sync": [
            dict(mic, path="a", label="a", status="reference"), dict(mic, path="b", label="b", status="same"),
            dict(mic, path="c", label="c", status="moved", offset=2.4),
            dict(mic, path="d", label="d", status="unplaced", reason="Sin coincidencias."),
            dict(mic, path="e", label="e", status="silent", reason="Sin sonido."),
            dict(mic, path="f", label="f", status="same", drift=0.12)]}
        entries = describe({"videos": [], "duracion": 100}, state)
        self.assertEqual([(e["title"], e["warning"]) for e in entries],
                         [("c", False), ("d", True), ("e", True), ("f", True)])
        self.assertIn("+2.400", entries[0]["lines"][0])


if __name__ == "__main__":
    unittest.main()
