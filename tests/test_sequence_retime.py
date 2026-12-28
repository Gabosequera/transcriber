import copy
import tempfile
import unittest
from pathlib import Path

from test_projects import fixture

import codex_podcast
import draft_edits
import editorial_angles
import editorial_layers
import editorial_montaje
import editorial_shorts
import editorial_trims
import marcas
import sequence_retime
import voice_review
from editorial_io import atomic_write_json, read_json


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

    def test_the_voices_to_correct_again_go_along_and_come_back(self):
        lost = [{"track": "A", "t": 4.0, "t_fin": 5.0, "voice": "Sol", "text": "eliminado"},
                {"track": "B", "t": 8.0, "t_fin": 9.0, "voice": "Sol", "text": "retorno"},
                {"track": "B", "t": 1.0, "voice": "Sol", "text": "inicio"}]
        camera = dict(copy.deepcopy(self.old), duracion=24, sequence={"tracks": [{"kind": "audio"}] * 2 + [{"kind": "video"}]},
                      sequence_fp=dict(self.fp, hash_muestreado="con cámara"), videos=[{"path": "a.mov"}])
        for name, new, moved in (("cámara", camera, lost), ("micro", self.new, [
                lost[0], {**lost[1], "t": 19.001, "t_fin": 20.001}, {**lost[2], "t": 12.0}])):
            for edits in ({}, {"B-w-0": "@Sol"}):
                with self.subTest(name, edits=edits), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    first = voice_review.Review(root / "antes", self.master)
                    first.lost = lost
                    first.save(edits)

                    def publish(old, info, master, source, folder):
                        info = dict(info, path=str(root / folder / "Secuencia.tseq"))
                        sequence_retime.publish_edits(old, info, {"processed": True, "marks": [], "trims": None, "order": []},
                                                      editorial_layers.LayerStore(source, master), None, None)
                        master = read_json(root / folder / "editorial/Secuencia.editorial.master.json")
                        return voice_review.Review(root / folder / "editorial", master)

                    there = publish(self.old, new, self.master, root / "antes", "despues")
                    self.assertEqual((there.edits, there.lost), (edits, moved))
                    # Deshacer el cambio publica otra sesión con las posiciones de antes.
                    back = publish(new, dict(self.old, duracion=24, sequence={"tracks": [{"kind": "audio"}] * 2}),
                                   there.base, root / "despues/editorial", "deshecho")
                    self.assertEqual((back.edits, back.lost), (edits, lost))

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

    def test_every_edit_goes_along_when_the_whole_episode_starts_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pictures = [{"path": "a.mov", "parts": [{"path": "a.mov", "offset": 0, "duration": 24}]}]
            self.old["videos"], context = pictures, editorial_layers.media_context(
                {"path": "Secuencia.tseq", "duracion": 24}, self.fp)
            new = dict(self.new, path=str(root / "Secuencia.tseq"), duracion=30, videos=pictures)
            store = editorial_layers.LayerStore(root / "old", context)
            zones = editorial_layers.new_layer(context, "Zonas")
            zones["items"] = [editorial_layers.new_item(2, 4)]
            store.save(zones)
            trims = editorial_trims.new_document(self.fp, 24)
            editorial_trims.add_cut(trims, 1, 2)
            montage, _ = editorial_montaje.add_clip(editorial_montaje.new_document(self.fp, 24), 3, 6)
            shorts = editorial_shorts.new_document(self.fp, 24, [(1, 2)])
            shorts["shorts"] = [{"short_id": "short-001", "title": "Uno", "segments": [{"t_ini": 3, "t_fin": 6}]}]
            editorial_shorts.save(root / "old/views/shorts.json", shorts)
            angles = editorial_angles.new_document(self.fp, 24, 1)
            angles["fixes"] = [{"t_ini": 5, "t_fin": 8, "camera": 0}]
            angles["people"] = {"A": {"source": [{"size": 1}, 0], "at": [[1, 2]]}}
            editorial_angles.save_document(root / "old/views/angles.json", angles)
            state = {"processed": False, "order": [], "marks": [{"id": "m0001", "tipo": "punto", "t": 7.0}],
                     "layers": store.visible(), "trims": trims, "position": 3.0, "loop": (1.0, 2.0), "view": [0.0, 5.0]}
            sequence_retime.shift(state, 6.0)
            self.assertEqual((state["position"], state["loop"], state["view"]), (9, [7, 8], [6, 5]))
            sequence_retime.publish_edits(self.old, new, state, store, None, montage)

            views = root / "editorial/views"
            self.assertEqual(read_json(root / "Secuencia.marcas.json")["marcas"][0]["t"], 13)
            saved = editorial_layers.LayerStore(root / "editorial", editorial_layers.media_context(new, new["sequence_fp"]))
            self.assertEqual(saved.visible()[0]["items"][0]["ranges"], [{"t_ini": 8, "t_fin": 10}])
            cuts, clips = read_json(views / "trims.json")["cuts"], read_json(views / "montaje.json")["clips"]
            self.assertEqual([(c["t_ini"], c["t_fin"]) for c in cuts], [(7, 8)])
            self.assertEqual([(c["source_ini"], c["source_fin"], c["seq_ini"]) for c in clips], [(9, 12, 0)])
            moved = read_json(views / "shorts.json")
            self.assertEqual((moved["program"]["cuts"], moved["shorts"][0]["segments"][0]["t_ini"]), ([[7, 8]], 9))
            moved = read_json(views / "angles.json")
            self.assertEqual(moved["fixes"], [{"t_ini": 11, "t_fin": 14, "camera": 0}])
            self.assertEqual(moved["people"]["A"], {"source": [{"size": 1}, 0], "at": [[7, 8]]})

    def test_without_the_first_voice_what_was_chosen_in_its_time_goes_and_the_rest_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pictures = [{"path": "a.mov", "parts": [{"path": "a.mov", "offset": 0, "duration": 24}]}]
            context = editorial_layers.media_context({"path": "Secuencia.tseq", "duracion": 24}, self.fp)
            self.old["videos"], store = pictures, editorial_layers.LayerStore(root / "old", context)
            new = dict(self.new, path=str(root / "Secuencia.tseq"), duracion=18, videos=pictures)
            angles = editorial_angles.new_document(self.fp, 24, 1)
            angles["fixes"] = [{"t_ini": a, "t_fin": b, "camera": 0} for a, b in ((1, 3), (4, 6.1), (6.5, 9), (12, 14))]
            editorial_angles.save_document(root / "old/views/angles.json", angles)
            shorts = editorial_shorts.new_document(self.fp, 24, [(1, 2), (8, 9)])
            shorts["shorts"] = [{"short_id": f"short-00{n}", "title": str(n), "segments": [
                {"t_ini": a, "t_fin": b} for a, b in rows]} for n, rows in enumerate((((2, 5),), ((3, 5), (10, 13))), 1)]
            editorial_shorts.save(root / "old/views/shorts.json", shorts)
            state = {"processed": False, "order": [], "marks": [], "trims": None, "lead": -6.0}
            sequence_retime.publish_edits(self.old, new, state, store, None, None)
            views = root / "editorial/views"
            self.assertEqual([(f["t_ini"], f["t_fin"]) for f in read_json(views / "angles.json")["fixes"]], [(0.5, 3), (6, 8)])
            saved = editorial_shorts.load(views / "shorts.json")
            self.assertEqual([(s["title"], [(p["t_ini"], p["t_fin"]) for p in s["segments"]]) for s in saved["shorts"]],
                             [("2", [(4, 7)])])
            self.assertNotIn("lost", state)
            self.assertEqual(state["gone"], "En el rato que desaparece había 1 short y parte de otro, y 2 planos "
                                            "corregidos. Eso solo queda en la versión anterior: Archivo → Recuperar versión.")
            # What only the last voice had goes the same way.
            state = {"processed": False, "order": [], "marks": [], "trims": None}
            new.update(path=str(root / "corta/Secuencia.tseq"), duracion=11)
            sequence_retime.publish_edits(self.old, new, state, store, None, None)
            saved = editorial_shorts.load(root / "corta/editorial/views/shorts.json")
            self.assertEqual([[(p["t_ini"], p["t_fin"]) for p in s["segments"]] for s in saved["shorts"]],
                             [[(2, 5)], [(3, 5), (10, 11)]])
            self.assertIn("había parte de 1 short, y 1 plano corregido. ", state["gone"])
            new.update(path=str(root / "igual/Secuencia.tseq"), duracion=24)
            state = {"processed": False, "order": [], "marks": [], "trims": None, "lead": 6.0}
            sequence_retime.publish_edits(self.old, dict(new, duracion=30), state, store, None, None)
            self.assertNotIn("gone", state)
            # The corrections that used a camera that was removed are told apart from the ones of the lost time.
            state = {"processed": False, "order": [], "marks": [], "trims": None}
            new.update(path=str(root / "otra/Secuencia.tseq"), videos=[{"path": "b.mov", "parts": [{"path": "b.mov"}]}])
            sequence_retime.publish_edits(self.old, new, state, store, None, None)
            self.assertEqual(read_json(root / "otra/editorial/views/angles.json")["fixes"], [])
            self.assertEqual(state["gone"], "4 planos corregidos usaban una cámara que ya no está. Eso solo queda en la "
                                            "versión anterior: Archivo → Recuperar versión.")
            self.old["videos"] = [*pictures, new["videos"][0]]
            angles.update(cameras=[[], []], fixes=[dict(f, camera=int(n == 3)) for n, f in enumerate(angles["fixes"])])
            editorial_angles.save_document(root / "old/views/angles.json", angles)
            state = {"processed": False, "order": [], "marks": [], "trims": None, "lead": -6.0}
            new.update(path=str(root / "dos/Secuencia.tseq"), duracion=18, videos=pictures)
            sequence_retime.publish_edits(self.old, new, state, store, None, None)
            self.assertEqual(state["gone"], "En el rato que desaparece había 1 short y parte de otro, y 2 planos "
                             "corregidos. 1 plano corregido usaba una cámara que ya no está. Eso solo queda en la "
                             "versión anterior: Archivo → Recuperar versión.")

    def test_a_transcribed_episode_goes_along_and_comes_back(self):
        lead, tracks = 11.695, [{"kind": "audio"}, {"kind": "audio"}, {"kind": "video"}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, track in enumerate(self.old["pistas"]):
                track.update(source_path=f"/tmp/mic{i}.wav", source_index=0, offset=0.123457, scale=1, delta=0.123457)
            self.old.update(path=str(root / "uno/Secuencia.tseq"), duracion=24, sequence={"tracks": tracks},
                            videos=[{"path": "a.mov", "parts": [{"path": "a.mov", "offset": 0, "duration": 24}]}])
            self.master["media"]["duration"] = 24
            new = dict(copy.deepcopy(self.old), path=str(root / "dos/Secuencia.tseq"), duracion=round(24 + lead, 6),
                       sequence_fp=dict(self.fp, hash_muestreado="antes"))
            for track in new["pistas"]:
                track.update(offset=0.123457 + lead, delta=0.123457 + lead)
            store = editorial_layers.LayerStore(root / "uno/editorial", self.master)
            zones = editorial_layers.new_layer(self.master, "Zonas")
            zones["items"] = [editorial_layers.new_item(2, 4)]
            store.save(zones)
            speech = codex_podcast.speech(self.master)
            away = {"otra colocación": {"edits": {"w1-2": {"t_ini": 3.0}}}}  # En su propio reloj, que nadie mueve.
            edits = {**draft_edits.with_range(draft_edits.new(speech), "w1-2", 3.5, 5.25), "away": away}
            draft_edits.save(store.root / "views/draft-edits.json", edits)
            trims = editorial_trims.new_document(self.fp, 24)
            editorial_trims.add_cut(trims, 0, 1.42)
            editorial_trims.add_cut(trims, 20, 24)
            montage, _ = editorial_montaje.add_clip(editorial_montaje.new_document(self.fp, 24), 3, 6)
            plan = {"schema": "editorial-chunks/1", "chunks": [{"chunk_id": "a", "t_ini": 0.0, "t_fin": 9.5},
                                                               {"chunk_id": "b", "t_ini": 9.5, "t_fin": 24.0}]}
            draft = {"id": "1", "created": "hoy", "_revision": 3, "_digest": "x", "status": "pending", "parent": "0",
                     "said": speech + "/voces", "basis": "b", "chat_stamp": [17, 558], "intervals": [[0.0, 1.42]],
                     "turn": {"options": {"region": [5.0, 60.0], "target_seconds": 51.5}},
                     "result": {"items": [{"first": 1, "last": 2}]}, "document": copy.deepcopy(trims),
                     "issues": [{"start": 4.0, "end": None, "numbers": [1, 2]}],
                     "changes": [{"numbers": [1], "previous": [None, [2.0, 3.0]], "ranges": [[2.5, 3.0]]}],
                     "pauses": {"pauses": [{"t_ini": 0.0, "t_fin": 1.77, "seconds": 1.77, "cut": {"remove": [0.0, 1.42]}}]}}

            def go(old, info, seconds, source, trims, montage, plan, draft):
                state = {"processed": True, "order": [], "marks": [{"id": "m0001", "tipo": "punto", "t": 7.0 + max(0, -seconds)}],
                         "layers": [], "trims": trims, "position": 3.0, "loop": None, "view": [0.0, 5.0],
                         "drafts": ("b", {"b"}), "draft": draft, "said": draft["said"]}
                sequence_retime.shift(state, seconds)
                sequence_retime.publish_edits(old, info, state, source, plan, montage)
                self.assertEqual((state["speech_moved"], state.get("lost")), (False, None))
                folder = Path(info["path"]).parent / "editorial"
                master = read_json(folder / "Secuencia.editorial.master.json")
                moved = state["later_draft"]
                self.assertEqual(moved["said"], codex_podcast.speech(master) + "/voces")
                self.assertFalse({"id", "created", "_revision", "_digest"} & set(moved))
                return editorial_layers.LayerStore(folder, master), moved

            def seen(source):
                views, load = source.root / "views", lambda name: read_json(source.root / "views" / name)
                words = [(w["t_ini"], w["t_fin"]) for w in source.master["tracks"]["A"]["words"]]
                return {"words": words, "zones": source.visible()[0]["items"][0]["ranges"],
                        "cuts": [(c["t_ini"], c["t_fin"]) for c in load("trims.json")["cuts"]],
                        "clip": load("montaje.json")["clips"][0]["source_ini"],
                        "blocks": [(c["t_ini"], c["t_fin"]) for c in load("chunks.json")["chunks"]],
                        "edits": draft_edits.load(views / "draft-edits.json", codex_podcast.speech(source.master))["edits"],
                        "mark": read_json(source.root.parent / "Secuencia.marcas.json")["marcas"][0]["t"]}

            there, moved = go(self.old, new, lead, store, trims, montage, plan, draft)
            self.assertEqual(seen(there), {
                "words": [(12.695, 13.695), (15.695, 16.695), (19.695, 20.695)], "zones": [{"t_ini": 13.695, "t_fin": 15.695}],
                "cuts": [(11.695, 13.115), (31.695, 35.695)], "clip": 14.695, "blocks": [(0.0, 21.195), (21.195, 35.695)],
                "edits": {"w1-2": {"t_ini": 15.195, "t_fin": 16.945}}, "mark": 18.695})
            self.assertEqual((moved["turn"]["options"], moved["intervals"], moved["document"]["duration"]),
                             ({"region": [16.695, 71.695], "target_seconds": 51.5}, [[11.695, 13.115]], 35.695))
            self.assertEqual((moved["issues"][0], moved["result"], moved["chat_stamp"], moved["parent"]),
                             ({"start": 15.695, "end": None, "numbers": [1, 2]}, draft["result"], [17, 558], "0"))
            self.assertEqual((moved["changes"][0]["numbers"], moved["changes"][0]["previous"]), ([1], [None, [13.695, 14.695]]))
            self.assertEqual(moved["pauses"]["pauses"][0],
                             {"t_ini": 11.695, "t_fin": 13.465, "seconds": 1.77, "cut": {"remove": [11.695, 13.115]}})
            views = there.root / "views"
            self.assertEqual(read_json(views / "draft-edits.json")["away"], away)
            back, again = go(new, dict(self.old, path=str(root / "tres/Secuencia.tseq")), -lead, there,
                             read_json(views / "trims.json"), read_json(views / "montaje.json"),
                             read_json(views / "chunks.json"), {**moved, "id": "2"})
            self.assertEqual(seen(back), {
                "words": [(1, 2), (4, 5), (8, 9)], "zones": [{"t_ini": 2, "t_fin": 4}], "cuts": [(0, 1.42), (20, 24)],
                "clip": 3, "blocks": [(0, 9.5), (9.5, 24)], "edits": {"w1-2": {"t_ini": 3.5, "t_fin": 5.25}}, "mark": 7})
            # Dice lo mismo que el primero, así que aquel también vuelve a valer.
            self.assertEqual({k: again[k] for k in ("said", "intervals", "turn", "issues", "pauses")},
                             {k: draft[k] for k in ("said", "intervals", "turn", "issues", "pauses")})

    def test_a_sooner_end_asks_about_zones_and_clips_and_shortens_the_cuts_and_the_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i, track in enumerate(self.old["pistas"]):
                track.update(source_path=f"/tmp/mic{i}.wav", source_index=0, offset=0, scale=1)
            self.master["media"]["duration"] = 24
            store = editorial_layers.LayerStore(Path(tmp, "old"), self.master)
            zones = editorial_layers.new_layer(self.master, "Zonas")
            store.save(dict(zones, items=[editorial_layers.new_item(2, 21)]))
            montage, _ = editorial_montaje.add_clip(editorial_montaje.new_document(self.fp, 24), 3, 19)
            trims = editorial_trims.new_document(self.fp, 24)
            editorial_trims.add_cut(trims, 17, 24)
            trims["pauses"] = {"kept": [{"t_ini": a, "t_fin": b} for a, b in ((3, 4), (17.5, 19), (20, 22))]}
            state = {"processed": True, "order": [], "marks": [], "trims": trims}
            for left in (zones["layer_id"], None):
                with self.assertRaisesRegex(ValueError, "acaba 6,0 s antes. Quita antes las marcas y las zonas .* clips"):
                    sequence_retime.end_sooner(state, store, montage, 18.0, 6.0)
                store.delete(left) if left else montage["clips"][0].update(source_fin=18)
            sequence_retime.end_sooner(state, store, montage, 18.0, 6.0)
            self.assertEqual([(p["t_ini"], p["t_fin"]) for p in state["trims"]["pauses"]["kept"]], [(3, 4), (17.5, 18)])
            plan = {"schema": "editorial-chunks/1", "chunks": [{"chunk_id": n, "t_ini": a, "t_fin": b} for n, a, b in (
                ("a", 0.0, 9.5), ("b", 9.5, 20.0), ("c", 20.0, 24.0))]}
            new = dict(copy.deepcopy(self.old), path=str(Path(tmp, "Secuencia.tseq")), duracion=18.0,
                       sequence={"tracks": [{"kind": "audio"}] * 2})
            sequence_retime.publish_edits(self.old, new, state, store, plan, montage)
            views, times = Path(tmp, "editorial/views"), lambda rows: [(r["t_ini"], r["t_fin"]) for r in rows]
            self.assertEqual(times(read_json(views / "chunks.json")["chunks"]), [(0, 9.5), (9.5, 18)])
            self.assertEqual(times(read_json(views / "trims.json")["cuts"]), [(17, 18)])

    def test_the_end_goes_back_only_for_the_voice_that_ended_later(self):
        def episode(*ends, **times):
            rows = [{"kind": "audio", "path": name, "source_path": name, "delta": 0, "duracion": end}
                    for name, end in zip("abc", ends) if end]
            return {"pistas": rows, "sequence": dict(tracks=rows, **times), "duracion": times.get("program", 0)}

        one, two = ({"tracks": {n: {"stream_index": n} for n in range(count)}} for count in (1, 2))
        long = episode(22, 30, program=40, base_program=25)  # Something placed after the voices holds it at 40.
        # Once every voice is transcribed, how long it was before the last one arrived no longer counts.
        self.assertEqual([sequence_retime.own_length(master, long, lead) for master, lead in ((one, 0), (one, 5), (two, 0))],
                         [25, 30, 40])
        self.assertEqual(sequence_retime.own_length(one, episode(22, 30, program=40)), 40)
        self.assertEqual([sequence_retime.held_end(long, episode(*left), 25) for left in ((22, 30), (22, 0), (22, 0, 27))],
                         [0, 25, 27])
        self.assertEqual(sequence_retime.held_end(episode(22, 30, 10), long, 25), 0)
        # A camera whose sound is the voice holds it too. Next to a transcribed microphone, it may record longer.
        for ends, spoken, held in (((28, 30), set(), 25), ((28, 30), {"a"}, 28), ((40, 30, 22), {"a", "c"}, 25)):
            old, new = episode(*ends), episode(ends[0], 0, *ends[2:])
            for info in (old, new):
                info["sequence"]["tracks"] = [*info["sequence"]["tracks"], {"kind": "video", "path": "a"}]
            self.assertEqual(sequence_retime.held_end(old, new, 25, spoken=spoken), held)

    def test_a_block_that_is_now_too_long_stays_behind(self):
        for lead in (200.0, 0.0):  # Crece el primer bloque, o el último.
            with self.subTest(lead=lead), tempfile.TemporaryDirectory() as tmp:
                for i, track in enumerate(self.old["pistas"]):
                    track.update(source_path=f"/tmp/mic{i}.wav", source_index=0, offset=0, scale=1)
                self.master["media"]["duration"] = 2900
                new = dict(copy.deepcopy(self.old), path=str(Path(tmp, "Secuencia.tseq")), duracion=3100,
                           sequence={"tracks": [{"kind": "audio"}] * 2})
                for track in new["pistas"]:
                    track.update(offset=lead, delta=lead)
                store = editorial_layers.LayerStore(Path(tmp, "old"), self.master)
                plan = {"schema": "editorial-chunks/1", "chunks": [{"chunk_id": "a", "t_ini": 0.0, "t_fin": 2900.0}]}
                state = {"processed": True, "marks": [], "trims": None, "order": [], "lead": lead}
                sequence_retime.publish_edits(self.old, new, state, store, plan, None)
                self.assertEqual((state["lost"], state["reused"]), (["bloques"], True))

    def test_the_program_reaches_the_last_thing_that_was_placed(self):
        store = editorial_layers.LayerStore(Path("nada"), self.master)
        zones = editorial_layers.new_layer(self.master, "Zonas")
        zones["items"] = [editorial_layers.new_item(2, 4)]
        trims, montage = {"cuts": [{"t_ini": 1, "t_fin": 7.5}]}, {"clips": [{"source_ini": 3, "source_fin": 9}]}
        end = sequence_retime.placed_end
        self.assertEqual(end({"marks": [], "trims": None}, None, None), 0)
        self.assertEqual(end({"marks": [{"t": 6}], "trims": trims}, None, None), 7.5)
        store.layers["z"] = zones
        # Lo del estado ya se ha movido. Lo de la sesión se mueve al publicarla.
        self.assertEqual([end({"marks": [], "trims": trims, "lead": lead}, store, None) for lead in (0, 2, 5)], [7.5, 7.5, 9])
        self.assertEqual(end({"marks": [], "trims": trims, "lead": 2}, store, montage), 11)

    def test_only_a_new_voice_makes_room_before_the_episode(self):
        row = lambda name, offset, **more: {"kind": "audio", "path": f"/{name}.wav", "stream": 0, "label": name,
                                            "offset": offset, "voice": True, **more}
        spoken, camera = row("A", 0.0), row("cam", -4.0, kind="video")
        rows = [spoken, camera, row("C", -11.6953), row("D", 2.5), row("E", 0.0), row("F", -20.0, voice=False)]
        early = sequence_retime.early
        self.assertIs(early(rows, [spoken, camera]), rows[2])
        self.assertIsNone(early(rows, rows))  # Así estaba ya en un proyecto anterior.
        self.assertIsNone(early([spoken, camera, row("C", -0.02)], [spoken]))
        self.assertIsNone(early([spoken, camera, row("cam", -4.0)], [spoken]))  # El sonido de una cámara no es un micro.
        report = [dict(path="/C.wav", role="mic", status="moved", offset=-11.6953), dict(path="/cam.wav", status="ok"),
                  dict(path="/E.wav", role="mic", status="unplaced", offset=0.0)]
        self.assertEqual(sequence_retime.make_room(rows, rows[2], report), 11.696)
        self.assertEqual([r["offset"] for r in rows], [11.696, 7.696, 0.0007, 14.196, 0.0, -8.304])
        self.assertEqual([e.get("offset") for e in report], [0.0007, None, 0.0])
        # El que ya esperaba sitio sigue en 0 y avisando. El que lo acaba de encontrar va con los demás.
        rows = [row("A", 0.0), row("C", -3.0), row("D", 2.0), row("G", 0.0)]
        report = [dict(path=f"/{name}.wav", role="mic", status="moved", offset=at) for name, at in (("C", -3.0), ("D", 2.0))]
        sequence_retime.make_room(rows, rows[1], report, {"/D.wav", "/G.wav"})
        self.assertEqual([r["offset"] for r in rows], [3, 0, 5, 0])

    def test_the_next_microphone_takes_the_place_of_the_first(self):
        row = lambda name, offset, **more: {"kind": "audio", "path": f"/{name}.wav", "stream": 0, "label": name,
                                            "offset": offset, "voice": True, **more}
        first, second, apart = row("A", 0.0007), row("B", 11.6967), row("D", 0.0)
        camera = row("cam", -3.4, kind="video")
        rows = [second, camera, apart]
        self.assertEqual(sequence_retime.take_room(rows, [first, *rows], {"/D.wav"}), 11.696)
        self.assertEqual([r["offset"] for r in rows], [0.0007, -15.096, 0.0])
        for rows, existing in (([row("A", 0.0), row("B", 9.0)], [row("A", 0.0), row("B", 9.0), row("C", 12.0)]),  # Not the first.
                               ([row("B", 9.0)], [row("A", 5.0), row("B", 9.0)]),  # The silence before was on purpose.
                               ([row("B", 0.03)], [row("A", 0.0), row("B", 0.03)]), ([camera], [first, camera])):
            before = copy.deepcopy(rows)
            self.assertEqual((sequence_retime.take_room(rows, existing), rows), (0, before))
        # The sound of a camera is a voice once its words are in the episode.
        voice = row("cam", 0.0)
        rows = [camera, voice, row("B", 9.0)]
        self.assertEqual(sequence_retime.take_room(rows, [first, *rows], spoken={"/cam.wav"}), 0)
        voice["offset"] = 5.0
        self.assertEqual(sequence_retime.take_room(rows, [first, *rows], spoken={"/cam.wav"}), 5)

    def test_what_would_be_left_with_nothing_is_noticed(self):
        zones = editorial_layers.new_layer(self.master, "Zonas")
        zones["items"] = [editorial_layers.new_item(8, 20)]
        store = editorial_layers.LayerStore(Path("nada"), self.master)
        store.layers["z"] = zones
        for marks, cuts, clips, expected in (([10], [(0, 12)], [(10, 14)], False), ([9.9], [], [], True),
                                             ([], [(0, 10)], [], True), ([], [], [(2, 9)], True),
                                             # A clip that began before would shrink and leave a hole in Montaje.
                                             ([], [(2, 30)], [(10, 30), (30, 40)], False), ([], [], [(12, 14), (2, 30)], True)):
            state = {"marks": [{"t": t} for t in marks], "trims": {"cuts": [{"t_ini": a, "t_fin": b} for a, b in cuts]}}
            montage = {"clips": [{"source_ini": a, "source_fin": b} for a, b in clips]}
            self.assertEqual(sequence_retime.stranded(state, store, montage, 10), expected, (marks, cuts, clips))
        self.assertEqual(sequence_retime.later([[0, 12], [10, 14]], -10), [[0, 2], [0, 4]])

    def test_a_pause_that_was_kept_before_the_new_start_is_gone(self):
        trims = editorial_trims.new_document(self.fp, 24)
        editorial_trims.add_cut(trims, 9, 10)
        pause = lambda key, a, b: {"key": key, "t_ini": a, "t_fin": b, "seconds": b - a, "reason": "Da énfasis."}
        trims["pauses"] = {"pace": "balanced", "kept": [pause("p0-1", 2.5, 4.0), pause("p1-2", 12.0, 13.5)]}
        state = {"marks": [], "layers": [], "trims": trims, "loop": None, "position": 0.0, "view": [0.0, 20.0]}
        sequence_retime.bring_forward(state, None, None, 6.0)
        self.assertEqual(state["trims"]["pauses"], {"pace": "balanced", "kept": [pause("p1-2", 6.0, 7.5)]})
        self.assertEqual([(p["t_ini"], p["t_fin"]) for p in trims["pauses"]["kept"]], [(2.5, 4), (12, 13.5)])  # As it was.
        state["trims"]["pauses"] = None  # Cuts that were applied without looking at the pauses.
        sequence_retime.shift(state, 6.0)

    def test_removing_a_voice_points_to_the_corrections_of_the_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp, "a.json"), Path(tmp, "b.json")
            sequence_retime.carry_voices(source, target, "uno")
            atomic_write_json(source, {"schema": voice_review.SCHEMA, "sources": {"clave": {"A0": "?unknown"}}})
            sequence_retime.carry_voices(source, target, None)
            self.assertFalse(target.exists())
            sequence_retime.carry_voices(source, target, "uno")
            sequence_retime.carry_voices(target, source, None)  # Otro cambio de pistas antes de transcribir.
            self.assertEqual(read_json(source), {"schema": voice_review.SCHEMA, "sources": {}, "from": "uno"})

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

            # Los de otra propuesta también pasan, aunque la actual no tenga ninguno.
            others = {"otra": {"w4-5": {"keep": False}}}
            draft_edits.save(views / "draft-edits.json", {**draft_edits.new(speech), "scope": "esta", "others": others})
            again = dict(new, path=str(root / "tercera/Secuencia.tseq"))
            sequence_retime.publish_edits(self.old, again, dict(state), store, None, None)
            self.assertEqual(draft_edits.load(root / "tercera/editorial/views/draft-edits.json", speech)["others"], others)

            # Un archivo dañado no impide importar, y con unas palabras movidas los ajustes esperan a que vuelvan.
            (views / "shorts.json").write_text('{"schema": "editorial-shorts/1"}')
            new["path"], lost = str(root / "otra/Secuencia.tseq"), dict(state)
            for track in new["pistas"]:
                track["offset"] = 1.0
            sequence_retime.publish_edits(self.old, new, lost, store, None, None)
            self.assertEqual((lost["lost"], (root / "otra/editorial/views/shorts.json").exists()), (["shorts"], False))
            there = editorial_layers.LayerStore(root / "otra/editorial",
                                                read_json(root / "otra/editorial/Secuencia.editorial.master.json"))
            edits = draft_edits.load(there.root / "views/draft-edits.json", codex_podcast.speech(there.master))
            self.assertEqual((edits["edits"], edits.get("others")), ({}, None))
            sequence_retime.publish_edits(new, dict(again, path=str(root / "vuelta/Secuencia.tseq")), dict(state), there, None, None)
            self.assertEqual(draft_edits.load(root / "vuelta/editorial/views/draft-edits.json", speech)["others"], others)

    def test_a_setting_before_the_new_start_does_not_take_the_others_along(self):
        speech = codex_podcast.speech(self.master)
        gone, kept, rest = {"t_ini": 1.0, "t_fin": 7.0}, {"t_ini": 2.0, "t_fin": 9.02, "keep": True}, {"t_ini": 8.0, "t_fin": 11.0}
        edits = {"p0-1": gone, "p1-2": kept, "w1-2": rest, "w5-9": {"keep": True}}
        there = {"p1-2": {"keep": True}, "w1-2": {"t_ini": 0.0, "t_fin": 2.0}, "w5-9": {"keep": True}}
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp, "a.json"), Path(tmp, "b.json")
            draft_edits.save(source, {**draft_edits.new(speech), "scope": "esta", "edits": edits, "others": {"otra": edits}})
            sequence_retime.carry_draft_edits(source, target, self.master, self.master, -9.0)
            moved = draft_edits.load(target, speech)
            self.assertEqual((moved["scope"], moved["edits"], moved["others"]), ("esta", there, {"otra": there}))
        draft = {"turn": {"options": {}}, "edits": edits}
        self.assertEqual(sequence_retime.later_draft(draft, -9.0, self.master, "")["edits"], there)

    def test_marks_that_cannot_be_read_do_not_stay_behind_in_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = dict(self.old, path=str(Path(tmp, "antes/Secuencia.tseq")))
            new = dict(self.new, path=str(Path(tmp, "después/Secuencia.tseq")))
            store = editorial_layers.LayerStore(Path(tmp, "antes/editorial"), self.master)
            marks = marcas.Registro(old["path"], self.fp, 24, local=True)
            marks.borrar(marks.agregar_punto(1))  # Un archivo sin marcas que sí se lee.
            for text, lost in ((None, None), ('{"schema": 2}', ["zonas y notas"])):
                if text:
                    marcas.sidecar_path(old["path"]).write_text(text)
                state = {"processed": False, "marks": [], "trims": None, "order": []}
                sequence_retime.publish_edits(old, new, state, store, None, None)
                self.assertEqual(state.get("lost"), lost)

    def test_a_moved_voice_does_not_carry_drafts(self):
        self.assertTrue(sequence_retime.speech_moved(self.master, self.old, self.new))
        same = copy.deepcopy(self.old)
        self.assertFalse(sequence_retime.speech_moved(self.master, self.old, same))
