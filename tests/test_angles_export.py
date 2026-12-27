"""The camera director on its way out: timelines for the editor and rendered programs."""

import json
import random
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import editorial_angles as angles
import editorial_montaje as montage
import media_sequence as sequence
import medios
import podcast_export as export
import timeline_exchange as xml
from editorial_angles import Shot
from editorial_trims import kept_segments

RATES = ("24000/1001", "25", "30000/1001")


def changes(*rows, end):
    """Shots from (start, camera)."""
    return [Shot(a, b, camera, "voice") for (a, camera), (b, _) in zip(rows, [*rows[1:], (end, None)])]


def disabled(*ranges):
    return {"cuts": [{"enabled": True, "t_ini": a, "t_fin": b} for a, b in ranges]}


def episode(rate="25", length=90.0, gap=.0002):
    """Camera A for the whole episode, B split across two files and C with a hole in the middle."""
    clips = [("A", -3.4383, .99999, 100.0, None), ("B1", -1.25, 1, 41.257, "b"), ("B2", 40.007 + gap, 1, 60.0, "b"),
             ("C1", 5.013, 1, 20.0, "c"), ("C2", 41.3, 1, 30.0, "c"), ("Mic 1", 0, 1, length, None),
             ("Mic 2", 2.0, 1, length - 2, None)]
    rows, parts, sources = [], [], {}
    video = {"fps": rate, "display_width": 1920, "display_height": 1080}
    for name, offset, scale, duration, group in clips:
        path = str(Path(name).resolve())
        picture = not name.startswith("Mic")
        rows.append(dict(path=path, kind="video" if picture else "audio", label=name, stream=0, offset=offset,
                         scale=scale, **({"group": group} if group else {})))
        sources[path] = ({"video": video if picture else None, "duracion": duration,
                          "frame_rate": rate if picture else None, "pistas": [{"canales": 1}]}, None)
        if picture:
            parts.append(dict(path=path, label=name, offset=offset, scale=scale, duration=duration * scale))
    return {"path": "test.tseq", "video": video, "frame_rate": rate, "duracion": length,
            "videos": [dict(group[0], parts=group) for group in (parts[:1], parts[1:3], parts[3:])],
            "pistas": [{"delta": 0, "duracion": length}, {"delta": 2.0, "duracion": length - 2}],
            "sequence": {"camera": 0, "program": length, "tracks": rows}, "_sources": sources}


def lanes(root, kind="video"):
    return [[(int(c.findtext("start")), int(c.findtext("end")), int(c.findtext("in")), c.findtext("name"),
              c.findtext("enabled") == "TRUE") for c in track.findall("clipitem")]
            for track in root.findall(f"./sequence/media/{kind}/track")]


def on_screen(root):
    """Cameras enabled on every frame, according to the XML alone."""
    frames = [[] for _ in range(int(root.findtext("./sequence/duration")))]
    for camera, clips in enumerate(lanes(root)):
        for start, end, _, _, enabled in clips:
            for f in range(start, end) if enabled else ():
                frames[f].append(camera)
    return frames


class TimelineTests(unittest.TestCase):
    def xml(self, info, *args, **options):
        return ET.fromstring(xml.xmeml(xml.plan(info, *args, **options), "Prueba"))

    def check(self, info, stretches, shots, *args, **options):
        """Every rule of the export, frame by frame. `stretches` are (program, start, end, own camera)."""
        fps = xml.rate(info["frame_rate"])
        plain, root = self.xml(info, *args, **options), self.xml(info, *args, shots=shots, **options)
        sound = [ET.tostring(r.find("./sequence/media/audio")) for r in (plain, root)]
        self.assertEqual(*sound)
        for tag in ("duration", "marker"):
            self.assertEqual(*([ET.tostring(e) for e in r.findall(f"./sequence/{tag}")] for r in (plain, root)))

        def pictures(root):
            return [{f for start, end, *_ in clips for f in range(start, end)} for clips in lanes(root)]

        recorded = pictures(root)
        self.assertEqual(recorded, pictures(plain))
        borders = {xml.frames(t, fps) for at, a, b, _ in stretches for t in (at, at + b - a)}
        rows = {row["label"]: row for row in info["sequence"]["tracks"]}
        screen = on_screen(root)
        for at, a, b, own in stretches:
            # A clip of Montaje, which comes in `args`, does not open or close with a flash.
            pieces = [(a, b, own)] if own is not None else angles.split(shots, a, b, shortest=.6 if args else 0)
            first, last = xml.frames(at, fps), xml.frames(at + b - a, fps)
            for f in range(first, last):
                t = a - at + float((f + Fraction(1, 2)) / fps)
                chosen = next(n for start, _, n in reversed(pieces) if start <= t)
                self.assertEqual(len(screen[f]), int(any(f in r for r in recorded)), f)
                # A single frame left by a cut goes to the shot next to it.
                if f in recorded[chosen] and first < f < last - 1:
                    self.assertEqual(screen[f], [chosen], (f, t))
            for clips in lanes(root):
                ends = {name: start for start, _, _, name, _ in clips}
                for start, end, begin, name, _ in clips:
                    offset, scale = sequence.timing(rows[name])
                    # Every division starts in sync with the microphone, within the rounding of a frame.
                    # The first and last clips of a file cannot read beyond it.
                    limit = 1.01 if not begin or start == ends[name] else .51
                    for f, margin in ((start, limit), (end - 1, 1.01)) if first <= start < last else ():
                        shown = offset + float((begin + f - start) / fps) * scale
                        heard = float((xml.frames(a, fps) + f - first) / fps)
                        self.assertAlmostEqual(shown, heard, delta=margin / float(fps))
        for clips in lanes(root):
            for one, two in zip(clips, clips[1:]):
                if one[1] == two[0] and one[1] not in borders:
                    self.assertFalse(one[3:] == two[3:], "Useless edit")
        ET.fromstring(xml.fcpxml(xml.plan(info, *args, shots=shots, **options), "Prueba"))
        return root

    def random_shots(self, rng, length, extra=()):
        points = sorted({round(rng.uniform(.3, length - .3), 3) for _ in range(30)} | set(extra))
        points = [p for p, after in zip(points, [*points[1:], length]) if after - p >= .2]
        camera, rows = 0, [(0.0, 0)]
        for p in points:
            camera = (camera + rng.choice((1, 2))) % 3
            rows.append((p, camera))
        return changes(*rows, end=length)

    def test_random_shots_and_cuts_on_every_frame(self):
        for seed in range(12):
            rng, info = random.Random(seed), episode(RATES[seed % 3])
            edges = {round(t, 3) for v in info["videos"] for _, *span in sequence.spans(v["parts"]) for t in span}
            shots = self.random_shots(rng, 90.0, [t for t in edges if 0 < t < 90] if seed % 2 else ())
            cuts = disabled(*((t, t + round(rng.uniform(.1, 5), 3)) for t in (3.017, 21.4, 39.98, 60.5, 85.0)))
            stretches, at = [], 0.0
            for a, b in kept_segments([(c["t_ini"], c["t_fin"]) for c in cuts["cuts"]], 0, 90.0, min_keep=0):
                stretches.append((at, a, b, None))
                at += b - a
            with self.subTest(seed=seed):
                self.check(info, stretches, shots, cuts=cuts, marks=[{"t": 30, "prompt": "Idea"}])

    def test_montage_clips_follow_the_shots_unless_they_have_a_camera(self):
        for seed, rate in enumerate(RATES):
            info, shots = episode(rate), self.random_shots(random.Random(seed), 90.0)
            doc = montage.new_document({}, 90.0)
            for a, b, at in ((50, 58, 0), (10.01, 30.5, 9), (50, 58, 40)):
                doc, _ = montage.add_clip(doc, a, b, at=at)
            doc["clips"][1]["camera"] = 2
            stretches = [(0, 50, 58, None), (9, 10.01, 30.5, 2), (40, 50, 58, None)]
            root = self.check(info, stretches, shots, doc)
            # Camera C stops recording at 25.013 and another one takes its place.
            f = xml.frames(9 + 27 - 10.01, xml.rate(rate))
            self.assertEqual(len(on_screen(root)[f]), 1)
            self.assertNotEqual(on_screen(root)[f], [2])

    def test_the_join_of_two_files_is_not_a_flash_of_another_camera(self):
        info = episode("50", gap=.04)
        root = self.xml(info, shots=changes((0, 0), (10, 1), (60, 0), end=90))
        shown = on_screen(root)
        runs = [[shown[0], 1]]
        for now in shown[1:]:
            if now == runs[-1][0]:
                runs[-1][1] += 1
            else:
                runs.append([now, 1])
        self.assertEqual([camera for camera, _ in runs], [[0], [1], [0], [1], [0]])
        self.assertGreaterEqual(min(n for _, n in runs), 50)

    def test_two_cameras_split_at_once_do_not_leave_black(self):
        # From 15 to 20 there is nothing. After that, the first one to return stays, without flashes.
        recorded = [[(0, 10), (20, 100)], [(0, 15), (22, 100)]]
        for chosen, rows in ((1, [(0, 20, 1), (20, 47, 0), (47, 100, 1)]), (0, [(0, 10, 0), (10, 15, 1), (15, 100, 0)])):
            self.assertEqual(xml.visible([(0, 100, chosen)], recorded, 25, 0), rows)

    def test_a_change_only_cuts_the_cameras_involved(self):
        info = episode()
        root = self.xml(info, cuts=disabled((60, 90)), shots=changes((0, 0), (10, 1), (50, 0), end=90))
        a, b, c = lanes(root)
        self.assertEqual([(p[0], p[1], p[4]) for p in a], [(0, 250, True), (250, 1250, False), (1250, 1500, True)])
        # The join of the two files falls inside the shot and stays on screen.
        self.assertEqual([(p[0], p[1], p[3], p[4]) for p in b],
                         [(0, 250, "B1", False), (250, 1000, "B1", True), (1000, 1250, "B2", True),
                          (1250, 1500, "B2", False)])
        self.assertEqual([(p[3], p[4]) for p in c], [("C1", False), ("C2", False)])

    def test_the_rest_of_a_shot_next_to_a_cut_is_not_a_flash(self):
        for left in (.01, .03, .05):  # Zero or one frame of camera 1 before the cut.
            shots = changes((0, 0), (20 - left, 1), (30, 2), (30.01, 0), end=90)
            root = self.xml(episode(), cuts=disabled((20, 28)), shots=shots)
            screen = on_screen(root)
            self.assertEqual({tuple(s) for s in screen[:500]}, {(0,)}, left)
            self.assertEqual(screen[500:550], [[1]] * 50)
            self.assertEqual({tuple(s) for s in screen[550:]}, {(0,)})

    def test_a_camera_that_ends_gives_way_to_its_neighbours(self):
        # C has picture from 5.013 to 25.013. A frame of difference is not a flash of a third camera.
        root = self.xml(episode(), shots=changes((0, 0), (4.98, 2), (25.06, 1), end=90))
        order = [s for s, before in zip(on_screen(root), [None, *on_screen(root)]) if s != before]
        self.assertEqual(order, [[0], [2], [1]])

    def test_director_off_and_missing_cameras(self):
        for writer in (xml.xmeml, xml.fcpxml):
            info, cuts = episode(RATES[0]), disabled((10, 20))
            before = writer(xml.plan(info, cuts=cuts), "Prueba")
            for shots in ((), [], None):
                self.assertEqual(writer(xml.plan(info, cuts=cuts, shots=shots), "Prueba"), before)
            # The camera of the monitor all the time is what the export did without shots.
            self.assertEqual(writer(xml.plan(info, cuts=cuts, shots=changes((0, 0), end=90)), "Prueba"), before)
        with self.assertRaisesRegex(ValueError, "cámara ausente"):
            xml.plan(info, shots=changes((0, 0), (10, 3), end=90))

    def test_long_episodes_are_quick(self):
        import time

        info = episode(length=4320.0)
        info["videos"] = info["videos"] * 2
        for video in info["videos"]:
            video["parts"] = [dict(p, duration=4400.0 if p is video["parts"][-1] else p["duration"])
                              for p in video["parts"]]
        tracks = info["sequence"]["tracks"]
        again = [dict(r, group=(r.get("group") or "a") + "2") for r in tracks[:5]]
        info["sequence"]["tracks"] = tracks[:5] + again + tracks[5:]
        rng = random.Random(1)
        points = sorted(rng.sample(range(1, 4320), 599))
        shots = changes((0, 0), *((float(p), rng.randrange(6)) for p in points), end=4320)
        start = time.perf_counter()
        data = xml.plan(info, cuts=disabled(*((70 * k + 5, 70 * k + 9) for k in range(60))), shots=shots)
        self.assertLess(time.perf_counter() - start, .5)
        self.assertEqual(len(data["tracks"]), 8)


PALETTE = {"red": 0, "lime": 1, "yellow": 1, "blue": 2}
COLORS = {"red": (255, 0, 0), "lime": (0, 255, 0), "yellow": (255, 255, 0), "blue": (0, 0, 255), None: (0, 0, 0)}


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
class RenderTests(unittest.TestCase):
    """Solid colours: red for camera 0, lime and yellow for the two files of 1, blue for 2, from 3 to 9 s."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def project(self, rate="30000/1001", *, gap=0, length=12.0):
        root = self.root / rate.replace("/", "-")
        root.mkdir()

        def run(source, name, *codec):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, *codec, str(root / name)],
                           check=True, **medios.flags_subprocess())
            return root / name

        def camera(color, seconds, size="64x48"):
            return run(f"color={color}:size={size}:rate={rate}:d={seconds}", color + ".mov",
                       "-c:v", "mpeg4", "-q:v", "2")

        files = [camera("red", 12.5), camera("lime", 5.98), camera("yellow", 7), camera("blue", 6, "96x48"),
                 run("sine=frequency=440:sample_rate=48000:duration=12", "Mic.wav")]
        rows = sequence.collect(files)
        for row, offset in zip(rows, (-.25, -1, 4.98 + gap, 3, 0)):
            row.update(offset=offset, scale=1.0)
        rows[1]["group"] = rows[2]["group"] = "cam"
        path = root / "Secuencia.tseq"
        path.write_text(json.dumps({"schema": sequence.SCHEMA, "tracks": rows, "camera": 0, "program": length}))
        info = medios.inspeccionar(path)
        master = {"schema": "editorial-master/1", "project": {"name": "demo"},
                  "media": {"duration": round(length, 3), "fingerprint": medios.fingerprint(path)},
                  "conversation": {"utterances": [], "clean_utterance_ids": []}, "tracks": {}}
        (root / "master.json").write_text(json.dumps(master))
        return path, info, root / "master.json", master["media"]["fingerprint"]

    def colors(self, file):
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(file), "-map", "0:v", "-vf", "scale=1:1",
                                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], **medios.flags_subprocess())
        return [min(COLORS, key=lambda n: sum(abs(a - b) for a, b in zip(COLORS[n], raw[i:i + 3])))
                for i in range(0, len(raw), 3)]

    def sound(self, file):
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a", "-f", "s32le", "-"],
                                       **medios.flags_subprocess())

    def test_program_changes_camera_without_touching_the_sound(self):
        import editorial_io
        import editorial_trims

        # Blue ends at 9 s, right in the middle of its shot. The join of camera 1 falls at 4.98.
        shots = changes((0, 0), (1.5, 1), (3.2, 2), (4.0, 1), (6.02, 0), (8, 2), (9.7, 1), (11, 0), end=12)
        for rate in RATES:
            path, info, master, fingerprint = self.project(rate)
            fps = Fraction(rate)
            trims = editorial_trims.new_document(fingerprint, 12.0)
            editorial_trims.add_cut(trims, 2.21, 2.957)
            editorial_trims.add_cut(trims, 6.5, 7.013)
            options = dict(trims=trims, fmt="prores")
            plain = export.export_plan(master, None, path, self.root / "out", **options)
            directed = export.export_plan(master, None, path, self.root / "out", shots=shots, **options)
            entries = [editorial_io.read_json(folder / "exports.json")["files"][0] for folder in (plain, directed)]
            self.assertEqual(entries[0]["segments"], entries[1]["segments"])
            self.assertEqual(self.sound(plain / "001.mov"), self.sound(directed / "001.mov"))
            before, after = self.colors(plain / "001.mov"), self.colors(directed / "001.mov")
            self.assertEqual(len(before), len(after))
            self.assertEqual(set(before), {"red"})
            # The same shots in the XML, frame by frame.
            root = ET.fromstring(xml.xmeml(xml.plan(info, cuts=trims, shots=shots), "Prueba"))
            self.assertEqual([[PALETTE.get(c)] for c in after], on_screen(root))
            at = lambda t: round(Fraction(str(t)) * fps)
            for t, left, right in ((1.5, "red", "lime"), (3.2 - .747, "lime", "blue"), (4 - .747, "blue", "lime"),
                                   (4.98 - .747, "lime", "yellow"), (6.02 - .747, "yellow", "red"),
                                   (9 - 1.26, "blue", "yellow"), (11 - 1.26, "yellow", "red")):
                f = next(f for f in range(at(t) - 1, at(t) + 2) if after[f] != after[f - 1])
                self.assertEqual((after[f - 1], after[f]), (left, right), (rate, t))
            with self.assertRaises(FileExistsError):
                export.export_plan(master, None, path, self.root / "out", shots=list(shots), **options)
            other = export.export_plan(master, None, path, self.root / "out",
                                       shots=changes((0, 0), (5, 1), end=12), **options)
            self.assertNotIn(other, (plain, directed))

    def test_short_rests_and_gaps_between_files_match_the_timeline(self):
        """A rest of less than a tenth between two cuts, a gap in camera 1 and a length with many decimals."""
        import editorial_trims

        shots = changes((0, 0), (3.5, 1), (7.5, 0), (9.013, 2), (10, 1), end=11.0304567)
        for rate in ("25", "50"):
            path, info, master, fingerprint = self.project(rate, gap=.4, length=11.0304567)
            trims = editorial_trims.new_document(fingerprint, info["duracion"])
            for a, b in ((1, 2), (2.06, 3), (6, 7), (7.09, 8), (8.01, 8.5), (10.5, 11.03)):
                editorial_trims.add_cut(trims, a, b)
            folder = export.export_plan(master, None, path, self.root / "out", trims=trims, fmt="prores", shots=shots)
            root = ET.fromstring(xml.xmeml(xml.plan(info, cuts=trims, shots=shots), "Prueba"))
            frames, seconds = self.colors(folder / "001.mov"), xml.Program(info, trims).stretches[-1]
            self.assertEqual([[PALETTE.get(c)] for c in frames], on_screen(root))
            self.assertAlmostEqual(len(frames) / float(Fraction(rate)), seconds[0] + seconds[2] - seconds[1], delta=.5 / int(rate))
            self.assertIn("red", frames[frames.index("lime"):frames.index("yellow")])  # The other camera covers the gap.

    def test_a_split_camera_without_shots_has_no_black_frame_at_the_join(self):
        import editorial_trims

        files = [self.root / "lime.mov", self.root / "yellow.mov", self.root / "Mic.wav"]
        for file, seconds in zip(files, (1.88, 2.4)):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={file.stem}:size=64x48:rate=25:d={seconds}",
                            "-c:v", "mpeg4", "-q:v", "2", str(file)], check=True, **medios.flags_subprocess())
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", str(files[2])], check=True,
                       **medios.flags_subprocess())
        rows = sequence.collect(files)
        for row, offset in zip(rows, (-.4877, 1.3923, 0.0)):  # The second file starts at frame 34.8.
            row.update(offset=offset, scale=1.0)
        rows[0]["group"] = rows[1]["group"] = "cam"
        path = self.root / "Partida.tseq"
        path.write_text(json.dumps({"schema": sequence.SCHEMA, "tracks": rows, "camera": 0, "program": 3.0}))
        info = medios.inspeccionar(path)
        master = self.root / "master.json"
        master.write_text(json.dumps({
            "schema": "editorial-master/1", "project": {"name": "demo"}, "tracks": {},
            "media": {"duration": info["duracion"], "fingerprint": info["sequence_fp"]},
            "conversation": {"utterances": [], "clean_utterance_ids": []}}))
        cuts = editorial_trims.new_document(info["sequence_fp"], info["duracion"])
        editorial_trims.add_cut(cuts, 2.5, 2.8)
        doc, _ = montage.add_clip(montage.new_document(info["sequence_fp"], info["duracion"]), .5, 2.5)
        for folder in (export.export_plan(master, None, path, self.root / "out", trims=cuts, fmt="prores"),
                       export.export_montage(master, doc, path, self.root / "out", fmt="prores")):
            frames = self.colors(next(folder.glob("*.mov")))
            self.assertEqual(list(dict.fromkeys(frames)), ["lime", "yellow"])

    def test_the_sound_of_the_cameras_never_leaves(self):
        """It is a guide for the sync. Only the tracks of the sequence reach a timeline or a render."""
        import editorial_trims

        def run(*args):
            subprocess.run(["ffmpeg", "-v", "error", *args], check=True, **medios.flags_subprocess())

        def tone(frequency):
            return ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=4"]

        files = [self.root / "red.mov", self.root / "blue.mov", self.root / "Mic.wav"]
        for file in files[:2]:
            run("-f", "lavfi", "-i", f"color={file.stem}:size=64x48:rate=25:d=4", *tone(1500), "-c:v", "mpeg4",
                "-c:a", "pcm_s16le", str(file))
        run(*tone(300), str(files[2]))
        path, info = sequence.publish(sequence.collect(files), self.root, "Guías")
        master = self.root / "master.json"
        master.write_text(json.dumps({
            "schema": "editorial-master/1", "project": {"name": "demo"}, "tracks": {},
            "media": {"duration": info["duracion"], "fingerprint": info["sequence_fp"]},
            "conversation": {"utterances": [], "clean_utterance_ids": []}}))
        cuts = editorial_trims.new_document(info["sequence_fp"], info["duracion"])
        editorial_trims.add_cut(cuts, 1, 2)
        doc, _ = montage.add_clip(montage.new_document(info["sequence_fp"], info["duracion"]), 2, 3.5)
        shots = changes((0, 0), (2.5, 1), end=4)

        for suffix in (".xml", ".fcpxml"):
            xml.write(self.root / ("solo" + suffix), info, cuts=cuts, shots=shots)
        xml.write_many(self.root / "varias.xml", info, [{"name": "S", "document": doc, "shots": shots, "marks": []}] * 2)
        for name in ("solo", "varias"):
            clips = ET.parse(self.root / (name + ".xml")).findall(".//media/audio/track/clipitem")
            self.assertEqual({c.findtext("name") for c in clips}, {"Mic"})
        self.assertEqual({(c.get("name"), c.get("srcEnable")) for c in ET.parse(self.root / "solo.fcpxml").iter("asset-clip")},
                         {("red", "video"), ("blue", "video"), ("Mic", "audio")})

        options = dict(fmt="prores", shots=shots)
        for folder in (export.export_plan(master, None, path, self.root / "out", trims=cuts, **options),
                       export.export_montage(master, doc, path, self.root / "out", **options)):
            (movie,) = folder.glob("*.mov")
            self.assertEqual(len(medios.inspeccionar(movie)["pistas"]), 1)
            heard = [subprocess.run(["ffmpeg", "-v", "info", "-i", str(movie), "-af", f"{band},volumedetect", "-f", "null",
                                     "-"], capture_output=True, text=True, check=True, **medios.flags_subprocess()).stderr
                     for band in ("bandpass=f=300:w=60", "bandpass=f=1500:w=60")]
            mic, camera = (float(text.split("mean_volume:")[1].split()[0]) for text in heard)
            self.assertGreater(mic, -30)
            self.assertLess(camera, mic - 25)

    def test_blocks_start_on_their_own_clock(self):
        from test_podcast import plan_for

        path, info, master, _ = self.project()
        plan = plan_for(json.loads(master.read_text()), [0, 5.51, 12.0])
        shots = changes((0, 1), (4, 2), (7.3, 0), (10, 1), end=12)
        folder = export.export_plan(master, plan, path, self.root / "out", fmt="prores", shots=shots)
        first, second = self.colors(folder / "001.mov"), self.colors(folder / "002.mov")
        self.assertEqual(list(dict.fromkeys(first)), ["lime", "blue"])
        self.assertEqual(list(dict.fromkeys(second)), ["blue", "red", "yellow"])
        for frames, color, t in ((first, "blue", 4), (second, "red", 7.3 - 5.51), (second, "yellow", 10 - 5.51)):
            self.assertAlmostEqual(frames.index(color) / (30000 / 1001), t, delta=.04)

    def test_a_block_with_only_short_rests_is_left_out(self):
        import editorial_io
        import editorial_trims
        from test_podcast import plan_for

        path, info, master, fingerprint = self.project("25")
        plan = plan_for(json.loads(master.read_text()), [0, 3, 6, 9, 12.0])
        trims, log = editorial_trims.new_document(fingerprint, 12.0), []
        for a, b in ((3, 5.99), (6.06, 8.94)):  # 10 ms are left of the second block, and 60 at each end of the third.
            editorial_trims.add_cut(trims, a, b)
        folder = export.export_plan(master, plan, path, self.root / "out", trims=trims, fmt="prores", log_cb=log.append)
        files = editorial_io.read_json(folder / "exports.json")["files"]
        self.assertEqual([f["file"] for f in files], ["001.mov", None, None, "004.mov"])
        self.assertEqual(sum("queda vacío tras los recortes" in line for line in log), 2)

    def test_montage_render_and_timelines_agree(self):
        import editorial_io

        path, info, master, fingerprint = self.project()
        doc = montage.new_document(fingerprint, 12.0)
        for a, b, at in ((7, 11, 0), (1, 3.5, 4.5), (7, 11, 7)):
            doc, _ = montage.add_clip(doc, a, b, at=at)
        doc["clips"][2]["camera"] = 1
        shots = changes((0, 1), (2.1, 0), (3.1, 2), (8.02, 1), (10, 0), end=12)
        options = dict(fmt="prores", marks=[{"t": 8, "prompt": "Idea"}])
        plain = export.export_montage(master, doc, path, self.root / "out", **options)
        folder = export.export_montage(master, doc, path, self.root / "out", shots=shots, **options)
        self.assertEqual(self.sound(plain / "montaje.mov"), self.sound(folder / "montaje.mov"))
        frames, root = self.colors(folder / "montaje.mov"), ET.parse(folder / "montaje.xml").getroot()
        self.assertEqual(len(frames), len(self.colors(plain / "montaje.mov")))
        self.assertEqual([[PALETTE[c]] if c else [] for c in frames], on_screen(root))
        order = [c for c, before in zip(frames, [0, *frames]) if c != before]
        # The last 0.4 s of the second clip belong to a blue shot that has just begun: too short to be seen.
        self.assertEqual(order, ["blue", "yellow", "red", None, "lime", "red", "yellow"])
        self.assertIn('enabled="0"', (folder / "montaje.fcpxml").read_text())
        pieces = [editorial_io.read_json(f / "exports.json")["files"][0]["pieces"] for f in (plain, folder)]
        self.assertEqual(*pieces)
        again = export.export_montage(master, doc, path, self.root / "new", shots=None, **options)
        self.assertEqual(again.name, plain.name)

    def test_a_variable_camera_renders_on_the_grid_of_its_timelines(self):
        import editorial_io

        phone = self.root / "Móvil.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=30:d=7", "-f", "lavfi",
                        "-i", "sine=duration=7", "-vf", "select='mod(n,7)'", "-fps_mode", "vfr", "-c:v", "mpeg4", str(phone)],
                       check=True, **medios.flags_subprocess())
        path, info = sequence.publish(sequence.collect([phone]), self.root, "Móvil")
        doc, _ = montage.add_clip(montage.new_document(info["sequence_fp"], info["duracion"]), .5, 6.5)
        folder = export.export_montage(None, doc, path, self.root / "out", fmt="prores")
        self.assertEqual(editorial_io.read_json(folder / "exports.json")["warnings"], [])
        self.assertEqual(ET.parse(folder / "montaje.xml").findtext("sequence/duration"), "150")
        self.assertEqual(len(self.colors(folder / "montaje.mov")), 150)
        self.assertIn("00:00:00:12 00:00:06:12 00:00:00:00 00:00:06:00", (folder / "montaje.edl").read_text())

    def blocks(self, info, *edges):
        from test_podcast import plan_for

        master = self.root / "master.json"
        master.write_text(json.dumps({
            "schema": "editorial-master/1", "project": {"name": "demo"}, "tracks": {},
            "media": {"duration": info["duracion"], "fingerprint": medios.fingerprint(info["path"], info)},
            "conversation": {"utterances": [], "clean_utterance_ids": []}}))
        return master, plan_for(json.loads(master.read_text()), edges)

    def test_exact_copy_accepts_a_single_camera(self):
        red, blue = self.root / "red.mov", self.root / "blue.mov"
        for file in (red, blue):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={file.stem}:size=64x48:rate=25:d=2",
                            "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "mpeg4", "-c:a", "aac", str(file)],
                           check=True, **medios.flags_subprocess())
        path, info = sequence.publish(sequence.collect([red, blue]), self.root, "Copia")
        master, plan = self.blocks(info, 0, info["duracion"])
        end = info["duracion"]
        with self.assertRaisesRegex(ValueError, "no puede cambiar de cámara"):
            export.export_plan(master, plan, path, self.root / "out", fmt="copy",
                               shots=changes((0, 0), (1, 1), end=end))
        folder = export.export_plan(master, plan, path, self.root / "out", fmt="copy", shots=changes((0, 1), end=end))
        self.assertEqual(set(self.colors(next(folder.glob("001.*")))), {"blue"})

    def test_exact_copy_of_an_episode_with_one_file_keeps_its_container(self):
        sound = ["-f", "lavfi", "-i", "sine=duration=6"]
        for name, container, codec in (
                ("Coche.mp4", "mp4", ["-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:d=6", "-c:v", "mpeg4", "-bf", "2",
                                      "-g", "25", "-c:a", "aac"]),
                ("Solo.wav", "wav", []), ("Mezcla.flac", "mka", [])):  # The header of a copied FLAC keeps the old length.
            file = self.root / name
            subprocess.run(["ffmpeg", "-v", "error", *sound, *codec, str(file)], check=True, **medios.flags_subprocess())
            path, info = sequence.publish(sequence.collect([file]), self.root, file.stem)
            for source, data in ((file, medios.inspeccionar(file)), (path, info)):
                with self.subTest(source=Path(source).name):
                    master, plan = self.blocks(data, 0, 3.2, data["duracion"])
                    folder = export.export_plan(master, plan, source, self.root / f"out {Path(source).name}", fmt="copy")
                    self.assertEqual([f.name for f in sorted(folder.glob("00*"))], [f"001.{container}", f"002.{container}"])


class GraphTests(unittest.TestCase):
    def test_hundreds_of_shots_visit_each_frame_a_few_times(self):
        picture = [(f, f, f + 30, k % 3) for k, f in enumerate(range(0, 18000, 30))]
        script = export.filter_script([(0, 720)], 2, True, clock="25", picture=picture)
        self.assertLessEqual(max(int(n.split("[")[0]) for n in script.split("split=")[1:]), 15)
        self.assertIn("concat=n=600:v=1", script)
        self.assertIn("asplit=1[a0_0]", script)
        self.assertNotIn("nullsink", script)

    def test_hundreds_of_cuts_share_the_sound_in_groups_in_any_order(self):
        kept = [(float(k * 7 % 600), k * 7 % 600 + .5) for k in range(600)]
        script = export.filter_script(kept, 1, False, clock="25")
        self.assertLessEqual(max(int(n.split("[")[0]) for n in script.split("asplit=")[1:]), 25)
        trims = {tag: (int(a), int(b)) for tag, a, b in re.findall(r"\[(\w+)\]atrim=start_sample=(\d+):end_sample=(\d+)", script)}
        for group, tags in re.findall(r"\[(h\w+)\]atrim=[^,]+,asplit=\d+((?:\[\w+\])+)", script):
            begin, stop = trims[group]
            for tag in re.findall(r"\w+", tags):
                a, b = (begin + t for t in trims[tag])
                self.assertEqual((a, b), tuple(round(t * 48000) for t in kept[int(tag.split("_")[1])]))
                self.assertLessEqual(b, stop)


if __name__ == "__main__":
    unittest.main()
