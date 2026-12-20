import copy
import tempfile
import unittest
from pathlib import Path

from test_projects import fixture

import editorial_layers
import editorial_montaje
import editorial_trims
import sequence_retime
from editorial_io import read_json


class Reprojection(unittest.TestCase):
    def setUp(self):
        self.master = fixture()
        self.master["media"]["path"] = "/tmp/old.tseq"
        self.fp = self.master["media"]["fingerprint"]
        self.old = {
            "sequence_fp": self.fp,
            "pistas": [
                {"source_index": i, "source_fp": self.fp, "delta": 0} for i in range(2)
            ],
        }
        self.new = copy.deepcopy(self.old)
        self.new.update(
            sequence_fp=dict(self.fp, hash_muestreado="updated"),
            duracion=24,
            path="Secuencia.tseq",
            sequence={
                "tracks": [{"kind": "audio"}, {"kind": "audio", "sample": [12, 16]}]
            },
        )
        self.new["pistas"][1].update(offset=11, scale=1.0001, delta=11)
        self.master["tracks"]["B"]["diarization"] = {
            "turns": [{"start": 1, "end": 2, "speaker_id": "B-1"}]
        }

    def test_affine_projection_and_overlap_rebuilt(self):
        result = sequence_retime.reproject(self.master, self.old, self.new, "digest")
        b = result["tracks"]["B"]
        self.assertAlmostEqual(b["words"][0]["t_ini"], 12.0001)
        self.assertAlmostEqual(b["diarization"]["turns"][0]["end"], 13.0002)
        self.assertAlmostEqual(b["laughter"][0]["t_fin"], 19.0008)
        self.assertAlmostEqual(b["arousal"][0]["t_ini"], 11)
        self.assertEqual(b["sample"], [12, 16])
        self.assertEqual(result["conversation"]["overlap_groups"], [])
        self.assertEqual(result["conversation"]["utterances"][1], b["utterances"][0])
        self.assertEqual(self.master["tracks"]["B"]["words"][0]["t_ini"], 1)
        self.new["pistas"][1]["source_index"] = 0
        with self.assertRaises(ValueError):
            sequence_retime.reproject(self.master, self.old, self.new, "digest")

    def test_retain_decisions_on_sequence_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.new["path"] = str(root / "Secuencia.tseq")
            store = editorial_layers.LayerStore(root / "old", self.master)
            layer = editorial_layers.new_layer(self.master, "Revisar")
            layer["items"] = [editorial_layers.new_item(2, 4)]
            store.save(layer)
            trims = editorial_trims.new_document(self.fp, 12)
            editorial_trims.add_cut(trims, 1, 2)
            trims["cuts"][0]["accepted"] = True
            doc, _ = editorial_montaje.add_clip(
                editorial_montaje.new_document(self.fp, 12), 3, 6
            )
            state = {"processed": True, "marks": [], "trims": trims, "order": ["autor"]}
            sequence_retime.publish_edits(self.old, self.new, state, store, None, doc)
            folder = root / "editorial"
            master = read_json(folder / "Secuencia.editorial.master.json")
            self.assertEqual(master["chat_origin"], store.source_digest)
            self.assertTrue(state["reused"])
            self.assertEqual(
                editorial_layers.LayerStore(folder, master).visible()[0]["items"],
                layer["items"],
            )
            self.assertTrue(
                read_json(folder / "views/trims.json")["cuts"][0]["accepted"]
            )
            self.assertEqual(
                read_json(folder / "views/montaje.json")["clips"][0]["source_ini"], 3
            )
