"""Several sequences in one XML for Premiere, and the 9:16 version."""

import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import editorial_montaje as montage
import timeline_exchange as xml
from test_angles_export import changes, episode


def short(*ranges):
    doc = montage.new_document({}, 90.0)
    for a, b in ranges:
        doc, _ = montage.add_clip(doc, a, b)
    return doc


class ManyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "Shorts.xml"
        self.info = episode()
        self.rows = [
            {"name": "Uno & medio", "document": short((10, 15), (30, 36)), "shots": changes((0, 0), (12, 1), end=90),
             "marks": [{"t": 31, "prompt": "Idea"}]},
            {"name": "Dos", "document": short((50, 58)), "shots": changes((0, 1), end=90), "marks": []},
            {"name": "Tres", "document": short((10, 14), (2, 5)), "shots": (), "marks": ()}]

    def write(self, **options):
        xml.write_many(self.target, self.info, self.rows, **options)
        return ET.parse(self.target).getroot()

    def test_one_project_holds_every_sequence(self):
        root = self.write()
        self.assertEqual((root.tag, root.get("version")), ("xmeml", "5"))
        self.assertEqual([child.tag for child in root], ["project"])
        self.assertEqual(root.findtext("project/name"), "Shorts")
        found = root.findall("project/children/sequence")
        self.assertEqual([s.findtext("name") for s in found], ["Uno & medio", "Dos", "Tres"])
        self.assertEqual([int(s.findtext("duration")) for s in found], [11 * 25, 8 * 25, 7 * 25])
        self.assertEqual([len(s.findall("marker")) for s in found], [1, 0, 0])

    def test_ids_are_unique_and_each_file_is_defined_once_before_its_references(self):
        root = self.write()
        for tag in ("sequence", "clipitem"):
            ids = [e.get("id") for e in root.iter(tag)]
            self.assertEqual(len(ids), len(set(ids)), tag)
        defined, used = {}, set()
        for file in root.iter("file"):
            if len(file):
                self.assertNotIn(file.get("id"), defined)
                defined[file.get("id")] = file.findtext("pathurl")
            else:
                self.assertIn(file.get("id"), defined)
                used.add(file.get("id"))
        self.assertEqual(len(set(defined.values())), len(defined))
        self.assertTrue(used)

    def test_each_sequence_is_the_one_exported_alone(self):
        """Only the ids and where each file is defined may change."""
        def shape(sequence):
            for item in sequence.iter():
                item.attrib.pop("id", None)
                item.text, item.tail = (item.text or "").strip(), None
            for item in sequence.iter("clipitem"):
                item.remove(item.find("file"))
            return ET.tostring(sequence)

        together = self.write().findall("project/children/sequence")
        for row, sequence in zip(self.rows, together):
            alone = xml.xmeml(xml.plan(self.info, row["document"], marks=row["marks"], shots=row["shots"]), row["name"])
            self.assertEqual(shape(sequence), shape(ET.fromstring(alone).find("sequence")))

    def resize(self, **sizes):
        for path, (source, _) in self.info["_sources"].items():
            if source["video"]:
                width, height = sizes[Path(path).name]
                source["video"] = dict(source["video"], display_width=width, display_height=height)
        return sizes

    def test_a_camera_of_another_size_fits_the_frame_as_in_the_render(self):
        self.resize(A=(1920, 1080), B1=(3840, 2160), B2=(1280, 720), C1=(1080, 1920), C2=(1440, 1080))
        alone = ET.fromstring(xml.xmeml(xml.plan(self.info, shots=changes((0, 0), (20, 1), (50, 2), end=90)), "Episodio"))
        seen = {}
        for clip in [c for root in (self.write(), alone) for c in root.iter("clipitem")]:
            scales = [float(p.findtext("value")) for e in clip.iter("effect") if e.findtext("effectid") == "basic"
                      for p in e.findall("parameter") if p.findtext("parameterid") == "scale"]
            self.assertEqual(seen.setdefault(clip.findtext("name"), scales), scales)
        # Without a scale, Premiere shows every clip at its own size.
        self.assertEqual(seen, {"A": [], "B1": [50], "B2": [150], "C1": [56.25], "C2": [], "Mic 1": [], "Mic 2": []})

    def test_vertical_fills_the_height_of_each_camera(self):
        sizes = self.resize(A=(1920, 1080), B1=(3840, 2160), B2=(3840, 2160), C1=(1080, 1920), C2=(1440, 1080))
        plain, root = self.write(), self.write(vertical=True)
        seen = {}
        for sequence, before in zip(*(r.findall("project/children/sequence") for r in (root, plain))):
            size = sequence.find("media/video/format/samplecharacteristics")
            self.assertEqual((size.findtext("width"), size.findtext("height")), ("1080", "1920"))
            for clip in sequence.findall("media/video/track/clipitem"):
                (effect,) = [e for e in clip.iter("effect") if e.findtext("effectid") == "basic"]
                values = {p.findtext("parameterid"): p for p in effect.findall("parameter")}
                seen[clip.findtext("name")] = float(values["scale"].findtext("value"))
                self.assertEqual([values["center"].findtext("value/" + tag) for tag in ("horiz", "vert")], ["0", "0"])
            self.assertFalse([e for e in sequence.findall("media/audio//effect") if e.findtext("effectid") == "basic"])
            # The same frames of the same files, on the same track.
            times = [[(c.findtext("name"), *(c.findtext(t) for t in ("start", "end", "in", "out", "enabled")))
                      for c in s.iter("clipitem")] for s in (before, sequence)]
            self.assertEqual(*times)
        for name, scale in seen.items():
            width, height = sizes[name]
            self.assertAlmostEqual(scale, 100 * max(1080 / width, 1920 / height), places=4)
            self.assertGreaterEqual(round(width * scale / 100, 2), 1080)
            self.assertGreaterEqual(round(height * scale / 100, 2), 1920)
        self.assertAlmostEqual(seen["A"], 177.7778, places=3)

    def test_errors_and_cancel_keep_the_previous_delivery(self):
        self.target.write_text("Anterior")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            self.write(cancel=cancel)
        with self.assertRaisesRegex(ValueError, "No hay secuencias"):
            xml.write_many(self.target, self.info, [])
        with self.assertRaisesRegex(ValueError, ".xml"):
            xml.write_many(self.target.with_suffix(".fcpxml"), self.info, self.rows)
        self.assertEqual(self.target.read_text(), "Anterior")


if __name__ == "__main__":
    unittest.main()
