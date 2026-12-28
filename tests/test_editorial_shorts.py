"""Documento de shorts, montaje y subtítulos con un episodio inventado, sin medios ni IA."""

import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import editorial_montaje as montaje
import editorial_shorts as shorts
import editorial_trims as trims
import premiere_json as cep

FP = {"size": 9, "hash_muestreado": "a", "inventario_sha256": "b"}


def episode(count, *, laughs=(), voices=2):
    """Una palabra cada medio segundo, de 0,4 s, en turnos de ocho palabras. `voz7` empieza en 3,5 s."""
    tracks = {t: {"label": f"Micro {t}", "words": [], "laughter": []} for t in "AB"[:voices]}
    for i in range(count):
        tid = "AB"[i // 8 % voices]
        tracks[tid]["words"].append({"word_id": f"{tid}-{i}", "track_id": tid, "speaker_id": f"{tid}-1",
                                     "text": f"voz{i}", "t_ini": i / 2, "t_fin": i / 2 + 0.4})
    tracks["A"]["laughter"] = [{"t_ini": a, "t_fin": b} for a, b in laughs]
    return {
        "media": {"duration": count / 2, "path": "/medios/episodio.mov", "fingerprint": FP}, "tracks": tracks,
        "speakers": {}, "conversation": {"utterances": [
            {"utterance_id": f"{t}-u", "word_ids": [w["word_id"] for w in track["words"]]} for t, track in tracks.items()]},
    }


def short(*segments, **fields):
    return {"short_id": "short-001", "title": "Una idea", "reason": "", "hook": "", "tone": "gracioso", "critique": "",
            "score": 80, "state": "proposed", "edited": False,
            "segments": [{"t_ini": a, "t_fin": b, "role": role} for a, b, role in segments], **fields}


def document(*rows, cuts=(), duration=100, **limits):
    doc = shorts.new_document(FP, duration, cuts, limits={"min_seconds": 1, "max_seconds": 60, "minimum": 1, **limits})
    doc["shorts"] = [dict(row, short_id=f"short-{i:03d}") for i, row in enumerate(rows, 1)]
    return shorts.validate(doc)


class DocumentTests(unittest.TestCase):
    def test_crossing_a_cut_splits_without_recovering_or_leaving_flashes(self):
        program = shorts.freeze([(10, 20), (20.1, 25), (40, 41)], 100)
        self.assertEqual(shorts.resolve(short((5, 30, "Gancho")), program), [(5, 10, "Gancho"), (25, 30, "Gancho")])
        # Una décima a cada lado de un corte no se vería.
        self.assertEqual(shorts.resolve(short((39.9, 50, "Cierre")), program), [(41, 50, "Cierre")])
        self.assertEqual(shorts.resolve(short((60, 60.1, "Eco")), program), [(60, 60.1, "Eco")])
        self.assertEqual(shorts.resolve(short((12, 18, "Fuera")), program), [])
        self.assertEqual(shorts.seconds(short((5, 30, "Gancho")), program), 10)
        self.assertEqual(program["seconds"], 84.1)

    def test_program_accepts_the_trims_document_and_ignores_disabled_cuts(self):
        doc = trims.new_document(FP, 100)
        trims.add_cut(doc, 10, 20)
        trims.add_cut(doc, 15, 30)
        trims.add_cut(doc, 50, 60, enabled=False)
        self.assertEqual(shorts.freeze(doc, 100)["cuts"], [[10, 30]])
        self.assertEqual(shorts.freeze(doc, 100)["digest"], shorts.freeze([(10, 30)], 100)["digest"])

    def test_a_changed_episode_marks_what_it_touches_and_loses_nothing(self):
        doc = document(short((0, 30, "A")), short((40, 60, "B")), short((70, 80, "C")), cuts=[(10, 12)])
        self.assertFalse(shorts.stale(doc, [(10, 12)]))
        cuts = [(10, 12), (45, 50), (65, 90)]
        self.assertTrue(shorts.stale(doc, cuts))
        before = copy.deepcopy(doc)
        fresh = shorts.refresh(doc, cuts)
        self.assertEqual(doc, before)
        self.assertFalse(shorts.stale(fresh, cuts))
        self.assertEqual([s["short_id"] for s in fresh["shorts"]], ["short-001", "short-002", "short-003"])
        one, two, three = fresh["shorts"]
        self.assertEqual(one["notice"], "")
        self.assertIn("le quita 5,0 s", two["notice"])
        self.assertIn("ya no contiene este short. Descártalo o", three["notice"])
        self.assertEqual(shorts.resolve(two, fresh["program"]), [(40, 45, "B"), (50, 60, "B")])
        self.assertEqual(shorts.validate(fresh), fresh)
        # Deshacer el corte devuelve los tramos, con su aviso.
        back = shorts.refresh(fresh, [(10, 12)])
        self.assertEqual(shorts.resolve(back["shorts"][2], back["program"]), [(70, 80, "C")])
        self.assertIn("recupera 10,0 s", back["shorts"][2]["notice"])

    def test_an_updated_episode_forgets_what_the_old_cut_did_not_allow(self):
        doc = document(short((0, 10, "A")), short((40, 50, "B")), cuts=[(10, 12)])
        montage = shorts.montage(doc["shorts"][0], doc, FP)
        montage["clips"][0]["source_fin"] = 13
        doc = shorts.with_short(doc, shorts.from_montage(doc["shorts"][0], montage, doc["program"]))
        doc["shorts"][1]["notice"] = "Escucha el final."
        self.assertIn("El episodio cortó", doc["shorts"][0]["notice"])
        self.assertEqual([s["notice"] for s in shorts.refresh(doc, [])["shorts"]], ["", "Escucha el final."])

    def test_deciding_clears_the_notice_only_while_the_short_exists(self):
        doc = shorts.refresh(document(short((0, 30, "A")), short((70, 80, "C"))), [(5, 6), (65, 90)])
        self.assertEqual(shorts.with_state(doc, "short-001", "accepted")["shorts"][0]["notice"], "")
        self.assertIn("ya no", shorts.with_state(doc, "short-002", "accepted")["shorts"][1]["notice"])
        with self.assertRaisesRegex(ValueError, "ya no existe"):
            shorts.with_state(doc, "short-009", "accepted")

    def test_save_and_load_keep_everything_and_reject_another_media(self):
        doc = document(short((0, 30, "A")), cuts=[(10, 12)])
        with TemporaryDirectory() as root:
            path = Path(root, "views", shorts.FILE)
            self.assertIsNone(shorts.load(path))
            shorts.save(path, doc)
            shorts.save(path, doc)
            self.assertEqual((doc["revision"], doc["next_id"]), (2, 2))
            self.assertEqual(shorts.load(path, fingerprint=FP, duration=100), doc)
            with self.assertRaisesRegex(ValueError, "otro medio"):
                shorts.load(path, fingerprint={**FP, "size": 1})

    def test_rejects_broken_documents(self):
        good = document(short((0, 30, "A")))
        for change in ({"schema": "otro"}, {"limits": {"minimum": 9, "maximum": 3}}, {"shorts": None},
                       {"shorts": [short((0, 200, "A"))]}, {"shorts": [short()]}, {"program": None},
                       {"shorts": [short((0, 5, "A"), state="raro")]}, {"shorts": [short((0, 5, "A"))] * 2}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                shorts.validate({**good, **change})


class MontageTests(unittest.TestCase):
    def setUp(self):
        self.doc = document(short((40, 44, "Gancho"), (5, 30, "Historia"), reorder_reason="Abre fuerte"), cuts=[(10, 20)])
        self.short = self.doc["shorts"][0]
        self.program = self.doc["program"]
        self.montage = shorts.montage(self.short, self.doc, FP)

    def back(self, montage):
        return shorts.from_montage(self.short, montage, self.program)

    def test_segments_follow_each_other_from_zero(self):
        self.assertEqual(montaje.validate_document(self.montage, fingerprint=FP, duration=100), self.montage)
        self.assertEqual([(p["seq_ini"], p["seq_fin"], p["source_ini"]) for p in montaje.program(self.montage)],
                         [(0, 4, 40), (4, 9, 5), (9, 19, 20)])
        self.assertEqual([c["label"] for c in self.montage["clips"]], ["Gancho", "Historia", "Historia"])
        self.assertEqual(self.montage["short_id"], "short-001")

    def test_untouched_montage_is_the_same_short(self):
        self.assertEqual(self.back(self.montage), self.short)

    def test_order_edges_and_removed_or_split_segments_come_back(self):
        first, second, third = (c["clip_id"] for c in self.montage["clips"])
        doc, _ = montaje.move(self.montage, first, 100)
        doc = montaje.ripple_trim(doc, second, "start", 2)
        doc, (_, right) = montaje.split(doc, third, 8)
        doc, _ = montaje.remove(doc, right["clip_id"])
        edited = self.back(doc)
        self.assertTrue(edited["edited"])
        self.assertEqual([(s["t_ini"], s["t_fin"], s["role"]) for s in edited["segments"]],
                         [(7, 10, "Historia"), (20, 25, "Historia"), (40, 44, "Gancho")])
        self.assertEqual((edited["reorder_reason"], edited["notice"]), ("", ""))
        self.assertEqual(self.short["edited"], False)
        self.assertEqual(shorts.with_short(self.doc, edited)["shorts"][0]["segments"], edited["segments"])

    def test_the_program_wins_over_an_extended_edge(self):
        doc = copy.deepcopy(self.montage)
        doc["clips"][1]["source_fin"] = 13
        doc["clips"][2]["seq_ini"] = 30  # También deja un hueco.
        edited = self.back(montaje.validate_document(doc))
        self.assertEqual([(s["t_ini"], s["t_fin"]) for s in edited["segments"]], [(40, 44), (5, 10), (20, 30)])
        self.assertIn("3,0 s", edited["notice"])
        self.assertEqual(shorts.montage(edited, self.doc, FP)["clips"][2]["seq_ini"], 9)

    def test_camera_and_role_of_added_clips_are_kept(self):
        doc = copy.deepcopy(self.montage)
        doc["clips"][0]["camera"] = 1
        doc, _ = montaje.add_clip(doc, 28, 33)
        doc, _ = montaje.add_clip(doc, 60, 62)
        edited = self.back(doc)
        self.assertEqual([s["role"] for s in edited["segments"][-2:]], ["Historia", "Fragmento"])
        self.assertEqual(edited["segments"][0]["camera"], 1)
        again = shorts.montage(shorts.with_short(self.doc, edited)["shorts"][0], self.doc, FP)
        self.assertEqual(again["clips"][0]["camera"], 1)
        self.assertNotIn("camera", again["clips"][1])

    def test_an_empty_montage_is_not_saved(self):
        with self.assertRaisesRegex(ValueError, "sin contenido"):
            self.back(montaje.remove_many(self.montage, [c["clip_id"] for c in self.montage["clips"]]))


class CaptionTests(unittest.TestCase):
    def setUp(self):
        self.master = episode(200, laughs=[(90.41, 90.49)])

    def captions(self, *segments, cuts=()):
        doc = document(short(*segments), cuts=cuts)
        result = cep.short_captions(self.master, doc["shorts"][0], doc["program"])
        self.check(result)
        return result

    def check(self, result):
        """Lo que exige el panel de Premiere y, además, cada palabra en el instante en que suena."""
        total = result["duration_seconds"]
        starts = [b["start"] for b in result["blocks"]] + [total]
        for block, end in zip(result["blocks"], starts[1:]):
            segment = result["segments"][block["segment_index"] - 1]
            self.assertAlmostEqual(block["end"], end)
            self.assertLess(block["start"], block["end"])
            self.assertEqual(block["text"], " ".join(w["text"] for w in block["words"]))
            self.assertAlmostEqual(block["start"], segment["start"] + block["source_start"] - segment["source_start"])
            self.assertAlmostEqual(max(w["end"] for w in block["words"]), block["source_end"])
            for word in block["words"]:
                self.assertTrue(segment["source_start"] <= word["start"] < word["end"] <= segment["source_end"])
                self.assertAlmostEqual(word["short_start"] - segment["start"], word["start"] - segment["source_start"])
                self.assertAlmostEqual(word["short_end"] - word["short_start"], word["end"] - word["start"])
                self.assertAlmostEqual(word["start"], int(word["text"][3:]) / 2, delta=0.21)

    @staticmethod
    def said(result):
        return [(w["text"], w["short_start"]) for b in result["blocks"] for w in b["words"]]

    def test_follow_the_voice_across_segments_cuts_and_a_moved_hook(self):
        result = self.captions((40, 42, "Gancho"), (8, 14, "Historia"), cuts=[(10, 12)])
        self.assertEqual(self.said(result), [
            ("voz80", 0), ("voz81", 0.5), ("voz82", 1), ("voz83", 1.5),
            ("voz16", 2), ("voz17", 2.5), ("voz18", 3), ("voz19", 3.5),
            ("voz24", 4), ("voz25", 4.5), ("voz26", 5), ("voz27", 5.5)])
        self.assertEqual((result["schema"], result["short_id"], result["title"], result["duration_seconds"]),
                         ("shorts-captions/1", "short-001", "Una idea", 6))
        self.assertEqual(result["segments"][2], {"start": 4, "end": 6, "source_start": 12, "source_end": 14, "role": "Historia"})
        self.assertEqual(result["blocks"][0]["words"][0],
                         {"word_id": "A-80", "speaker_id": "A-1", "track_id": "A", "start": 40, "end": 40.4,
                          "text": "voz80", "short_start": 0, "short_end": 0.4})

    def test_a_word_split_by_hand_stays_only_if_most_of_it_is_heard(self):
        result = self.captions((10.1, 12.3, "A"), (20.3, 22.1, "B"))
        self.assertEqual([t for t, _ in self.said(result)],
                         ["voz20", "voz21", "voz22", "voz23", "voz24", "voz41", "voz42", "voz43"])
        first, last = result["blocks"][0]["words"][0], result["blocks"][-1]["words"][-1]
        self.assertEqual((first["short_start"], first["short_end"]), (0, 0.3))
        self.assertEqual((last["short_start"], last["short_end"]), (3.4, 3.8))

    def test_stretched_and_empty_words_do_not_break_the_export(self):
        words = self.master["tracks"]["A"]["words"]
        words[4].update(t_fin=words[4]["t_ini"] + 9)  # voz4 suena al principio y el alineador la estiró.
        words[5].update(t_fin=words[5]["t_ini"])
        words[6]["text"] = "<voz6>"
        result = self.captions((0, 8, "A"), cuts=[(2.45, 2.5)])
        self.assertEqual([t for t, _ in self.said(result)], [f"voz{i}" for i in range(16)])

    def talk(self, *rows):
        """[(micro, texto, inicio, fin)] en el orden en que lo dijo cada voz. Un «+» delante lo pega a lo anterior."""
        for track in self.master["tracks"].values():
            track["words"] = []
        for i, (tid, text, a, b) in enumerate(rows):
            self.master["tracks"][tid]["words"].append(
                {"word_id": f"{tid}-{i:03d}", "track_id": tid, "speaker_id": f"{tid}-1", "text": text.lstrip("+"),
                 "t_ini": a, "t_fin": b, **({"glued": True} if text.startswith("+") else {})})
        doc = document(short((10, 20, "A")))
        result = cep.short_captions(self.master, doc["shorts"][0], doc["program"])
        for block, after in zip(result["blocks"], [*result["blocks"][1:], None]):
            words, end = block["words"], after["start"] if after else result["duration_seconds"]
            self.assertEqual(len({w["speaker_id"] for w in words}), 1, block["text"])
            self.assertEqual(block["text"], " ".join(w["text"] for w in words), "El panel lo compara.")
            self.assertGreaterEqual(round(end - block["start"], 3), cep.READ, block["text"])
            self.assertAlmostEqual(block["start"], words[0]["short_start"])
            self.assertLessEqual(block["speech_end"], end + 0.001)
            self.assertEqual([w["start"] for w in words], sorted(w["start"] for w in words))
        self.blocks = result["blocks"]
        return [(b["words"][0]["track_id"], b["text"]) for b in self.blocks]

    def test_voices_that_overlap_are_read_one_after_the_other(self):
        one = [("B", text, 11 + i / 4, 11.2 + i / 4) for i, text in enumerate("Es una esponja con forma de pan.".split())]
        two = [("A", text, 11.8 + i / 4, 12 + i / 4) for i, text in enumerate("Eso es muy fuerte, hay gente.".split())]
        self.assertEqual(self.talk(*one, *two), [
            ("B", "Es una esponja con forma de pan."), ("A", "Eso es muy fuerte,"), ("A", "hay gente.")])
        # Un «sí» encima de la última palabra también se puede leer, sin salir del short.
        self.assertEqual(self.talk(("B", "Se", 19, 19.2), ("B", "acabó.", 19.2, 19.9), ("A", "Sí.", 19.8, 19.95)),
                         [("B", "Se acabó."), ("A", "Sí.")])

    def test_words_the_aligner_misplaced_or_stretched_are_read_in_order(self):
        self.assertEqual(self.talk(
            ("B", "Adiós.", 10.2, 10.5), ("B", "es", 10.6, 14.2), ("B", "la", 14.3, 14.4), ("B", "que", 14.4, 14.5),
            ("B", "aguanta?", 14, 19), ("A", "Un", 15.5, 15.6), ("A", "cactus.", 15.6, 16)),
            [("B", "Adiós."), ("B", "es la que aguanta?"), ("A", "Un cactus.")])
        self.assertEqual(self.talk(("B", "amasar", 11, 11.4), ("B", "y", 12.1, 12.12), ("B", "ahí", 11.5, 11.9), ("B", "ya", 11.9, 12)),
                         [("B", "amasar y ahí ya")])
        self.assertEqual([w["word_id"] for w in cep.words(self.master)], ["B-000", "B-002", "B-003", "B-001"],
                         "El orden que numera la IA no cambia.")

    def test_quick_answers_are_read_in_the_order_they_were_said(self):
        said = [("A", "¿Cuánto?"), ("B", "Diez."), ("A", "No."), ("B", "Ocho."), ("A", "Tampoco.")]
        for length in (0.3, 0.37):  # Con un hueco entre réplicas y pisándose un poco.
            with self.subTest(length=length):
                rows = [(tid, text, 11 + i * 0.35, 11 + i * 0.35 + length) for i, (tid, text) in enumerate(said)]
                self.assertEqual(self.talk(*rows), said)

    def test_a_voice_that_goes_on_after_an_answer_is_read_after_it(self):
        self.assertEqual(self.talk(("A", "vale", 11, 11.3), ("B", "Sí.", 11.35, 11.6), ("A", "pues", 11.65, 11.95)),
                         [("A", "vale"), ("B", "Sí."), ("A", "pues")])
        # Con otra voz encima, la frase no se parte por el número de palabras: su final se leería tarde.
        said = [("A", text, 11 + i / 5, 11.2 + i / 5) for i, text in enumerate("y es que ya no sé si me va a dar.".split())]
        self.assertEqual(self.talk(*said, ("B", "Claro.", 11.6, 12)), [("A", "y es que ya no sé si me va a dar."), ("B", "Claro.")])

    def test_words_that_step_on_the_next_one_do_not_fill_the_line(self):
        words = "Estas palabras larguísimas terminan encima de las siguientes siempre".split()
        self.talk(*(("A", text, 11 + i / 4, 11.6 + i / 4) for i, text in enumerate(words)))
        self.assertLessEqual(max(len(b["text"]) for b in self.blocks), cep.LINE + 1)

    def test_a_late_block_keeps_the_rhythm_of_its_words(self):
        result = self.talk(("B", "ni", 11, 11.3), ("B", "una", 11.3, 11.6), ("B", "gota.", 11.6, 12.2),
                           ("A", "No", 11.4, 11.6), ("A", "me", 11.6, 11.7), ("A", "digas.", 11.7, 12))
        self.assertEqual(result, [("B", "ni una gota."), ("A", "No me digas.")])
        late = self.blocks[1]["words"]
        self.assertGreater(late[0]["start"], 11.45)
        self.assertEqual([round(w["start"] - late[0]["start"], 3) for w in late], [0, 0.2, 0.3])

    def test_a_flash_joins_its_neighbour(self):
        self.assertEqual(self.talk(("A", "No,", 11, 11.2), ("A", "no,", 11.2, 11.4), ("A", "para", 11.4, 11.6), ("A", "nada.", 11.6, 12)),
                         [("A", "No, no, para nada.")])

    def test_a_figure_or_a_web_is_read_as_one_word(self):
        web = [("B", "www", 14, 14.6), ("B", "+.el", 15.2, 15.5), ("B", "+-horno", 15.5, 16), ("B", "+.com.", 16.7, 17.4)]
        said = self.talk(("A", "Cobraba", 11, 11.4), ("A", "2", 11.4, 11.5), ("A", "+.400", 11.5, 12.2), ("A", "euros.", 12.2, 12.6),
                         ("B", "Mira", 13.6, 13.9), *web[:2], ("A", "Vale.", 15.3, 15.5), *web[2:])
        self.assertEqual(sorted(said), [("A", "Cobraba 2.400 euros."), ("A", "Vale."), ("B", "Mira www.el-horno.com.")])
        figure = self.blocks[0]["words"][1]
        self.assertEqual((figure["word_id"], figure["start"], figure["end"]), ("A-001", 11.4, 12.2))
        # Los cortes y la IA siguen contando los trozos, cada uno con sus tiempos.
        self.assertEqual([w["t_fin"] for w in cep.words(self.master) if w["track_id"] == "B"], [13.9, 14.6, 15.5, 16, 17.4])

    def test_a_figure_from_an_older_transcription_is_read_as_one_word_too(self):
        self.assertEqual(self.talk(("A", "Un", 11, 11.2), ("A", "3", 11.2, 11.4), ("A", ",5", 11.4, 11.8), ("A", "%", 11.8, 12.2)),
                         [("A", "Un 3,5%")])
        self.assertEqual(self.talk(("A", "a", 11, 11.2), ("A", "-5", 11.2, 11.6), ("A", "dijo", 11.6, 11.8), ("A", ".50", 11.8, 12.2)),
                         [("A", "a -5 dijo .50")])
        # El corte se lleva el principio de la cifra: lo que se oye del resto no se pega a otra palabra.
        self.talk(("A", "Eran", 11, 11.4), ("A", "2", 11.4, 12), ("A", ".400", 12.1, 12.6))
        doc = document(short((10, 20, "A")), cuts=[(11.4, 12.05)])
        result = cep.short_captions(self.master, doc["shorts"][0], doc["program"])
        self.assertEqual([w["text"] for b in result["blocks"] for w in b["words"]], ["Eran", ".400"])

    def test_a_short_with_only_laughter_has_no_captions(self):
        self.assertEqual(self.captions((90.41, 90.49, "Risa"))["blocks"], [])

    def test_a_removed_short_says_so(self):
        with self.assertRaisesRegex(ValueError, "ya no está en el episodio"):
            self.captions((10, 14, "A"), cuts=[(5, 20)])


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.master = episode(200, laughs=[(90.41, 90.49)])

    def test_active_shorts_make_a_valid_panel_file(self):
        doc = document(short((40, 42, "Gancho"), (8, 14, "Historia")), short((20, 30, "B"), state="disabled"),
                       short((60, 75, "C"), (90.41, 90.49, "Risa"), title="Otra", state="accepted"),
                       cuts=[(10, 12)], min_seconds=7, max_seconds=14)
        plan = cep.shorts_from(self.master, doc)
        self.assertEqual((plan["schema"], plan["source_name"], [c["id"] for c in plan["clips"]]),
                         ("podcast-shorts/1", "episodio.mov", ["short-001", "short-003"]))
        # Lo ajustado a mano manda sobre los límites de la búsqueda, que el panel comprueba.
        self.assertEqual((plan["min_clip_seconds"], plan["max_clip_seconds"], plan["minimum_clips"]), (6, 15.08, 1))
        first, second = plan["clips"]
        self.assertEqual([(s["start"], s["end"]) for s in first["segments"]], [(40, 42), (8, 10), (12, 14)])
        self.assertTrue(first["reorder_reason"])
        self.assertEqual(first["hook_quote"].split()[:2], ["voz80", "voz81"])
        self.assertEqual(first["segments"][0]["first_utterance_id"], "A-u")
        self.assertIsNone(second["reorder_reason"])
        self.assertIsNone(second["segments"][1]["first_utterance_id"])
        self.assertTrue(plan["proposal_id"])

    def test_explains_what_the_panel_cannot_mount(self):
        for rows, message in (
            ([short((0, 5, "A"), (4, 9, "B"))], "repite un fragmento"),
            ([short((0, 5, "A")), short((0, 5, "B"), title="Igual")], "mismo montaje"),
            ([short((0, 5, "A"), state="disabled")], "entre 1 y 100"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                cep.shorts_from(self.master, document(*rows))


if __name__ == "__main__":
    unittest.main()
