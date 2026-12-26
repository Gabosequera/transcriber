import copy
import tempfile
import unittest
from pathlib import Path

from test_projects import fixture

import codex_podcast
import draft_edits
import editorial_layers
import editorial_montaje
import editorial_shorts
import editorial_trims
import sequence_retime
import voice_review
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

    def test_reordered_microphones_and_camera_keep_their_sources(self):
        for info in [self.old, self.new]:
            for i, track in enumerate(info["pistas"]):
                track.update(source_path=f"/tmp/mic{i}.wav", source_index=0)
        self.new["pistas"].reverse()
        self.new["sequence"]["tracks"].reverse()
        self.assertTrue(sequence_retime.carries_speech(self.master, self.old, self.new))
        result = sequence_retime.reproject(self.master, self.old, self.new, "digest")
        self.assertEqual(result["tracks"]["B"]["stream_index"], 0)
        self.assertEqual(result["tracks"]["B"]["sample"], [12, 16])
        self.assertEqual(result["tracks"]["A"]["stream_index"], 1)
        self.new["pistas"].pop()
        self.assertFalse(sequence_retime.carries_speech(self.master, self.old, self.new))

        self.old["videos"] = [{"path": "one"}, {"path": "two"}]
        self.new["videos"] = [{"path": "new"}, {"path": "two"}, {"path": "one"}]
        doc = {"clips": [{"camera": 0}, {"camera": 1}, {}]}
        mapped = sequence_retime.remap_angles(doc, self.old, self.new)
        self.assertEqual(mapped["clips"], [{"camera": 2}, {"camera": 1}, {}])
        self.assertEqual(doc["clips"][0]["camera"], 0)
        self.new["videos"].pop()
        with self.assertRaisesRegex(ValueError, "cámara"):
            sequence_retime.remap_angles(doc, self.old, self.new)

    def test_retain_decisions_on_sequence_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.new["path"] = str(root / "Secuencia.tseq")
            store = editorial_layers.LayerStore(root / "old", self.master)
            voices = voice_review.Review(store.root, self.master)
            voices.save({"B-w-0": voice_review.voice_name("Sol")})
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
            moved = voice_review.Review(folder, master)
            self.assertEqual(moved.edits, voices.edits)
            self.assertEqual(moved.lanes["B"].at(12.5)["voice"], "@Sol")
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

    def test_adding_cameras_moves_no_decision_and_keeps_drafts_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, track in enumerate(self.old["pistas"]):
                track.update(source_path=f"/tmp/mic{i}.wav", source_index=0, offset=0, scale=1)
            self.master["media"]["duration"] = 24
            new = dict(copy.deepcopy(self.old), path=str(root / "Secuencia.tseq"), duracion=24,
                       sequence_fp=dict(self.fp, hash_muestreado="con cámaras"),
                       videos=[{"path": "a.mov", "parts": [{"path": "a.mov"}]}],
                       sequence={"program": 24, "tracks": [{"kind": "audio"}, {"kind": "audio"}, {"kind": "video"}]})
            store = editorial_layers.LayerStore(root / "old", self.master)
            zones = editorial_layers.new_layer(self.master, "Zonas")
            zones["items"] = [editorial_layers.new_item(2, 4)]
            store.save(zones)
            trims = editorial_trims.new_document(self.fp, 24)
            editorial_trims.add_cut(trims, 1, 2)
            editorial_trims.add_cut(trims, 20, 24)
            digest = codex_podcast.speech(self.master)
            basis = codex_podcast.basis(digest, [], trims, {})
            marks = [{"id": "m0001", "tipo": "region", "t_ini": 3.0, "t_fin": 5.0, "prompt": "idea"}]
            state = {"processed": True, "marks": marks, "trims": trims, "order": [],
                     "drafts": (basis, {basis, "huella-antigua"})}
            before = {p: p.read_bytes() for p in (root / "old").rglob("*") if p.is_file()}
            sequence_retime.publish_edits(self.old, new, state, store, None, None)

            folder = root / "editorial"
            master = read_json(folder / "Secuencia.editorial.master.json")
            self.assertFalse(state["speech_moved"])
            for track, source in self.master["tracks"].items():
                self.assertEqual([(w["word_id"], w["t_ini"], w["t_fin"]) for w in master["tracks"][track]["words"]],
                                 [(w["word_id"], w["t_ini"], w["t_fin"]) for w in source["words"]])
            saved = read_json(folder / "views/trims.json")
            self.assertEqual([(c["t_ini"], c["t_fin"]) for c in saved["cuts"]], [(1, 2), (20, 24)])
            self.assertEqual(codex_podcast.basis(codex_podcast.speech(master), [], saved, {}), basis)
            self.assertIn("huella-antigua", codex_podcast.inherited(folder, basis))
            self.assertNotIn("huella-antigua", codex_podcast.inherited(folder, "otra edición"))
            self.assertEqual(read_json(root / "Secuencia.marcas.json")["marcas"][0]["t_ini"], 3)
            self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_adding_cameras_carries_the_draft_settings_and_the_shorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, track in enumerate(self.old["pistas"]):
                track.update(source_path=f"/tmp/mic{i}.wav", source_index=0, offset=0, scale=1)
            self.master["media"]["duration"] = 24
            self.old["videos"] = [{"path": "a.mov"}, {"path": "b.mov"}]
            new = dict(copy.deepcopy(self.old), path=str(root / "Secuencia.tseq"), duracion=24,
                       sequence_fp=dict(self.fp, hash_muestreado="con cámaras"),
                       videos=[{"path": "c.mov"}, {"path": "a.mov"}],
                       sequence={"program": 24, "tracks": [{"kind": "audio"}, {"kind": "audio"}, {"kind": "video"}]})
            store = editorial_layers.LayerStore(root / "old", self.master)
            views, moved = root / "old/views", root / "editorial/views"
            speech = codex_podcast.speech(self.master)
            draft_edits.save(views / "draft-edits.json", draft_edits.with_keep(draft_edits.new(speech), "w2-3", True))
            shorts = editorial_shorts.new_document(self.fp, 24, [(1, 2)])
            shorts["shorts"] = [{"short_id": "short-001", "title": "Uno", "segments": [
                {"t_ini": 3, "t_fin": 6, "camera": 0}, {"t_ini": 8, "t_fin": 10, "camera": 1}, {"t_ini": 11, "t_fin": 13}]}]
            editorial_shorts.save(views / "shorts.json", shorts)
            before = {p: p.read_bytes() for p in views.iterdir()}
            trims = editorial_trims.new_document(self.fp, 24)
            basis = codex_podcast.basis(speech, [], trims, {})
            state = {"processed": True, "marks": [], "trims": trims, "order": [], "drafts": (basis, {basis})}
            sequence_retime.publish_edits(self.old, new, dict(state), store, None, None)
            self.assertEqual(draft_edits.load(moved / "draft-edits.json", speech)["edits"], {"w2-3": {"keep": True}})
            saved = editorial_shorts.load(moved / "shorts.json", fingerprint=new["sequence_fp"], duration=24)
            self.assertEqual([s.get("camera") for s in saved["shorts"][0]["segments"]], [1, None, None])
            self.assertFalse(editorial_shorts.stale(saved, [(1, 2)]))
            self.assertEqual({p: p.read_bytes() for p in before}, before)

            # Un archivo dañado no impide importar, y unas palabras movidas dejan sin valor los ajustes.
            (views / "shorts.json").write_text('{"schema": "editorial-shorts/1"}')
            new["path"], lost = str(root / "otra/Secuencia.tseq"), dict(state)
            for track in new["pistas"]:
                track["offset"] = 1.0
            sequence_retime.publish_edits(self.old, new, lost, store, None, None)
            self.assertEqual(lost["lost"], ["shorts"])
            self.assertFalse(any((root / "otra/editorial/views" / n).exists() for n in ("shorts.json", "draft-edits.json")))

    def test_a_moved_voice_does_not_carry_drafts(self):
        self.assertTrue(sequence_retime.speech_moved(self.master, self.old, self.new))
        same = copy.deepcopy(self.old)
        self.assertFalse(sequence_retime.speech_moved(self.master, self.old, same))
