import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import editorial_montaje as montage
import timeline_exchange as xml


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
