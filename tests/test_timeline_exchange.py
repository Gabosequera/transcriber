import random
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import editorial_montaje as montage
import medios
import timeline_exchange as xml
from editorial_angles import Shot


def fixture(fps):
    video = {"display_width": 1920, "display_height": 1080, "fps": fps}
    files = [str(Path(f"Cámara & {i}.mov").resolve()) for i in range(2)]
    mic = str(Path("Mic.wav").resolve())
    return {
        "path": "test.tseq",
        "video": video,
        "videos": [{"duration": 14400}, {"duration": 14399}],
        "duracion": 14400,
        "pistas": [{"delta": 2, "duracion": 14398}],
        "sequence": {
            "camera": 0,
            "tracks": [
                {"path": files[0], "kind": "video", "label": 'V "1"', "stream": 0},
                {
                    "path": files[1],
                    "kind": "video",
                    "label": "V2",
                    "stream": 0,
                    "offset": 1,
                },
                {
                    "path": mic,
                    "kind": "audio",
                    "label": "Mic",
                    "stream": 0,
                    "offset": 2,
                },
            ],
        },
        "_sources": {
            **{
                p: (
                    {
                        "video": video,
                        "duracion": 14400,
                        "pistas": [],
                        "timecode": "10:00:00:00",
                    },
                    None,
                )
                for p in files
            },
            mic: ({"video": None, "duracion": 14398, "pistas": [{"canales": 1}]}, None),
        },
    }


class Exchange(unittest.TestCase):
    def test_ntsc_over_four_hours(self):
        for fps, n in [(23.976, 24000), (29.97, 30000), (59.94, 60000)]:
            plan = xml.plan(fixture(fps))
            self.assertEqual(plan["fps"], Fraction(n, 1001))
            self.assertEqual(plan["duration"], round(14400 * n / 1001))
            root = ET.fromstring(xml.xmeml(plan, "Prueba"))
            self.assertEqual(root.findtext("./sequence/rate/ntsc"), "TRUE")
            self.assertEqual(root.findtext("./sequence/rate/timebase"), str(n // 1000))
            fcp = ET.fromstring(xml.fcpxml(plan, "Prueba"))
            self.assertEqual(
                fcp.find("resources/format").get("frameDuration"), f"1001/{n}s"
            )

    def test_mapped_ranges_markers_and_real_files(self):
        cuts = {"cuts": [{"enabled": True, "t_ini": 5, "t_fin": 10}]}
        marks = [
            {"t": 7, "prompt": "eliminado"},
            {"t_ini": 12, "t_fin": 14, "prompt": "idea & contexto"},
        ]
        data = xml.plan(fixture(25), cuts=cuts, marks=marks)
        for export in (xml.xmeml, xml.fcpxml):
            result = export(data, 'Un "test" & más')
            self.assertNotIn(".tseq", result)
            self.assertNotIn("eliminado", result)
            self.assertIn("C%C3%A1mara%20%26%200.mov", result)
            ET.fromstring(result)
        root = ET.fromstring(xml.xmeml(data, "test"))
        self.assertEqual(len(root.findall(".//video/track")), 2)
        self.assertEqual(len(root.findall(".//audio/track")), 1)
        self.assertEqual(root.findtext(".//file/timecode/string"), "10:00:00:00")
        self.assertEqual(root.findtext(".//marker/in"), "175")
        mic = root.findall("./sequence/media/audio/track/clipitem")
        self.assertEqual(
            [(c.findtext("start"), c.findtext("in")) for c in mic],
            [("50", "0"), ("125", "200")],
        )
        self.assertEqual(len(root.findall(".//pathurl")), 3)
        self.assertEqual(
            ET.fromstring(xml.fcpxml(data, "test")).find(".//marker").get("value"),
            "idea & contexto",
        )

    def test_cut_edge_marks_are_not_doubled_and_ranges_survive_reordering(self):
        doc = montage.new_document({}, 14400)
        doc, _ = montage.add_clip(doc, 6, 10)
        doc, _ = montage.add_clip(doc, 2, 6)
        doc, _ = montage.add_clip(doc, 6, 10)
        marks = [{"t": 6, "prompt": "justo"}, {"t_ini": 4, "t_fin": 8, "prompt": "larga"},
                 {"t": 10, "prompt": "fin"}, {"t_ini": 4, "t_fin": 6, "prompt": "antes"}]
        result = xml.plan(fixture(25), doc, marks=marks)["markers"]
        self.assertEqual([a for a, b, title in result if title == "justo"], [0, 200])
        self.assertEqual([(a, b) for a, b, title in result if title == "larga"],
                         [(0, 50), (150, 200), (200, 250)])
        self.assertEqual([a for a, b, title in result if title == "antes"], [150])
        self.assertNotIn("fin", [title for a, b, title in result])

    def test_every_channel_of_every_track_reaches_premiere(self):
        # Importado en Premiere 2027: el número cuenta canales del archivo. Con el de la pista, la segunda voz de un
        # video de OBS salía como el canal derecho de la primera, y de un micro estéreo solo llegaba el izquierdo.
        def audio(*files):
            source = lambda widths: {"video": None, "duracion": 10, "pistas": [{"canales": n} for n in widths]}
            lanes = [{"kind": "audio", "number": n, "pieces": [
                {"source": source(widths), "stream": stream, "path": f"/{n}-{i}.wav", "name": "Voz", "start": i * 25, "end": i * 25 + 25,
                 "in": 0, "scale": Fraction(1), "enabled": True} for i, (widths, stream) in enumerate(pieces)]} for n, pieces in enumerate(files)]
            root = ET.fromstring(xml.xmeml({"fps": Fraction(25), "video": {}, "duration": 50, "markers": [], "tracks": lanes}, "x"))
            ids = [c.get("id") for c in root.iter("clipitem")]
            self.assertEqual(len(ids), len(set(ids)))
            for file in (f for f in root.iter("file") if len(f)):  # De una pista más ancha, Premiere solo encuentra el primer canal.
                self.assertLessEqual(max(int(n.text) for n in file.findall("media/audio/channelcount")), 2)
            return [(t.get("currentExplodedTrackIndex"), [int(c.findtext("sourcetrack/trackindex")) for c in t.findall("clipitem")])
                    for t in root.findall(".//audio/track")]

        obs = [2, 2]
        self.assertEqual(audio([(obs, 0)], [(obs, 1)]), [("0", [1]), ("1", [2]), ("0", [3]), ("1", [4])])
        self.assertEqual(audio([([1, 1], 0)], [([1, 1], 1)]), [(None, [1]), (None, [2])])
        self.assertEqual(audio([([4], 0)]), [(None, [1]), (None, [2]), (None, [3]), (None, [4])])
        self.assertEqual(audio([([1], 0), ([2], 0)]), [(None, [1, 1]), (None, [2])])  # Un micro que cambia a estéreo.

    def test_cancel_does_not_replace_a_previous_delivery(self):
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / "Secuencia.xml"
            target.write_text("Anterior")
            with self.assertRaises(InterruptedError):
                xml.write(target, fixture(25), cancel=cancel)
            self.assertEqual(target.read_text(), "Anterior")

    def test_per_camera_formats_and_recorded_timecode(self):
        info = fixture(25)
        video = next(iter(info["_sources"].values()))[0]
        video.update(frame_rate="30000/1001", timecode="01:00:00;00")
        cuts = {"cuts": [{"enabled": True, "t_ini": 0, "t_fin": 2}]}
        data = xml.plan(info, cuts=cuts)
        x = ET.fromstring(xml.xmeml(data, "NTSC"))
        self.assertEqual(x.findtext(".//file/timecode/frame"), "107892")
        self.assertEqual(x.findtext(".//file/timecode/displayformat"), "DF")
        f = ET.fromstring(xml.fcpxml(data, "NTSC"))
        asset = f.find("resources/asset")
        fmt = f.find(f"resources/format[@id='{asset.get('format')}']")
        self.assertEqual(fmt.get("frameDuration"), "1001/30000s")
        self.assertEqual(asset.get("start"), f"{107892 * 1001}/30000s")
        clip = f.find(".//asset-clip")
        self.assertEqual(clip.get("start"), f"{(107892 + 60) * 1001}/30000s")
        self.assertEqual(clip.get("tcFormat"), "DF")
        self.assertEqual(clip.get("offset"), "0/25s")
        self.assertEqual(xml.source_origin("00:01:00;04", xml.rate(59.94)), 3600)
        self.assertEqual(xml.source_origin("00:10:00;00", xml.rate(59.94)), 35964)
        with self.assertRaises(ValueError):
            xml.source_origin("00:01:00;00", xml.rate(29.97))

    def test_camera_switch_and_gap(self):
        doc = montage.new_document({}, 14400)
        doc, _ = montage.add_clip(doc, 60, 62)
        doc, _ = montage.add_clip(doc, 10, 14, at=3)
        doc["clips"][1]["camera"] = 1
        data = xml.plan(fixture(30), doc)
        v1, v2, mic = data["tracks"]
        self.assertEqual([p["enabled"] for p in v1["pieces"]], [True, False])
        self.assertEqual([p["enabled"] for p in v2["pieces"]], [False, True])
        self.assertEqual(mic["pieces"][1]["start"], 90)
        self.assertEqual(v2["pieces"][1]["in"], 9)
        self.assertEqual(data["duration"], 210)

    def test_timecode_is_non_drop_at_real_frame_count(self):
        self.assertEqual(montage._timecode(3600, 29.97), "00:59:56:12")
        self.assertEqual(montage._timecode(3600, 23.976), "00:59:56:10")

    def test_slightly_irregular_cameras_mean_their_standard_rate(self):
        ntsc = Fraction(24000, 1001)
        for value in ("630762000/26309473", 23.975, 23.976, "24000/1001"):
            self.assertEqual(xml.rate(value), ntsc)
        self.assertEqual([xml.rate(v) for v in (24, 25, "30/1", 29.97, 50, 12)],
                         [24, 25, 30, Fraction(30000, 1001), 50, 12])
        self.assertEqual(medios.nominal_rate("630762000/26309473", "24000/1001"), "24000/1001")

    def test_a_variable_camera_keeps_its_place_as_first_and_as_second(self):
        self.assertEqual([medios.nominal_rate(v, "30/1") for v in ("240000/1001", "15000/1001", "12/1", "28/1")],
                         ["240000/1001", "15000/1001", "12/1", "28/1"])
        ranges = [(0, 7.3), (900, 1000.111), (7000, 7100)]
        cuts = {"cuts": [{"enabled": True, "t_ini": a, "t_fin": b} for a, b in ranges]}
        for average, grid in (("1967/66", "30000/1001"), ("24420/991", "25/1")):  # A phone that skips 1 % or 17 %.
            for camera in (0, 1):
                with self.subTest(average=average, camera=camera):
                    info = fixture(25)
                    clocks = [medios.nominal_rate(average, "30/1"), "25/1"][::-1 if camera else 1]
                    info["frame_rate"] = clocks[0]
                    for n, row in enumerate(info["sequence"]["tracks"][:2]):
                        source, prints = info["_sources"][row["path"]]
                        info["_sources"][row["path"]] = dict(source, frame_rate=clocks[n], timecode=None), prints
                    self.assertIn(grid, clocks)
                    root = ET.fromstring(xml.xmeml(xml.plan(info, cuts=cuts), "Móvil"))
                    rate = root.find("sequence/rate")
                    fps = int(rate.findtext("timebase")) * (Fraction(1000, 1001) if rate.findtext("ntsc") == "TRUE" else 1)
                    for track, row in zip(root.findall(".//video/track"), info["sequence"]["tracks"]):
                        for clip, start in zip(track.findall("clipitem"), (7.3, 1000.111, 7100)):
                            self.assertAlmostEqual(float(int(clip.findtext("in")) / fps) + row.get("offset", 0), start,
                                                   delta=float(1 / fps))

    def test_a_label_outside_the_grid_of_a_variable_camera_does_not_stop_the_export(self):
        info = fixture(25)
        path = info["sequence"]["tracks"][1]["path"]
        source, prints = info["_sources"][path]
        cuts = {"cuts": [{"enabled": True, "t_ini": 0, "t_fin": 7}]}

        def export(writer, label, fps):  # The phone declares 30, and its average is written at 25.
            row = dict(source, video=dict(source["video"], fps=fps), frame_rate="25/1", timecode=label)
            return ET.fromstring(writer(xml.plan(dict(info, _sources={**info["_sources"], path: (row, prints)}), cuts=cuts), "Móvil"))

        for label, string, start in (("01:00:00:27", "00:00:00:00", 0), ("01:00:00;27", "00:00:00:00", 0),
                                     ("01:00:00:03", "01:00:00:03", 90003)):
            with self.subTest(label=label):
                self.assertEqual(export(xml.xmeml, label, 26.167).findall(".//file/timecode/string")[1].text, string)
                root = export(xml.fcpxml, label, 26.167)
                self.assertEqual(root.findall(".//asset")[1].get("start"), f"{start}/25s")
                clip = root.findall(".//asset-clip")[1]
                self.assertEqual((clip.get("start"), clip.get("tcFormat")), (f"{start + 150}/25s", "NDF"))
        for writer in (xml.xmeml, xml.fcpxml):  # In a file of constant rate it is still an error.
            self.assertRaisesRegex(ValueError, "fuera de rango", export, writer, "01:00:00:27", 25.0)

    def episode(self):
        """Two microphones as the clock, a camera with drift and another split across two files."""
        info = fixture("630762000/26309473")
        info.update(duracion=4000.0, pistas=[{"delta": 0, "duracion": 4000.0}] * 2)
        names = [str(Path(n).resolve()) for n in ("A.mov", "B1.mp4", "B2.mp4", "Gabe.wav", "Mami.wav")]
        clocks = [(-9.4383, .99999), (-23.1416, 1), (1672.0749, 1), (0, 1), (0, 1)]
        lengths = [4384.9, 1695.1935, 2500.0, 4000.0, 4000.0]
        info["sequence"] = {"camera": 0, "program": 4000.0, "tracks": [
            dict(path=n, kind="video" if i < 3 else "audio", label=Path(n).stem, stream=0, offset=o, scale=s,
                 **({"group": "cam-b"} if i in (1, 2) else {})) for i, (n, (o, s)) in enumerate(zip(names, clocks))]}
        part = [dict(path=n, label=Path(n).stem, offset=o, scale=s, duration=d * s)
                for n, (o, s), d in zip(names, clocks, lengths)]
        info["videos"] = [dict(part[0], parts=part[:1]), dict(part[1], parts=part[1:3])]
        info["_sources"] = {n: ({
            "video": {"fps": 29.97 if i in (1, 2) else 23.975} if i < 3 else None, "duracion": d,
            "frame_rate": (None, "30000/1001", "30000/1001")[i] if i < 3 else None,
            "pistas": [{"canales": 1}]}, None) for i, (n, d) in enumerate(zip(names, lengths))}
        return info

    def test_cameras_around_a_transcribed_episode(self):
        cuts = {"cuts": [{"enabled": True, "t_ini": a, "t_fin": b} for a, b in ((0, 192.2), (1900.013, 2100.4))]}
        plan = xml.plan(self.episode(), cuts=cuts)
        root = ET.fromstring(xml.xmeml(plan, "Episodio"))
        fps = Fraction(24000, 1001)
        lanes = {k: root.findall(f"./sequence/media/{k}/track") for k in ("video", "audio")}
        self.assertEqual([len(lanes["video"]), len(lanes["audio"])], [2, 2])
        self.assertFalse(root.findall(".//filter"), "No clip needs a speed change")
        split = lanes["video"][1].findall("clipitem")
        self.assertEqual([c.findtext("name") for c in split], ["B1", "B2", "B2"])
        self.assertEqual({c.findtext("enabled") for c in split}, {"FALSE"})
        end = root.findtext("./sequence/duration")
        for track in lanes["video"] + lanes["audio"]:
            clips = track.findall("clipitem")
            self.assertEqual(clips[0].findtext("start"), "0")
            self.assertEqual(clips[-1].findtext("end"), end)
            for a, b in zip(clips, clips[1:]):
                self.assertEqual(a.findtext("end"), b.findtext("start"))

        def source(track, frame):
            """Program time shown by a track on a frame, according to the XML alone."""
            for clip in track.findall("clipitem"):
                start, stop, first = (int(clip.findtext(k)) for k in ("start", "end", "in"))
                if start <= frame < stop:
                    # Premiere ignores the rate of the clip and counts on the clock of the sequence.
                    base = fps
                    row = next(r for r in rows if r["label"] == clip.findtext("name"))
                    return row["offset"] + float(first / base + (frame - start) / fps) * row["scale"]

        self.assertEqual({c.findtext("rate/timebase") for c in root.iter("clipitem")}, {"24"})
        self.assertEqual({f.findtext("name"): f.findtext("rate/timebase") for f in root.iter("file") if len(f)},
                         {"A.mov": "24", "B1.mp4": "30", "B2.mp4": "30", "Gabe.wav": "24", "Mami.wav": "24"})
        rows = self.episode()["sequence"]["tracks"]
        clips = lanes["audio"][0].findall("clipitem")
        self.assertAlmostEqual(source(lanes["audio"][0], 0), 192.2, delta=.022)
        for clip in clips:
            a, b = int(clip.findtext("start")), int(clip.findtext("end"))
            for frame in (a, (a + b) // 2, b - 1):
                voice = source(lanes["audio"][0], frame)
                self.assertEqual(voice, source(lanes["audio"][1], frame))
                for track in lanes["video"]:
                    self.assertAlmostEqual(source(track, frame), voice, delta=float(1 / fps))
        ET.fromstring(xml.fcpxml(plan, "Episodio"))
        self.assertNotIn("timeMap", xml.fcpxml(plan, "Episodio"))

    def test_each_clip_starts_where_the_previous_one_ends(self):
        # Many cuts add up floats, and half a frame used to fall on a different side at each edge.
        rnd = random.Random(5)
        for fps in ("24000/1001", "24", "25", "30000/1001", "30", "50", "60"):
            info = dict(fixture(fps), duracion=1800.0)
            for case in range(6):
                cuts, t = [(5.224, 7.99), (12.226, 14.77), (21.96, 22.51)] if not case else [], 30.0
                while t < 1760:
                    a = round(t + rnd.uniform(4, 30), 3)
                    t = round(a + rnd.uniform(.2, 8), 3)
                    cuts.append((a, t))
                data = xml.plan(info, None, {"cuts": [{"enabled": True, "t_ini": a, "t_fin": b} for a, b in cuts]})
                for lane in data["tracks"]:
                    edges = [(p["start"], p["end"]) for p in lane["pieces"]]
                    self.assertEqual([b for _, b in edges], [*(a for a, _ in edges[1:]), data["duration"]], (fps, case))

    def test_a_drift_under_one_frame_keeps_the_speed(self):
        # Premiere starts a retimed clip one frame late: worse than the 17 ms it would correct here.
        info = self.episode()
        info["sequence"]["camera"] = 1
        info["video"] = dict(info["video"], fps="30000/1001")
        plan = xml.plan(info, cuts={"cuts": [{"enabled": True, "t_ini": a, "t_fin": b}
                                             for a, b in ((0, 192.2), (1900.013, 2100.4))]})
        self.assertEqual(plan["fps"], Fraction(30000, 1001))
        self.assertFalse(ET.fromstring(xml.xmeml(plan, "B")).findall(".//filter"))

    def test_a_visible_drift_still_corrects_the_speed(self):
        info = self.episode()
        info["sequence"]["tracks"][0]["scale"] = 1.0005
        root = ET.fromstring(xml.xmeml(xml.plan(info), "Deriva"))
        self.assertEqual(len(root.findall(".//video/track[1]//filter")), 1)
        self.assertFalse(root.findall(".//audio//filter"))

    def test_shots_enable_cameras_and_leave_the_microphones_alone(self):
        shots = [Shot(0, 300, 0, "voice"), Shot(300, 1700, 1, "voice"), Shot(1700, 2500, 0, "hold"),
                 Shot(2500, 4000, 1, "voice")]
        cuts = {"cuts": [{"enabled": True, "t_ini": a, "t_fin": b} for a, b in ((0, 192.2), (1900.013, 2100.4))]}
        plain, plan = xml.plan(self.episode(), cuts=cuts), xml.plan(self.episode(), cuts=cuts, shots=shots)
        self.assertEqual(plain["tracks"][2:], plan["tracks"][2:])
        self.assertEqual((plain["duration"], plain["markers"]), (plan["duration"], plan["markers"]))
        a, b = plan["tracks"][:2]
        self.assertEqual([p["enabled"] for p in a["pieces"]], [True, False, True, True, False])
        # The second camera changes file at 1672, in the middle of its shot.
        self.assertEqual([(p["name"], p["enabled"]) for p in b["pieces"]],
                         [("B1", False), ("B1", True), ("B2", True), ("B2", False), ("B2", False), ("B2", True)])
        for lane in (a, b):
            self.assertEqual(lane["pieces"][0]["start"], 0)
            self.assertEqual(lane["pieces"][-1]["end"], plan["duration"])
            for one, two in zip(lane["pieces"], lane["pieces"][1:]):
                self.assertEqual(one["end"], two["start"])

    def test_a_shot_too_short_to_drift_keeps_its_speed(self):
        info = self.episode()
        info["sequence"]["tracks"][0]["scale"] = 1.0005
        plan = xml.plan(info, shots=[Shot(0, 3000, 1, "voice"), Shot(3000, 3010, 0, "voice"),
                                     Shot(3010, 4000, 1, "voice")])
        # Each piece starts in sync, so only the long ones need to correct the clock.
        self.assertEqual([p["scale"] for p in plan["tracks"][0]["pieces"]], [1.0005, 1.0, 1.0005])
        with self.assertRaisesRegex(ValueError, "cámara ausente"):
            xml.plan(info, shots=[Shot(0, 4000, 2, "voice")])
