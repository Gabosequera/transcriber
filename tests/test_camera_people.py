"""Who appears in each camera, with generated pictures. The last tests open a window when there is a display."""

import json
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from test_editorial_angles import master

import camera_people as people
import media_sequence as seq
import medios

RATE, WIDTH, HEIGHT = 16, 320, 180
TURN, STEP = 4.0, 4.6  # s. Each turn, and from one to the next.
TURNS = 30
LENGTH = round(TURNS * STEP + 1)
LEFT, RIGHT, CENTER = (50, 60), (230, 60), (130, 40)  # Corner of each person in the picture.


def speech(voices="AB", turns=TURNS, step=STEP, seconds=TURN):
    """One word every 300 ms, taking turns. {track: [(speaker, start, end)]}"""
    rows = {v: [] for v in voices}
    for n in range(turns):
        voice, start = voices[n % len(voices)], 0.5 + n * step
        rows[voice] += [(voice, start + i * 0.3, start + i * 0.3 + 0.28) for i in range(int(seconds / 0.3))]
    return rows


def talking(words, voice, t):
    return any(a - 0.1 <= t <= b + 0.1 for _, a, b in words.get(voice, ()))


def film(path, start, seconds, cast, words, *, flicker=0.0, nod=None, noise=2.0, frozen=False, seed=0):
    """A camera from `start` with {voice: corner}. Who speaks moves a lot, who listens a little.

    `nod` is an area beside a person that moves with the voice of someone else."""
    rng = np.random.default_rng(seed)
    room = np.kron(rng.uniform(60, 150, (9, 16)), np.ones((20, 20)))
    faces = {v: np.kron(rng.uniform(40, 220, (14, 14)), np.ones((5, 5))) for v in [*cast, "nod"]}
    grain = rng.normal(0, 0 if frozen else noise, (9, HEIGHT, WIDTH))
    process = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(RATE),
         "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-g", "32", "-pix_fmt", "yuv420p", str(path)],
        stdin=subprocess.PIPE, **medios.flags_subprocess())
    for n in range(round(seconds * RATE)):
        t, frame = start + n / RATE, room.copy()
        moves = [(v, corner, 5 if talking(words, v, t) else 1) for v, corner in cast.items()]
        if nod:
            moves.append(("nod", nod[1], 5 if talking(words, nod[0], t) else 1))
        for v, (x, y), reach in () if frozen else moves:
            dx, dy = rng.integers(-reach, reach + 1, 2)
            frame[y + dy:y + dy + 70, x + dx:x + dx + 70] = faces[v]
        # Someone crosses the background from time to time, whoever is speaking.
        if not frozen and int(t / 7) % 3 == 0:
            frame[150:, int(t * 40) % 280:][:, :30] = 200
        frame *= 1 + flicker * rng.uniform(-1, 1)
        frame += grain[rng.integers(9)]
        process.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    process.stdin.close()
    assert process.wait(60) == 0


class Pictures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.root = Path(cls.folder.name)
        # These people have no face: the result must not depend on whether this Mac has the face model.
        without = patch("cara.MODEL_PATH", cls.root / "sin-modelo.task")
        without.start()
        cls.addClassCleanup(without.stop)
        words = cls.words = speech()
        jobs = {
            "ana": (0, LENGTH, {"A": CENTER}, {}),
            "bruno": (0, LENGTH, {"B": LEFT}, {"flicker": 0.12, "seed": 1}),
            "sala": (0, LENGTH, {"A": LEFT, "B": RIGHT}, {"seed": 2}),
            "otra-ana": (0, LENGTH, {"A": RIGHT}, {"seed": 3}),
            "bruno-1": (-3, 53, {"B": CENTER}, {"seed": 4}),
            "bruno-2": (50, LENGTH - 50, {"B": CENTER}, {"seed": 4}),
            "ana-tarde": (22, LENGTH - 22, {"A": LEFT}, {"seed": 5}),
            "fija": (0, LENGTH, {"B": LEFT}, {"frozen": True, "flicker": 0.1}),
            "negra": (0, LENGTH, {}, {"frozen": True, "flicker": 1}),
            "asiente": (0, LENGTH, {"A": CENTER}, {"nod": ("B", (195, 90)), "seed": 6}),
        }
        threads = [threading.Thread(target=film, args=(cls.root / f"{name}.mp4", start, seconds, cast, words),
                                    kwargs=options) for name, (start, seconds, cast, options) in jobs.items()]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        cls.starts = {name: job[0] for name, job in jobs.items()}

    def info(self, *cameras):
        """A sequence with the files of each camera, joined by « + »."""
        rows = [{"kind": "video", "path": str(self.root / f"{name}.mp4"), "stream": 0, "label": name,
                 "offset": float(self.starts[name]), "scale": 1.0, "group": f"cam-{n}"}
                for n, names in enumerate(cameras) for name in names.split(" + ")]
        return seq.compose(self.root / "Prueba.tseq", {"schema": seq.SCHEMA, "tracks": rows, "camera": 0,
                                                       "program": float(LENGTH)})

    def deduce(self, *cameras, words=None, **options):
        return people.deduce(self.info(*cameras), master(words or self.words), **options)

    def test_crossed_cameras_and_a_flickering_light(self):
        seen, lines = [], []
        result = self.deduce("bruno", "ana", progress=seen.append, log=lines.append)
        self.assertEqual((result["cameras"], result["sure"]), ([["B"], ["A"]], True), result)
        self.assertEqual((seen, seen[-1], len(lines)), (sorted(seen), 1.0, 2))
        self.assertEqual(json.loads(json.dumps(result)), result)
        for row, voice in zip(result["evidence"], "BA"):
            self.assertGreater(row["scores"][voice], 0.9)
            self.assertGreater(row["margin"], people.MARGIN)
            t, who = row["moments"][0]
            self.assertTrue(who == voice and talking(self.words, who, t))

    def test_a_wide_camera_holds_both(self):
        result = self.deduce("ana", "sala", "bruno")
        self.assertEqual((result["cameras"], result["sure"]), ([["A"], ["A", "B"], ["B"]], True), result)

    def test_a_split_take_and_a_camera_that_starts_late(self):
        info = self.info("bruno-1 + bruno-2", "ana-tarde")
        self.assertEqual([len(c["parts"]) for c in info["videos"]], [2, 1])
        result = people.deduce(info, master(self.words))
        self.assertEqual((result["cameras"], result["sure"]), ([["B"], ["A"]], True), result)
        self.assertTrue(all(t > 22 for t, _ in result["evidence"][1]["moments"]))
        picture = people.still(info["videos"][0], 60.0, width=160)
        self.assertEqual(picture.size, (160, 90))
        self.assertIsNotNone(people.still(info["videos"][1], 0.0))  # The first picture of a camera that starts late.

    def test_a_picture_that_does_not_move_is_asked(self):
        result = self.deduce("ana", "fija")
        self.assertEqual((result["cameras"], result["sure"]), ([["A"], ["B"]], False))  # Only a hint.
        self.assertIn("La cámara 2 tiene la imagen fija", result["why"])
        result = self.deduce("negra", "fija")
        self.assertEqual((result["cameras"], result["sure"]), ([[], []], False))

    def test_a_disconnected_disk_is_not_a_doubt_to_ask_about(self):
        info = self.info("ana", "bruno")
        info["videos"][1]["parts"][0]["path"] = str(self.root / "fuera" / "bruno.mp4")
        with self.assertRaisesRegex(ValueError, "No se encuentra un original válido en .*bruno.mp4"):
            people.deduce(info, master(self.words))

    def test_two_cameras_on_the_same_person_are_asked(self):
        result = self.deduce("ana", "otra-ana")
        self.assertEqual((result["cameras"], result["sure"]), ([["A"], ["A"]], False), result)
        self.assertIn("misma persona", result["why"])

    def test_who_also_moves_when_listening_is_asked(self):
        result = self.deduce("asiente", "bruno")
        self.assertFalse(result["sure"], result)
        self.assertIn("la cámara 1", result["why"])

    def test_a_voice_without_a_camera_or_without_clean_speech_is_asked(self):
        words = dict(self.words, C=[("C", 60 + i * 0.3, 60.28 + i * 0.3) for i in range(8)])
        result = self.deduce("ana", "bruno", words=words)
        self.assertEqual((result["cameras"], result["sure"]), ([["A"], ["B"]], False), result)
        self.assertIn("Micro C", result["why"])
        both = {v: [(v, a, b) for rows in self.words.values() for _, a, b in rows] for v in "AB"}
        self.assertFalse(self.deduce("ana", "bruno", words=both)["sure"])

    def test_cancelling_stops_at_once(self):
        cancel, before = threading.Event(), threading.active_count()
        with self.assertRaises(InterruptedError):
            self.deduce("ana", "bruno", cancel=cancel, progress=lambda _: cancel.set())
        started = time.monotonic()
        with self.assertRaises(InterruptedError):
            self.deduce("ana", "bruno", cancel=cancel)
        self.assertLess(time.monotonic() - started, 2)
        with self.assertRaises(ZeroDivisionError):
            self.deduce("ana", "bruno", progress=lambda _: 1 / 0)
        self.assertEqual(threading.active_count(), before)
        # A command that hangs is killed.
        started = time.monotonic()
        self.assertEqual(people._run(["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "nullsrc", "-f", "null", "-"],
                                     lambda: False, 0.3), b"")
        self.assertLess(time.monotonic() - started, 2)

    def test_without_time_it_asks(self):
        with patch.object(people, "BUDGET", 0.0):
            result = self.deduce("ana", "bruno")
        self.assertFalse(result["sure"])
        self.assertIn("No ha dado tiempo", result["why"])

    def test_a_face_model_that_does_not_work_is_left_aside(self):
        import cara

        if not cara.available():
            self.skipTest("Falta mediapipe")
        broken, lines = self.root / "modelo.task", []
        broken.write_bytes(bytes(1_000_001))
        with patch.object(cara, "MODEL_PATH", broken), patch.object(cara, "_ensure_model") as download:
            self.assertTrue(people._Mouths.ready())
            self.assertTrue(self.deduce("bruno", "ana", log=lines.append)["sure"])
            broken.unlink()
            self.assertFalse(people._Mouths.ready())
        download.assert_not_called()
        self.assertIn("no se puede usar", lines[0])

    def test_faces_are_read_from_the_same_pictures(self):
        words, closed = self.words, []

        class Mouths:
            """Two faces of a wide shot. The first picture of each stretch is told apart by its light."""
            ready = staticmethod(lambda: True)
            movement = people._Mouths.movement
            close = staticmethod(lambda: closed.append(True))

            def __init__(self, count):
                self.count = count

            def faces(self, frame):
                lips, who = frame[0, 0, 0] / 255, frame[0, 0, 1]
                return [(0.27, 0.5, lips * (who == 0)), (0.83, 0.5, lips * (who == 1))]

        real = people._frames

        def frames(part, start, seconds, size, stop, *, color, one=False):
            assert color
            picture = real(part, start, seconds, size, stop, color=True).copy()
            picture[:, 0, 0, 0] = np.arange(len(picture)) % 2 * 60
            picture[:, 0, 0, 1] = 0 if talking(words, "A", start + 1) else 1
            return picture

        with patch.object(people, "_Mouths", Mouths), patch.object(people, "_frames", frames):
            result = self.deduce("sala", "bruno")
            self.assertEqual((result["cameras"][0], closed), (["A", "B"], [True]), result)
            # The second camera shows one person, and its mouths say two.
            self.assertEqual(result["evidence"][1]["scores"], {"A": 1.0, "B": 1.0})


class Evidence(unittest.TestCase):
    """The rules, with movement made of numbers."""

    @staticmethod
    def rows(rng, gains, count=24, voices="AB"):
        """[(time, voice, grid)] where {voice: (row, column, gain)} moves more with its own voice."""
        result = []
        for n in range(count):
            for k, voice in enumerate(voices):
                grid = 0.03 * 2 ** rng.normal(0, 0.7, (9, 16))
                for v, (y, x, gain) in gains.items():
                    grid[y - 1:y + 2, x - 1:x + 2] *= 2 ** (gain * (v == voice) + rng.normal(0, 0.5))
                result.append((n * 60.0 + k * 9, voice, grid))
        return result

    def test_chance_is_never_certain(self):
        rng, wrong = np.random.default_rng(7), 0
        for n in range(200):
            wrong += bool(people._verdict(people._compare(self.rows(rng, {}, 10 + n % 15), "AB"))[0])
        self.assertLessEqual(wrong, 1)

    def test_people_are_found_where_they_sit(self):
        rng, right = np.random.default_rng(3), 0
        for _ in range(40):
            gains = {"A": (4, 3, 1.6), "B": (4, 8, 1.4), "C": (5, 13, 1.5)}
            found = people._compare(self.rows(rng, gains, 20, "ABCD"), "ABCD")
            right += people._verdict(found)[0] == ["A", "B", "C"]
        self.assertGreater(right, 36)

    def test_who_speaks_little_and_listens_still_is_not_a_frozen_picture(self):
        """Three voices, and the one in frame only moves in a third of the stretches."""
        rng, windows = np.random.default_rng(11), [0] * 72
        looked = [((t - 1, t + 1, voice, None), grid * (1.0 if voice == "A" else 0.02), None)
                  for t, voice, grid in self.rows(rng, {}, 24, "ABC")]
        names = {"A": "Ana", "B": "Bruno", "C": "Carla"}
        _, doubts = people._judge("la cámara 2", windows, looked, names, False)
        self.assertFalse([d for d in doubts if "fija o en negro" in d], doubts)
        still = [(w, grid * 0.02, mouth) for w, grid, mouth in looked]
        _, doubts = people._judge("la cámara 2", windows, still, names, False)
        self.assertIn("fija o en negro", doubts[0])

    def test_a_tiny_movement_does_not_shrink_the_margin(self):
        def response(score, gain):
            return people.Response(score, 0.8, 0.68, (score,) * 4, gain, 0.5, (0.1,) * 16)

        found = {"A": response(0.99, 1.4), "B": response(0.99, 0.018)}
        self.assertEqual(people._verdict(found)[:2], (["A"], []))
        self.assertGreaterEqual(people._margin(found, ["A"]), people.MARGIN)
        self.assertEqual(people._margin({**found, "B": response(0.95, 0.5)}, ["A"]), 0.04)

    def test_the_mouth_decides_and_the_picture_must_not_deny_it(self):
        rng, windows = np.random.default_rng(5), [0] * 48
        both, one = {"A": (4, 3, 2), "B": (4, 12, 2)}, {"A": (4, 3, 2)}
        for moves, speaks, seen, sure in (({}, one, ["A"], True), (both, both, ["A", "B"], True),
                                          (both, one, ["A"], False)):
            looked = [((t - 1, t + 1, voice, None), grid, mouth) for (t, voice, grid), (_, _, mouth) in zip(
                self.rows(rng, moves), self.rows(rng, speaks))]
            answer, doubts = people._judge("la cámara 1", windows, looked, {"A": "Ana", "B": "Bruno"}, False)
            self.assertEqual((people._verdict(answer)[0], not doubts), (seen, sure), doubts)
        self.assertIn("la boca y el resto", doubts[0])
        # Without faces in most of the stretches, the picture decides.
        looked = [(w, grid, mouth if n < 9 else None) for n, (w, grid, mouth) in enumerate(looked)]
        answer, _ = people._judge("la cámara 1", windows, looked, {"A": "Ana", "B": "Bruno"}, False)
        self.assertEqual(people._verdict(answer)[0], ["A", "B"])

    def test_voices_that_never_meet_cannot_be_compared(self):
        rng = np.random.default_rng(1)
        rows = [(t + 9000 * (v == "B"), v, g) for t, v, g in self.rows(rng, {"A": (4, 4, 2)})]
        self.assertEqual(people._compare(rows, "AB"), {})

    def test_stretches_have_one_voice_and_spread_over_the_episode(self):
        activity = {"A": [(0, 10), (10.5, 20), (50, 60), (90, 99)], "B": [(18, 30), (60.2, 80)]}
        solo = people._solo(activity, 100)
        self.assertEqual(solo["A"], [(0, 17.6), (50, 59.8), (90, 99)])
        self.assertEqual(solo["B"], [(20.4, 30), (60.4, 80)])
        part = {"offset": 5.0, "duration": 90.0, "scale": 1.0}
        files = people._recording({"parts": [part]}, 100)
        rows = people._windows(solo, activity, files, 4)
        self.assertEqual(sorted(w[2] for w in rows), ["A"] * 4 + ["B"] * 4)
        self.assertTrue(all(5 <= a < b <= 95 for a, b, _, _ in rows))
        self.assertTrue(any(a > 85 for a, _, v, _ in rows if v == "A"))
        self.assertEqual({w[2] for w in rows[:2]}, {"A", "B"})

    def test_what_needs_no_pictures(self):
        info = {"videos": [{"label": "x", "parts": [{"offset": 0.0, "duration": 9.0, "scale": 1.0}]}], "duracion": 9.0}
        two = dict(info, videos=info["videos"] * 2)
        self.assertTrue(people.deduce(info, master(speech(turns=1)))["sure"])
        for info, words in ((two, {}), (two, {"A": [("A", 1, 2)]}), (dict(info, videos=[]), speech(turns=1))):
            result = people.deduce(info, master(words))
            self.assertFalse(result["sure"])
            self.assertTrue(result["why"].endswith("."))


class Window(unittest.TestCase):
    VOICES = [{"id": "A", "label": "Ana", "microphone": "Micro 1"}, {"id": "B", "label": "Voz 2", "microphone": "Mesa"}]

    def setUp(self):
        import customtkinter as ctk

        try:
            self.app = ctk.CTk()
        except tk.TclError as error:
            self.skipTest(f"No hay pantalla: {error}")
        self.app.withdraw()
        self.failures, self.answers = [], []
        self.app.report_callback_exception = lambda *args: self.failures.append(args)
        self.addCleanup(self.close)

    def close(self):
        if self.app:
            for name in self.app.tk.splitlist(self.app.tk.call("after", "info")):
                self.app.tk.call("after", "cancel", name)  # The library leaves some that complain later.
            self.app.destroy()
            self.app = None
        self.assertEqual(self.failures, [])
        self.wait(lambda: not self.readers(), update=False)

    @staticmethod
    def readers():
        return [thread for thread in threading.enumerate() if thread.name == "preguntar-camaras"]

    def wait(self, condition, seconds=10, update=True):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            if update:
                self.app.update()
            time.sleep(0.01)

    def ask(self, guess, still=None, cameras=2):
        from PIL import Image

        from camera_people_ui import CameraQuestion

        info = {"videos": [{"label": f"cam{i}", "parts": [{"offset": 0.0, "duration": 60.0, "scale": 1.0}]}
                           for i in range(cameras)], "duracion": 60.0}
        self.asked = []

        def picture(camera, t, stop, width):
            self.asked.append((camera["label"], t))
            return Image.new("RGB", (width, width * 9 // 16), "teal")

        patcher = patch.object(people, "still", still or picture)
        patcher.start()
        self.addCleanup(patcher.stop)
        return CameraQuestion(self.app, info, self.VOICES, guess, self.answers.append)

    def test_the_proposal_is_marked_and_can_be_corrected(self):
        guess = {"cameras": [["A"], []], "sure": False, "why": "La cámara 2 no se mueve más con ninguna voz.",
                 "evidence": [{"camera": 0, "scores": {}, "margin": 0, "moments": [[12.0, "A"], [30.0, "B"]]}]}
        window = self.ask(guess)
        self.assertEqual(window.answer, [["A"], []])
        self.assertIn("Voz 2 no sale en ninguna cámara", window.warning.cget("text"))
        self.assertIn("habla Ana", window.captions[0].cget("text"))
        self.wait(lambda: all(p.cget("text") == "" for p in window.pictures))
        window.another(0)
        self.wait(lambda: ("cam0", 30.0) in self.asked and window.pictures[0].cget("text") == "")
        window.marks[0]["A"].toggle()
        self.assertEqual(window.accept_button.cget("state"), "disabled")
        window.accept()
        self.assertEqual(self.answers, [])
        window.everyone(1)
        window.accept_button.invoke()
        window.dismiss()
        self.assertEqual(self.answers, [[[], ["A", "B"]]])
        self.app.update()

    def test_closing_while_pictures_are_read(self):
        started = threading.Event()

        def slow(camera, t, stop, width):
            started.set()
            while not stop():
                time.sleep(0.01)

        window = self.ask([["A"], ["B"]], slow, cameras=5)
        self.wait(started.is_set)
        window.dismiss()
        self.assertEqual(self.answers, [None])
        self.wait(lambda: not self.readers())
        started.clear()
        self.ask([], slow)
        self.wait(started.is_set)
        self.close()  # The app closes with the question open: nobody is left to answer.
        self.assertEqual(self.answers, [None])

    def test_a_picture_that_cannot_be_read(self):
        def broken(*_):
            raise OSError("sin disco")

        window = self.ask([["A"], ["B"]], broken)
        self.wait(lambda: all("No se puede leer" in p.cget("text") for p in window.pictures))
        self.assertEqual(window.accept_button.cget("state"), "normal")


if __name__ == "__main__":
    unittest.main()
