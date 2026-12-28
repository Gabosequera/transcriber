"""Recortes: heurística de silencios, documento revisable, propuesta de la AI y corte real."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

import editorial_chunks
import editorial_io
import editorial_montaje
import editorial_trims
import media_sequence
import medios
import podcast_export


FINGERPRINT = {"size": 123, "hash_muestreado": "abc", "inventario_sha256": "def"}


def word(track, start, end, text):
    return {"word_id": f"{track}-w-{int(start * 100):06d}", "track_id": track,
            "t_ini": start, "t_fin": end, "text": text}


def master_fixture(duration=60.0):
    """Dos pistas: A habla al inicio y al final, B dice una palabra y se ríe a los 20 s."""
    words_a = [word("A", 2.0, 2.3, "hola"), word("A", 2.5, 2.9, "mundo"),
               word("A", 10.0, 10.4, "bien"), word("A", 40.0, 40.5, "fin")]
    words_b = [word("B", 12.0, 12.3, "sí")]
    utterances = [
        {"utterance_id": "A-u-000001", "track_id": "A", "t_ini": 2.0, "t_fin": 2.9,
         "text": "hola mundo", "word_ids": [w["word_id"] for w in words_a[:2]], "signals": {}},
        {"utterance_id": "A-u-000002", "track_id": "A", "t_ini": 10.0, "t_fin": 10.4,
         "text": "bien", "word_ids": [words_a[2]["word_id"]], "signals": {}},
        {"utterance_id": "B-u-000001", "track_id": "B", "t_ini": 12.0, "t_fin": 12.3,
         "text": "sí", "word_ids": [words_b[0]["word_id"]], "signals": {}},
        {"utterance_id": "A-u-000003", "track_id": "A", "t_ini": 40.0, "t_fin": 40.5,
         "text": "fin", "word_ids": [words_a[3]["word_id"]], "signals": {}},
    ]
    return {
        "schema": "editorial-master/1", "project": {"name": "demo", "profile": "editorial_voz"},
        "media": {"path": "demo.mkv", "duration": duration, "t0": 0.0, "fingerprint": dict(FINGERPRINT)},
        "transcription": {"model": "tiny"},
        "tracks": {
            "A": {"track_id": "A", "label": "Gabriel", "words": words_a, "laughter": [], "arousal": []},
            "B": {"track_id": "B", "label": "Amigo", "words": words_b,
                  "laughter": [{"event_id": "B-laugh-00001", "track_id": "B", "t_ini": 20.0,
                                "t_fin": 21.0, "conf": 0.9, "max_conf": 0.9}], "arousal": []},
        },
        "conversation": {"utterances": utterances,
                         "clean_utterance_ids": [u["utterance_id"] for u in utterances],
                         "overlap_groups": [], "duplicate_groups": []},
        "chunks": [],
    }


def room(path, sounds=(), duration=60.0, rate=8000):
    """Un micro con ruido de fondo y ráfagas de ruido [(inicio, fin, amplitud)]."""
    rng = np.random.default_rng(7)
    audio = rng.normal(0, 0.0005, int(duration * rate))
    for start, end, level in sounds:
        first, last = int(start * rate), int(end * rate)
        audio[first:last] += rng.uniform(-level, level, last - first)
    sf.write(path, audio, rate)
    return path


def plan_fixture(master, boundaries):
    return {"schema": "editorial-chunks/1", "planner": "test",
            "source_master_digest": editorial_chunks.source_master_digest(master),
            "chunks": [{"chunk_id": f"chunk-{i:03d}", "t_ini": a, "t_fin": b, "title": f"Tema {i}",
                        "summary": f"resumen {i}", "topics": [f"tema {i}"], "confidence": 0.8,
                        "warnings": []}
                       for i, (a, b) in enumerate(zip(boundaries, boundaries[1:]), 1)]}


class SilenceHeuristicTests(unittest.TestCase):
    def test_gaps_skip_words_and_laughter_of_every_track_and_keep_margins(self):
        master = master_fixture()
        analysis = editorial_trims.analyze_silences(master, params={"min_gap": 1.0})
        cuts = analysis["cuts"]
        self.assertEqual(len(cuts), 6)
        self.assertEqual(cuts[0]["t_ini"], 0.0)                       # aire inicial desde 0
        self.assertEqual(cuts[-1]["t_fin"], 60.0)                     # aire final hasta el fin
        self.assertAlmostEqual(cuts[1]["t_ini"], 2.9 + 0.2 + 0.3, places=3)
        self.assertAlmostEqual(cuts[1]["t_fin"], 10.0 - 0.1 - 0.3, places=3)
        self.assertEqual(cuts[1]["evidence"]["prev_word"]["text"], "mundo")
        self.assertEqual(cuts[1]["evidence"]["next_word"]["text"], "bien")
        self.assertTrue(all(cut["enabled"] and cut["origin"] == "silence" for cut in cuts))
        index = editorial_trims.BoundaryIndex(master)
        for cut in cuts:
            self.assertEqual(index.cut_warnings(cut), [])
            # ningún recorte toca la risa de B [20, 21]
            self.assertFalse(cut["t_ini"] < 21.25 and cut["t_fin"] > 19.75)
        self.assertEqual(analysis["stats"]["cuts"], 6)
        self.assertGreater(analysis["stats"]["removed_seconds"], 40)

    def test_min_gap_and_min_cut_filter_short_gaps(self):
        master = master_fixture()
        analysis = editorial_trims.analyze_silences(master, params={"min_gap": 5.0})
        self.assertTrue(all(cut["evidence"]["gap_seconds"] >= 5.0 for cut in analysis["cuts"]))
        with self.assertRaises(ValueError):
            editorial_trims.analyze_silences(master, params={"min_gap": 0})

    def test_activity_in_a_gap_leaves_the_cut_disabled_but_visible(self):
        master = master_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            audio = room(Path(tmp) / "audio.wav", sounds=[(5.0, 8.0, 0.2)])
            analysis = editorial_trims.analyze_silences(
                master, audio_paths={"A": audio, "B": Path(tmp) / "missing.flac"})
        self.assertEqual(analysis["tracks_measured"], ["A"])
        active = [cut for cut in analysis["cuts"] if not cut["enabled"]]
        self.assertEqual(len(active), 1)
        self.assertLess(active[0]["t_ini"], 5.0)
        self.assertGreater(active[0]["t_fin"], 8.0)
        self.assertIn("actividad", active[0]["reason"])
        self.assertEqual(active[0]["evidence"]["active_tracks"], ["A"])
        self.assertEqual(active[0]["confidence"], 0.4)

    def test_a_brief_knock_is_not_averaged_away(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = room(Path(tmp) / "audio.wav", sounds=[(6.0, 6.015, 0.05)])
            cuts = editorial_trims.analyze_silences(master_fixture(), audio_paths={"A": audio})["cuts"]
        active = [cut for cut in cuts if not cut["enabled"]]
        self.assertEqual([cut["t_ini"] < 6 < cut["t_fin"] for cut in active], [True])
        self.assertGreater(active[0]["evidence"]["activity"]["A"]["over_floor_db"], 20)

    def test_stretched_words_do_not_hide_the_pause_after_them(self):
        master = master_fixture()
        master["tracks"]["A"]["words"][2]["t_fin"] = 39.0          # el alineador estiró «bien»
        master["tracks"]["B"]["words"], master["tracks"]["B"]["laughter"] = [], []
        cuts = editorial_trims.analyze_silences(master)["cuts"]
        self.assertIn((12.0, 39.6), [(cut["t_ini"], cut["t_fin"]) for cut in cuts])
        self.assertEqual(cuts[2]["evidence"]["prev_word"]["t_fin"], 11.5)
        self.assertEqual(editorial_trims.BoundaryIndex(master).cut_warnings(cuts[2]), [])
        pads = {"word_pad_before": 0, "word_pad_after": 0, "laughter_pad": 0}
        self.assertIn((10.0, 39.0), editorial_trims.speech_intervals(master, **pads))     # borradores guardados
        self.assertIn((10.0, 11.5), editorial_trims.speech_intervals(master, **pads, corrected=True))

    def test_reanalysis_keeps_user_edits_and_disabled_state(self):
        master = master_fixture()
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        analysis = editorial_trims.analyze_silences(master)
        editorial_trims.apply_silence_analysis(document, analysis)
        self.assertEqual(len(document["cuts"]), 6)
        ids = [cut["cut_id"] for cut in document["cuts"]]
        document["cuts"][1]["enabled"] = False                       # desactivado (sin editar)
        moved = document["cuts"][3]
        moved["t_ini"] += 1.0
        moved["edited"] = True                                       # movido por el usuario
        editorial_trims.add_cut(document, 25.0, 26.0, origin="user", reason="manual")   # dentro de un silencio
        editorial_trims.add_cut(document, 2.1, 2.6, origin="user", reason="aparte")     # en zona con voz
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master))
        cuts = {cut["cut_id"]: cut for cut in document["cuts"]}
        # el corte manual solapado se funde con el silencio del mismo carril (§10); el otro sigue aparte
        self.assertEqual(len(document["cuts"]), 7)
        self.assertFalse(cuts[ids[1]]["enabled"])
        self.assertTrue(cuts[ids[3]]["edited"])
        self.assertEqual(cuts[ids[3]]["t_ini"], moved["t_ini"])
        self.assertEqual(sum(cut["origin"] == "user" for cut in document["cuts"]), 1)
        self.assertEqual(sum(cut["origin"] == "silence" for cut in document["cuts"]), 6)
        absorbed = next(cut for cut in document["cuts"] if cut["t_ini"] <= 25.0 <= cut["t_fin"])
        self.assertEqual(absorbed["origin"], "silence")
        self.assertIn("manual", absorbed["reason"])
        self.assertTrue(all(cut["lane"] == "main" for cut in document["cuts"]))


class DocumentTests(unittest.TestCase):
    def test_roundtrip_identity_and_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trims.json"
            document = editorial_trims.new_document(FINGERPRINT, 60.0)
            editorial_trims.add_cut(document, 30.0, 31.0, origin="user")
            editorial_trims.add_cut(document, 5.0, 6.0, origin="user")
            editorial_trims.save_document(path, document)
            self.assertEqual(document["revision"], 1)
            loaded = editorial_trims.load_document(path, fingerprint=FINGERPRINT, duration=60.0)
            self.assertEqual([cut["t_ini"] for cut in loaded["cuts"]], [5.0, 30.0])
            with self.assertRaisesRegex(ValueError, "otro video"):
                editorial_trims.load_document(path, fingerprint={**FINGERPRINT, "size": 1})
            with self.assertRaisesRegex(ValueError, "otra duración"):
                editorial_trims.load_document(path, fingerprint=FINGERPRINT, duration=90.0)
            self.assertIsNone(editorial_trims.load_document(Path(tmp) / "nada.json"))

    def test_validation_rejects_bad_cuts(self):
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        with self.assertRaisesRegex(ValueError, "al menos"):
            editorial_trims.add_cut(document, 10.0, 10.01)
        document["cuts"].append({"cut_id": "cut-000009", "t_ini": 1.0, "t_fin": 2.0, "origin": "magia"})
        with self.assertRaisesRegex(ValueError, "origen"):
            editorial_trims.validate_document(document)

    def test_union_kept_segments_and_stats(self):
        document = editorial_trims.new_document(FINGERPRINT, 12.0)
        editorial_trims.add_cut(document, 1.0, 3.0)
        editorial_trims.add_cut(document, 2.0, 4.0)
        disabled = editorial_trims.add_cut(document, 5.0, 6.0)
        disabled["enabled"] = False
        editorial_trims.add_cut(document, 9.98, 10.05)
        editorial_trims.add_cut(document, 10.05, 11.0)
        self.assertEqual(editorial_trims.enabled_intervals(document), [(1.0, 4.0), (9.98, 11.0)])
        self.assertEqual(editorial_trims.kept_segments(editorial_trims.enabled_intervals(document), 0, 12),
                         [(0.0, 1.0), (4.0, 9.98), (11.0, 12.0)])
        self.assertEqual(editorial_trims.kept_segments([(4.0, 9.98), (10.05, 12.0)], 0, 12),
                         [(0.0, 4.0)])                               # resto de 0.07 s se funde
        summary = editorial_trims.stats(document)
        self.assertEqual((summary["total"], summary["enabled"], summary["disabled"]), (5, 4, 1))
        self.assertAlmostEqual(summary["removed_seconds"], 3.0 + 1.02, places=3)
        self.assertNotEqual(editorial_trims.export_identity(document),
                            editorial_trims.export_identity(None))


class ProposalTests(unittest.TestCase):
    def proposal(self, master, cuts):
        return {"schema": editorial_trims.SCHEMA_PROPOSAL, "planner": "test-ai",
                "source_master_digest": editorial_chunks.source_master_digest(master), "cuts": cuts}

    def test_boundaries_snap_out_of_words_and_bad_references_are_rejected(self):
        master = master_fixture()
        plan = plan_fixture(master, [0, 30, 60])
        proposal = self.proposal(master, [{"chunk_id": "chunk-001", "t_ini": 2.1, "t_fin": 12.1,
                                           "first_utterance_id": "A-u-000001",
                                           "reason": "tangente", "confidence": 0.7}])
        validated = editorial_trims.validate_proposal(proposal, master, plan)
        cut = validated["cuts"][0]
        self.assertNotEqual(cut["t_ini"], 2.1)
        self.assertNotEqual(cut["t_fin"], 12.1)
        for edge in (cut["t_ini"], cut["t_fin"]):
            safety = editorial_chunks.boundary_safety(master, edge)
            self.assertEqual(safety["word_conflicts"] + safety["laughter_conflicts"], 0)
        self.assertEqual(cut["semantic_t_ini"], 2.1)
        self.assertEqual(cut["chunk_id"], "chunk-001")
        self.assertEqual(cut["warnings"], [])
        # sin chunk_id se deduce por solape; sin motivo se avisa
        loose = editorial_trims.validate_proposal(
            self.proposal(master, [{"t_ini": 31.0, "t_fin": 35.0, "confidence": 0.5}]), master, plan)
        self.assertEqual(loose["cuts"][0]["chunk_id"], "chunk-002")
        self.assertTrue(any("no explicó" in w for w in loose["cuts"][0]["warnings"]))
        with self.assertRaisesRegex(ValueError, "source_master_digest"):
            editorial_trims.validate_proposal({**proposal, "source_master_digest": "x"}, master, plan)
        with self.assertRaisesRegex(ValueError, "chunk_id desconocido"):
            editorial_trims.validate_proposal(
                self.proposal(master, [{"chunk_id": "nope", "t_ini": 3, "t_fin": 4}]), master, plan)
        with self.assertRaisesRegex(ValueError, "desconocido"):
            editorial_trims.validate_proposal(
                self.proposal(master, [{"t_ini": 3, "t_fin": 4, "first_utterance_id": "Z-u-9"}]),
                master, plan)
        with self.assertRaisesRegex(ValueError, "rango inválido"):
            editorial_trims.validate_proposal(
                self.proposal(master, [{"t_ini": 3, "t_fin": 3.05}]), master, plan)

    def test_merge_replaces_only_untouched_ai_cuts_and_is_idempotent(self):
        master = master_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            document = editorial_trims.new_document(FINGERPRINT, 60.0)
            old_ai = editorial_trims.add_cut(document, 45.0, 46.0, origin="ai", reason="viejo")
            kept_ai = editorial_trims.add_cut(document, 50.0, 51.0, origin="ai", reason="movido")
            kept_ai["edited"] = True
            user = editorial_trims.add_cut(document, 55.0, 56.0, origin="user")
            trims_path = root / "trims.json"
            editorial_trims.save_document(trims_path, document)
            proposal_path = root / "trims.proposed.json"
            proposal_path.write_text(json.dumps(self.proposal(master, [
                {"t_ini": 30.5, "t_fin": 33.0, "reason": "balbuceo", "confidence": 0.6}])),
                encoding="utf-8-sig")
            merged, proposal = editorial_trims.import_proposal(trims_path, proposal_path, master, None,
                                                               fingerprint=FINGERPRINT)
            ids = {cut["cut_id"] for cut in merged["cuts"]}
            self.assertNotIn(old_ai["cut_id"], ids)
            self.assertIn(kept_ai["cut_id"], ids)
            self.assertIn(user["cut_id"], ids)
            new = [cut for cut in merged["cuts"] if cut["origin"] == "ai" and not cut["edited"]]
            self.assertEqual(len(new), 1)
            self.assertEqual(new[0]["evidence"]["planner"], "test-ai")
            self.assertEqual(new[0]["reason"], "balbuceo")
            revision = merged["revision"]
            again, _ = editorial_trims.import_proposal(trims_path, proposal_path, master, None,
                                                       fingerprint=FINGERPRINT)
            self.assertEqual(again["revision"], revision)               # mismo digest: no-op
            self.assertEqual(len(again["cuts"]), len(merged["cuts"]))


class DecidedSilenceTests(unittest.TestCase):
    def test_reanalysis_never_removes_what_someone_kept_or_protected(self):
        master = master_fixture()
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        gaps = [(c["t_ini"], c["t_fin"]) for c in editorial_trims.analyze_silences(master)["cuts"]]
        (a, b), (c, d), (e, f) = [pair for pair in gaps if pair[1] - pair[0] > 3][:3]
        editorial_trims.add_cut(document, a, b, origin="ai", enabled=False)                 # pausa conservada al aplicar
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master), [(c + 1, c + 2)])
        off = next(cut for cut in document["cuts"] if cut["t_ini"] == e)
        off["enabled"] = False                                                              # apagado por el usuario
        wider = editorial_trims.analyze_silences(master, params={"keep_before": 0.1, "keep_after": 0.1})
        editorial_trims.apply_silence_analysis(document, wider, [(c + 1, c + 2)])
        out = editorial_trims.enabled_intervals(document)
        for start, end in ((a, b), (c + 1, c + 2), (e, f)):
            self.assertFalse([pair for pair in out if pair[0] < end and pair[1] > start], (start, end))
        until, = [cut["t_fin"] for cut in wider["cuts"] if cut["t_ini"] < c + 1 and cut["t_fin"] >= d]
        self.assertIn((c + 2, until), out)                                                  # el resto del hueco sí
        editorial_trims.validate_document(document)


class ReviewPackageTests(unittest.TestCase):
    def test_silence_cuts_give_way_to_a_microphone_transcribed_later(self):
        """Un invitado en remoto habla en los huecos de los demás. Su voz salía cortada sin decirlo."""
        master = master_fixture()
        for index, track in enumerate(master["tracks"].values()):
            track["stream_index"] = index
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master))
        editorial_trims.add_cut(document, 50, 52)  # Lo que decidió la persona se queda, aunque alguien hable ahí.
        editorial_trims.add_cut(document, 54, 56, edited=True)
        for a, b, extra in ((3.3, 3.8, {}), (12.7, 13.1, {}), (57, 58, {"edited": True})):
            editorial_trims.add_cut(document, a, b, origin="ai").update(pause={"action": "remove"}, **extra)
        places = lambda doc: [(c["t_ini"], c["t_fin"], c["origin"]) for c in doc["cuts"]]
        self.assertEqual(places(document)[:4], [(0.0, 1.6, "silence"), (3.3, 3.8, "ai"), (3.4, 9.6, "silence"),
                                                (10.9, 11.6, "silence")])
        late = {"track_id": "C", "label": "Invitado", "stream_index": 2, "laughter": [
                    {"event_id": "C-laugh-00001", "t_ini": 15.0, "t_fin": 16.0}],
                "words": [word("C", 1.0, 1.4, "Buenas"), word("C", 3.1, 3.5, "vale"), word("C", 9.7, 9.9, "bien"),
                          word("C", 19.5, 22.5, "sí"),  # Estirada sobre el silencio que la sigue.
                          *(word("C", t, t + .4, "eh") for t in (51, 55, 57.2))]}
        new = {**master, "tracks": {**master["tracks"], "C": late}, "conversation": {**master["conversation"], "utterances": [
            *master["conversation"]["utterances"],  # Lo que ese micro recoge de los demás no es una voz nueva.
            {"utterance_id": "C-u-000001", "track_id": "C", "duplicate_secondary": True,
             "word_ids": [late["words"][2]["word_id"]]}]}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, base = root / "views/trims.json", root / "master.json"
            path.parent.mkdir()
            self.assertEqual(editorial_trims.follow(root, base, new), [])
            editorial_trims.save_document(path, document)
            editorial_io.atomic_write_json(base, new)
            self.assertEqual(editorial_trims.follow(root, base, new), [])  # Ya estaba transcrito al analizar.
            editorial_io.atomic_write_json(base, master)
            message, = editorial_trims.follow(root, base, new)
            self.assertEqual(message, "Recortes de silencio quitados porque ahora se oye ahí una voz nueva · 5 "
                                      "(0:00.0, 0:03.3, 0:03.4, 0:12.8, 0:41.0)")
            after = editorial_trims.load_document(path)
            self.assertEqual(places(after), [
                (10.9, 11.6, "silence"), (12.7, 13.1, "ai"), (21.55, 39.6, "silence"), (50.0, 52.0, "user"),
                (54.0, 56.0, "user"), (57.0, 58.0, "ai")])
            path.write_text("{")
            self.assertIn("⚠ No se pudo comprobar", editorial_trims.follow(root, base, new)[0])

    def test_review_marks_enabled_cuts_and_request_carries_the_rules(self):
        master = master_fixture()
        plan = plan_fixture(master, [0, 30, 60])
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master))
        document["cuts"][1]["enabled"] = False
        with tempfile.TemporaryDirectory() as tmp:
            paths = editorial_trims.write_review_package(tmp, master, plan, document)
            review = paths["chunk-001"].read_text(encoding="utf-8")
            self.assertIn("chunks/chunk-001/trim-review.md", str(paths["chunk-001"]).replace("\\", "/"))
            self.assertIn("⟂ RECORTE `cut-000001`", review)
            self.assertNotIn(f"⟂ RECORTE `{document['cuts'][1]['cut_id']}`", review)
            self.assertIn("Temas: tema 1", review)
            self.assertIn("`A-u-000001`", review)
            self.assertNotIn("`A-u-000003`", review)                   # pertenece al bloque 2
            request = paths["request"].read_text(encoding="utf-8")
            self.assertIn(editorial_chunks.source_master_digest(master), request)
            self.assertIn("NO propongas recortes por humor", request)
            self.assertIn("trims.proposed.json", request)
            single = editorial_trims.write_review_package(tmp, master, None, document)
            self.assertTrue(str(single["completo"]).endswith("trim-review.md"))
            self.assertIn("views", str(single["completo"]))


class FilterScriptTests(unittest.TestCase):
    def test_script_covers_every_stream_and_segment(self):
        script = podcast_export.filter_script([(0.0, 1.0), (2.0, 4.0)], 2, True)
        self.assertIn("[0:v:0]split=2[v_0][v_1]", script)
        self.assertIn("[0:a:1]asplit=2", script)
        self.assertIn("atrim=start=2.000000:end=4.000000,asetpts=PTS-2.000000/TB", script)
        self.assertIn("concat=n=2:v=1:a=2[vc][ac0][ac1]", script)
        self.assertIn("[vout]", script)
        audio_only = podcast_export.filter_script([(0.0, 1.0)], 1, False)
        self.assertIn("concat=n=1:v=0:a=1[ac0]", audio_only)
        self.assertNotIn("split=", audio_only.replace("asplit=", ""))
        with self.assertRaises(ValueError):
            podcast_export.filter_script([], 1, True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg no instalado")
class TrimExportTests(unittest.TestCase):
    def synthetic(self, root):
        source = root / "podcast con recortes.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=96x64:rate=25:duration=6", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=6", "-itsoffset", "0.4", "-f", "lavfi", "-i",
                        "sine=frequency=880:duration=5.6", "-map", "0:v", "-map", "1:a",
                        "-map", "2:a", "-c:v", "libx264", "-g", "150", "-c:a", "pcm_s16le",
                        str(source)], check=True, **medios.flags_subprocess())
        info = medios.inspeccionar(source)
        master = {"schema": "editorial-master/1", "project": {"name": "demo"},
                  "media": {"duration": info["duracion"], "fingerprint": medios.fingerprint(source, info)},
                  "conversation": {"utterances": [], "clean_utterance_ids": []}, "tracks": {}}
        return source, info, editorial_io.atomic_write_json(root / "master.json", master), master

    @staticmethod
    def frame(path, time):
        return subprocess.run(["ffmpeg", "-v", "error", "-ss", str(time), "-i", str(path),
                               "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                              capture_output=True, check=True, **medios.flags_subprocess()).stdout

    def test_cuts_are_removed_frame_accurately_with_all_audio_tracks(self):
        import numpy as np
        with tempfile.TemporaryDirectory(prefix="recortes ") as tmp:
            root = Path(tmp)
            source, info, master_path, master = self.synthetic(root)
            trims = editorial_trims.new_document(master["media"]["fingerprint"], info["duracion"])
            editorial_trims.add_cut(trims, 1.0, 2.0, origin="silence", reason="hueco")
            editorial_trims.add_cut(trims, 4.0, 4.5, origin="ai", reason="tangente")
            ignored = editorial_trims.add_cut(trims, 5.0, 5.5, origin="user")
            ignored["enabled"] = False
            logs = []
            output = podcast_export.export_plan(master_path, None, source, root / "salidas",
                                                trims=trims, log_cb=logs.append)
            exports = editorial_io.read_json(output / "exports.json")
            self.assertTrue(exports["trimmed"])
            accepted = editorial_io.read_json(output / "accepted-trims.json")
            self.assertEqual(accepted["intervals"], [[1.0, 2.0], [4.0, 4.5]])
            self.assertEqual(len(accepted["cuts"]), 2)
            exported = medios.inspeccionar(output / "001.mp4")
            self.assertAlmostEqual(exported["duracion"], info["duracion"] - 1.5, delta=0.2)
            self.assertEqual(len(exported["pistas"]), 2)
            self.assertAlmostEqual(exported["pistas"][1]["delta"], 0.4, delta=0.06)
            self.assertEqual(exports["files"][0]["segments"], [[0.0, 1.0], [2.0, 4.0], [4.5, 6.0]])
            # el segundo segmento arranca en la fuente a 2.0 s: en la salida vive en 1.0 s
            expected = np.frombuffer(self.frame(source, 2.5), dtype=np.uint8).astype(float)
            actual = np.frombuffer(self.frame(output / "001.mp4", 1.5), dtype=np.uint8).astype(float)
            self.assertLess(np.abs(expected - actual).mean(), 6)
            wrong = np.frombuffer(self.frame(source, 1.5), dtype=np.uint8).astype(float)
            self.assertGreater(np.abs(wrong - actual).mean(), 6)
            self.assertFalse(list(output.glob("*.filters.txt")))
            self.assertTrue(any("segmentos" in line for line in logs))

    def test_a_file_to_share_has_every_voice_in_its_only_track(self):
        """Fuera de la app solo suena la primera pista. La segunda empieza 0,4 s más tarde y no se adelanta."""
        import numpy as np

        def tones(file, start, end):
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                                  "-f", "f32le", "-"], capture_output=True, check=True, **medios.flags_subprocess()).stdout
            sound = np.frombuffer(raw, "<f4")[round(start * 8000):round(end * 8000)]
            at = np.arange(len(sound)) / 8000
            return [abs((sound * np.exp(-2j * np.pi * hertz * at)).mean()) > 0.01 for hertz in (440, 880)]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, info, master_path, master = self.synthetic(root)
            trims = editorial_trims.new_document(master["media"]["fingerprint"], info["duracion"])
            editorial_trims.add_cut(trims, 1.0, 2.0)
            montage, _ = editorial_montaje.add_clip(
                editorial_montaje.new_document(master["media"]["fingerprint"], info["duracion"]), 0.0, 3.0)
            for output, name in ((podcast_export.export_plan(master_path, None, source, root / "out", trims=trims,
                                                             fmt="share"), "001.mp4"),
                                 (podcast_export.export_montage(master_path, montage, source, root / "out",
                                                                fmt="share"), "montaje.mp4")):
                self.assertEqual(len(medios.inspeccionar(output / name)["pistas"]), 1)
                self.assertEqual((tones(output / name, 0.05, 0.35), tones(output / name, 0.6, 2)),
                                 ([True, False], [True, True]))
                self.assertIsNone(editorial_io.read_json(output / "exports.json")["files"][0].get("project_master"))

    def test_a_file_to_share_keeps_the_level_of_every_microphone(self):
        """Un micro mono y otro estéreo, a 44,1 y a 48 kHz, suenan como en su archivo. Tres a la vez no saturan."""

        def level(file, hertz):
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(file), "-ar", "48000", "-f", "f32le", "-"],
                                 capture_output=True, check=True, **medios.flags_subprocess()).stdout
            sound = np.frombuffer(raw, "<f4").reshape(-1, 2)[4800:91200]
            at = np.arange(len(sound)) / 48000
            return 2 * abs((sound * np.exp(-2j * np.pi * hertz * at)[:, None]).mean(0)), abs(sound).max()

        for loud, spread in ((0.2, 0.01), (0.9, None)):
            with self.subTest(loud), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = root / "tres.mkv"
                voices, command = ((440, 44100, 1), (700, 48000, 2), (1100, 48000, 1)), ["ffmpeg", "-v", "error"]
                for hertz, rate, channels in voices:
                    tone = "|".join([f"{loud}*sin(2*PI*{hertz}*t)"] * channels)
                    command += ["-f", "lavfi", "-i", f"aevalsrc={tone}:s={rate}:d=2"]
                command += ["-map", "0", "-map", "1", "-map", "2", "-c:a", "pcm_s16le", str(source)]
                subprocess.run(command, check=True, **medios.flags_subprocess())
                info = medios.inspeccionar(source)
                montage, _ = editorial_montaje.add_clip(
                    editorial_montaje.new_document(medios.fingerprint(source, info), info["duracion"]), 0.0, 2.0)
                output = podcast_export.export_montage(None, montage, source, root / "out", fmt="share") / "montaje.m4a"
                actual = medios.inspeccionar(output)
                self.assertEqual([(t["canales"], t["sample_rate"]) for t in actual["pistas"]], [(2, 48000)])
                self.assertAlmostEqual(actual["duracion"], 2.0, delta=0.05)
                for hertz, *_ in voices:
                    sides, peak = level(output, hertz)
                    self.assertAlmostEqual(*sides, delta=0.01)
                    self.assertLess(peak, 1.0)
                    if spread:
                        self.assertAlmostEqual(sides[0], loud, delta=spread, msg=hertz)

    def test_without_microphones_only_the_cameras_with_a_voice_are_heard(self):
        """La voz sale de una cámara, aunque esté partida en dos archivos. La otra la repetiría desde lejos."""
        hertz = (440, 700, 1100)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rows = []
            for name, tone, offset in (("lejos", 440, 0), ("cerca 1", 700, 0), ("cerca 2", 1100, 1)):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=25:d=1", "-f",
                                "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration=1", "-c:v", "mpeg4",
                                "-c:a", "pcm_s16le", str(root / f"{name}.mov")], check=True, **medios.flags_subprocess())
                rows += [{"kind": kind, "path": str(root / f"{name}.mov"), "stream": 0, "label": name, "offset": offset,
                          "scale": 1.0, **({"group": "cam"} if kind == "video" and "cerca" in name else {})}
                         for kind in ("video", "audio")]
            source = editorial_io.atomic_write_json(root / "S.tseq", {
                "schema": media_sequence.SCHEMA, "tracks": rows, "camera": 0})
            info = medios.inspeccionar(source)
            trims = editorial_trims.new_document(info["sequence_fp"], info["duracion"])
            editorial_trims.add_cut(trims, 0.9, 1.1)
            montage, _ = editorial_montaje.add_clip(
                editorial_montaje.new_document(info["sequence_fp"], info["duracion"]), 0.2, 1.8)
            for voices, expected in (((1,), [False, True, True]), ((0,), [True, False, False]), ((0, 1), [True, True, True])):
                master = editorial_io.atomic_write_json(root / "master.json", {
                    "schema": "editorial-master/1", "project": {"name": "demo"},
                    "media": {"duration": info["duracion"], "fingerprint": info["sequence_fp"]},
                    "conversation": {"utterances": [], "clean_utterance_ids": []},
                    "tracks": {f"V{i}": {"stream_index": i, "words": [], "utterances": []} for i in voices}})
                for file in (podcast_export.export_plan(master, None, source, root / "out", trims=trims,
                                                        fmt="share") / "001.mp4",
                             podcast_export.export_montage(master, montage, source, root / "out",
                                                           fmt="share") / "montaje.mp4"):
                    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a", "-ac", "1", "-ar",
                                          "8000", "-f", "f32le", "-"], capture_output=True, check=True,
                                         **medios.flags_subprocess()).stdout
                    sound = np.frombuffer(raw, "<f4")
                    at = np.arange(len(sound)) / 8000
                    self.assertEqual([bool(abs((sound * np.exp(-2j * np.pi * h * at)).mean()) > 0.01) for h in hertz],
                                     expected, (voices, file.name))

    def test_next_to_microphones_a_camera_without_a_voice_is_not_heard(self):
        """Un proyecto de una versión anterior, o con las cámaras importadas antes, conserva su sonido como pista. Una
        música suelta sin VOZ sí suena. Y si un archivo trae los micros y su mezcla, la mezcla no los repite. Si al
        importarlo se vio que una pista no repite a nadie, suena."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def tone(*hertz):
                return [x for h in hertz for x in ("-f", "lavfi", "-i", f"sine=frequency={h}:sample_rate=48000:duration=1")]

            picture = ["-f", "lavfi", "-i", "color=red:size=64x48:rate=25:d=1"]
            for name, inputs, maps in (("cámara.mov", picture + tone(440), 2), ("micro.wav", tone(700), 1),
                                       ("música.wav", tone(1100), 1), ("obs.mkv", picture + tone(440, 700, 1100), 4)):
                subprocess.run(["ffmpeg", "-v", "error", *inputs, *(x for i in range(maps) for x in ("-map", str(i))),
                                "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(root / name)], check=True,
                               **medios.flags_subprocess())
            both = ["cámara.mov", "micro.wav", "música.wav"]
            for out, (files, voices, repeats, expected) in enumerate((
                    (both, (1,), {}, [False, True, True]), (both, (0, 1), {}, [True, True, True]),
                    (["obs.mkv"], (1, 2), {}, [False, True, True]),
                    (["obs.mkv"], (1, 2), {0: False}, [True, True, True]),
                    (["obs.mkv"], (0,), {1: True, 2: False}, [True, False, True]),
                    (["obs.mkv"], (1,), {}, [True, True, True]))):  # Quizá nadie ha elegido aún.
                with self.subTest(files, voices=voices, repeats=repeats):
                    rows = []
                    for name in files:
                        rows = media_sequence.collect([root / name], rows)
                    sounds = [row for row in rows if row["kind"] == "audio"]
                    for i, known in repeats.items():
                        sounds[i]["repeats"] = known
                    source = editorial_io.atomic_write_json(root / "S.tseq", {
                        "schema": media_sequence.SCHEMA, "tracks": rows, "camera": 0})
                    info = medios.inspeccionar(source)
                    master = editorial_io.atomic_write_json(root / "master.json", {
                        "schema": "editorial-master/1", "project": {"name": "demo"},
                        "media": {"duration": info["duracion"], "fingerprint": info["sequence_fp"]},
                        "conversation": {"utterances": [], "clean_utterance_ids": []},
                        "tracks": {f"V{i}": {"stream_index": i, "words": [], "utterances": []} for i in voices}})
                    montage, _ = editorial_montaje.add_clip(
                        editorial_montaje.new_document(info["sequence_fp"], info["duracion"]), 0.1, 0.9)
                    file = podcast_export.export_montage(master, montage, source, root / str(out), fmt="share") / "montaje.mp4"
                    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a", "-ac", "1", "-ar",
                                          "8000", "-f", "f32le", "-"], capture_output=True, check=True,
                                         **medios.flags_subprocess()).stdout
                    sound = np.frombuffer(raw, "<f4")
                    at = np.arange(len(sound)) / 8000
                    self.assertEqual([bool(abs((sound * np.exp(-2j * np.pi * h * at)).mean()) > 0.01)
                                      for h in (440, 700, 1100)], expected)

    def test_cut_across_block_boundary_and_plain_export_stays_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, info, master_path, master = self.synthetic(root)
            plan = plan_fixture(master, [0, 3.0, info["duracion"]])
            trims = editorial_trims.new_document(master["media"]["fingerprint"], info["duracion"])
            editorial_trims.add_cut(trims, 2.5, 3.5, origin="user")
            output = podcast_export.export_plan(master_path, plan, source, root / "out", trims=trims)
            first = medios.inspeccionar(output / "001.mp4")
            second = medios.inspeccionar(output / "002.mp4")
            self.assertAlmostEqual(first["duracion"], 2.5, delta=0.15)
            self.assertAlmostEqual(second["duracion"], info["duracion"] - 3.5, delta=0.15)
            # el mismo plan sin recortes va a otra carpeta y no se recorta
            plain = podcast_export.export_plan(master_path, plan, source, root / "out")
            self.assertNotEqual(plain, output)
            self.assertAlmostEqual(medios.inspeccionar(plain / "001.mp4")["duracion"], 3.0, delta=0.15)
            self.assertFalse(editorial_io.read_json(plain / "exports.json")["trimmed"])
            with self.assertRaisesRegex(ValueError, "otro video"):
                podcast_export.export_plan(master_path, plan, source, root / "x",
                                           trims={**trims, "media": {"size": 1}})


if __name__ == "__main__":
    unittest.main()
