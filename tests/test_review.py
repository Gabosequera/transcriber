"""La revisión sin ventana: ajustes del borrador, pedidos, planos y lista por revisar. Todo inventado."""

import copy
import os
import threading
import time
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from test_podcast_pauses import APPROVED, Episode, answer, item
from test_program_view import Editor

import angle_director
import app_paths
import automatico_ui
import codex_podcast as podcast
import codex_ui
import editorial_angles
import editorial_layers
import editorial_trims as trims
import episode_flow_ui
import marcas
import pause_analysis
import premiere_json as cep
import review_list
import sequence_retime
from agent_process import LoginRequired
from angles_control import Angles
from codex_ui import Studio, settings
from editorial_io import atomic_write_json, forget_project, read_json, watch_project
from editorial_layers import LayerStore
from editorial_layers_ui import LayersController
from editorial_montaje_ui import MontageController
from program_view import ProgramView
from review_list import ReviewList
from voice_review import Review
from voice_review_ui import VoiceLanes

G = (4, 1000)
CHOICE = {"agent": "claude", "model": "opus", "effort": "high"}
PROPOSAL = {"summary": "Dos desvíos.", "items": [item(3, 5, "Inicio"), item(24, 26, "Anécdota")],
            "pauses": [answer("P001", "tighten"), answer("P002", "keep", "Se lo piensa."),
                       answer("P003", "keep", "Da peso."), answer("P004", "remove", "Aire muerto.")]}


class Workspace(Episode):
    """Los módulos de verdad sobre un episodio de dos voces y dos cámaras. El editor no tiene ventana."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(app_paths, "STATE_DIR", self.root / "estado"))
        self.ask = self.enterContext(patch("ai_agents.ask"))
        self.build(self.episode())

    def episode(self):
        """Ana habla todo el rato. Bruno entra al final, encima de ella y con una palabra dudosa."""
        master = copy.deepcopy(self.master)
        a = master["tracks"]["A"]["words"]
        begin = self.start(56)
        b = [{"t_ini": round(begin + 0.1 + i * 0.5, 3), "t_fin": round(begin + 0.5 + i * 0.5, 3), "track_id": "B",
              "speaker_id": "B1", "word_id": f"b{i}", "text": f"eco{i}", "speaker_assignment": "nearest" if i else "x"}
             for i in range(3)]
        master["tracks"]["A"].update(label="Micro A", focus=True)
        master["tracks"]["B"] = {"words": b, "laughter": [], "label": "Micro B", "focus": True}
        master["speakers"] = {"A1": {"speaker_id": "A1", "label": "Ana", "track_id": "A"},
                              "B1": {"speaker_id": "B1", "label": "Bruno", "track_id": "B"}}
        master["conversation"] = {"overlap_groups": [], "utterances": [
            {"utterance_id": tid, "track_id": tid, "speaker_id": tid + "1", "t_ini": rows[0]["t_ini"],
             "t_fin": rows[-1]["t_fin"], "word_ids": [w["word_id"] for w in rows], "text": ""}
            for tid, rows in (("A", a), ("B", b))]}
        return master

    def build(self, master):
        for folder in ("views", "layers"):
            (self.root / folder).mkdir(exist_ok=True)
        atomic_write_json(self.root / "master.json", master)
        info = {"path": str(self.root / "ensayo.tseq"), "duracion": self.total, "sequence_fp": self.cuts["media"],
                "sequence": {"camera": 0, "program": self.total, "tracks": []}, "pistas": [],
                "videos": [{"path": f"c{i}", "label": f"C{i + 1}", "parts": [
                               {"path": f"c{i}", "label": f"C{i + 1}", "offset": 0, "scale": 1, "duration": self.total}]}
                           for i in range(2)]}
        editor = Editor(info)
        editor.reg, editor.timeline_view, editor._refresh_view = None, Mock(), Mock()
        editor.tl.winfo_width.return_value, editor.tl.bbox.return_value = 1008, (10, 10, 60, 30)
        editor.tl.winfo_y.return_value, view = 6, editor.timeline_view
        view.canvasy.return_value, view.winfo_height.return_value = 0, 400
        editor._redibujar = Mock()
        w = self.w = SimpleNamespace(
            editor=editor, info=info, plan=None, trims=copy.deepcopy(self.cuts), trims_path=self.root / "views/trims.json",
            worker=None, processing=False, cancel=threading.Event(), events=Queue(), transcript=None, inspector=Mock(),
            angles_button=Mock(), pipeline_title=Mock(), f=Mock(), activity=Mock(), log=[], _skip_intervals=[],
            montage=SimpleNamespace(mode="source", doc=None, _after_write=Mock()), set_mode=Mock(),
            sources=SimpleNamespace(loading=False), flow=SimpleNamespace(doc=None, remembered="codex"),
            projects=SimpleNamespace(current=None, pending=None, ready=lambda: True), _refresh_plan_buttons=Mock(),
            _refresh_trims_status=Mock(), _master_path=lambda: self.root / "master.json")
        w._append_log = w.log.append
        w._reindex_trims, w._background, w._background_done = self.reindex, self.background, self.finished
        w.voices, w.codex, w.layers = VoiceLanes(w), Studio(w), LayersController(w)
        w.program, w.angles, w.review_list = ProgramView(w), Angles(w), ReviewList(w)
        w.layers.store = LayerStore(self.root, master)
        w.voices.load(Review(self.root, master))
        w.angles.load(self.root, info)
        w.codex.catalogs = {"claude": {"opus": ["high"]}}
        self.review = w.codex.review
        self.measured_path = self.root / "views/pauses.json"
        return w

    def reindex(self):
        self.w._skip_intervals = trims.enabled_intervals(self.w.trims)
        self.w.program.changed()
        self.w.angles.edited()

    def background(self, work, *, label):
        self.w.cancel, self.w.processing = threading.Event(), True
        self.w.worker = threading.Thread(target=work, daemon=True)
        self.w.worker.start()

    def finished(self):
        self.w.processing = False

    def pump(self):
        """Lo que hace la app cada 100 ms, hasta que no queda trabajo."""
        limit = time.monotonic() + 20
        while time.monotonic() < limit:
            alive = self.w.worker is not None and self.w.worker.is_alive()
            while not self.w.events.empty():
                self.w.codex.event(self.w.events.get())
            if not alive and self.w.events.empty() and not self.w.processing:
                return
            time.sleep(0.005)
        self.fail("El trabajo no terminó.")

    def propose(self, *answers, pauses=True, **changes):
        replies = iter(answers or [copy.deepcopy(PROPOSAL), APPROVED])

        def reply(*_, **__):
            found = next(replies)
            if isinstance(found, Exception):
                raise found
            return found() if callable(found) else found

        self.ask.side_effect = reply
        done = Mock()
        options = {"target_seconds": 5, **({"pauses": "balanced"} if pauses else {}), **changes.pop("options", {})}
        self.w.codex.propose(options, **{**CHOICE, "pauses": self.measured if pauses else None, "on_done": done, **changes})
        self.pump()
        done.assert_called_once()
        return done.call_args.args

    def cut_by_hand(self, a, b):
        document = copy.deepcopy(self.w.trims)
        trims.add_cut(document, a, b)
        self.w.codex._commit_cuts(document, "corte a mano")
        self.w.layers._after_write()

    def protect(self, a, b, state="accepted"):
        """Una zona de la persona, o una nota si aún no decide nada."""
        others = [layer for layer in self.w.layers.all() if layer["layer_id"] != "autor"]
        zone = {"item_id": "z", "state": state, "label": "Presentación", "comment": "", "ranges": [{"t_ini": a, "t_fin": b}]}
        self.w.layers.all = lambda: [*others, {"layer_id": "autor", "items": [zone]}]
        self.w.layers._after_write()

    def arrange(self, *rows):
        """Varias zonas de la persona, en el orden en que están en memoria."""
        items = [{"item_id": key, "state": "proposed", "label": key, "comment": "", "ranges": [{"t_ini": a, "t_fin": a + 1}]}
                 for key, a in rows]
        others = [layer for layer in self.w.layers.all() if layer["layer_id"] != "autor"]
        self.w.layers.all = lambda: [*others, {"layer_id": "autor", "items": items}]

    def earlier(self, draft, **changes):
        """El mismo borrador, guardado cuando no se anotaba lo que se decía."""
        fields = {k: v for k, v in draft.items() if k not in ("id", "created", "_revision", "_digest", "said")}
        self.w.codex.archive().create({**fields, **changes})

    def reopen(self):
        """Cerrar y abrir el proyecto: se pierde el historial y se lee todo del disco."""
        self.w.layers.history.clear()
        self.w.trims = trims.load_document(self.w.trims_path) or copy.deepcopy(self.cuts)
        self.w.codex = Studio(self.w)
        self.w.codex.catalogs = {"claude": {"opus": ["high"]}}
        self.review = self.w.codex.review
        self.review.restore()

    def open_version(self, draft):
        """Lo que hace el menú de versiones de la ventana."""
        self.review._preview(self.w.codex.archive().load(draft["id"]), compatible=True)

    def window(self, *drafts, then=lambda: None):
        """Abrir la ventana, elegir esas versiones en Borradores y cerrarla."""
        codex, review = self.w.codex, self.review
        with patch.multiple(codex, win=Mock(), composer=Mock(), show_activity=Mock(), cancel_sign_in=Mock(),
                            remember_draft=Mock(), create=True), patch("codex_ui.destroy_view"), \
                patch("codex_review_ui.destroy_view"), \
                patch.object(review, "_render", lambda *_: setattr(review, "frame", Mock())):
            for draft in drafts:
                review.show(version=draft["id"])
            then()
            codex.close()

    def later(self):
        """Los avisos que esperan a que termine la acción. Devuelve el último que se ve."""
        for call in self.w.f.after.call_args_list:
            call.args[1](*call.args[2:])
        self.w.f.after.reset_mock()
        return self.w.editor.said[-1]

    def cameras(self, **fields):
        doc = editorial_angles.new_document(self.cuts["media"], self.total, 2)
        doc.update(cameras=[["A1"], ["B1"]], **fields)
        self.w.angles.save(doc)
        self.w.angles.edited()

    def shown(self, key):
        return self.review.find(key)

    def saved(self):
        return read_json(self.root / "views/draft-edits.json")["edits"]


class AdjustTests(Workspace):
    def test_adjusting_undoing_and_reopening(self):
        draft, error = self.propose()
        self.assertEqual((draft["status"], error, self.review.pending), ("approved", None, True))
        first = self.review.proposal
        self.assertIs(first, self.review.proposal)
        self.assertEqual(self.w.program.document, first)
        before = self.shown("w3-5")
        a, b = before["t_ini"], before["t_fin"]

        moved = self.review.set_range("w3-5", a + 0.3, b)
        self.assertEqual((moved["t_ini"], moved["t_fin"], moved["edited"]), (round(a + 0.3, 3), b, True))
        self.assertEqual(self.saved(), {"w3-5": {"t_ini": round(a + 0.3, 3)}})
        self.assertIsNot(self.review.proposal, first)
        self.assertIn((round(a + 0.3, 3), b), [tuple(r) for r in self.w.program.cuts])
        kept = self.review.set_keep("w24-26", True)
        self.assertEqual((kept["enabled"], kept["kept"]), (False, True))
        self.assertEqual(self.review.set_keep("p20-21", False)["t_ini"], self.measured["pauses"][1]["cut"]["remove"][0])
        self.assertEqual(self.w._skip_intervals, [])

        for expected in ({"w3-5", "w24-26"}, {"w3-5"}, set()):
            self.w.layers.undo()
            self.assertEqual(set(self.saved()), expected)
        self.assertEqual(self.shown("w3-5"), before)
        for _ in range(3):
            self.w.layers.undo(redo=True)
        self.assertEqual(set(self.saved()), {"w3-5", "w24-26", "p20-21"})
        self.review.restore_piece("p20-21")
        self.assertEqual(next(r for r in self.review.report.pauses if r["key"] == "p20-21")["reason"], "Se lo piensa.")

        document = self.review.proposal
        for announce in (True, False):  # Tras cambiar las pistas manda el mensaje de ese cambio.
            self.w.editor.said.clear()
            self.w.codex = Studio(self.w)
            self.w.codex.review.restore(announce=announce)
            self.assertEqual(podcast.decisions(self.w.codex.review.proposal), podcast.decisions(document))
            self.assertEqual(any("Borrador guardado" in text for text in self.w.editor.said), announce)

    def test_an_edge_left_right_at_the_word_is_also_an_adjustment(self):
        self.propose()
        piece, end = self.shown("w24-26"), self.end(26)
        self.assertGreater(piece["t_fin"], end)  # Llega hasta donde calla la palabra.
        moved = self.review.set_range("w24-26", piece["t_ini"], end)
        self.assertEqual((moved["t_ini"], moved["t_fin"], moved["edited"], moved["by"]), (piece["t_ini"], end, True, "user"))
        self.review.accept(ask=False)
        # Marcado así, otra pasada de la IA no se lo lleva.
        self.assertEqual([c["edited"] for c in self.w.trims["cuts"] if c["t_fin"] == end], [True])

    def test_an_edge_stops_at_its_limits_and_the_impossible_is_explained(self):
        self.propose()
        end = self.shown("w3-5")["t_fin"]
        wide = self.review.set_range("w3-5", -50, end)
        self.assertEqual([wide["t_ini"], wide["t_fin"]], [wide["limits"][0], end])
        self.w.layers.undo()
        steps = len(self.w.layers.history)
        piece = self.shown("w3-5")
        self.review.set_range("w3-5", piece["t_ini"], piece["t_fin"])
        for change, message in ((lambda: self.review.set_range("w3-5", 2, 2.01), "al menos"),
                                (lambda: self.review.set_keep("w1-2", True), "ya no está"),
                                (lambda: self.review.set_range("w3-5", float("nan"), 3), "Borde"),
                                (lambda: self.review.set_range("w3-5", 0, 900), "mínimo")):
            with self.assertRaisesRegex(ValueError, message):
                change()
        self.w.processing = True
        with self.assertRaisesRegex(ValueError, "Espera"):
            self.review.set_keep("w3-5", True)
        self.assertEqual(len(self.w.layers.history), steps)

    def test_a_draft_that_misses_an_original_says_which_one_and_waits_for_it(self):
        self.propose()
        note = "No se encuentra un original válido en Cámara 1.mov."
        with patch("codex_editor.cep.podcast", side_effect=ValueError(note)):
            self.assertRaisesRegex(ValueError, note, self.review.accept, ask=False)
            self.review._preview(self.review.current, 0, compatible=True)  # Como al abrir la conversación mientras falta.
            self.assertIsNone(self.review.report.document)
            self.assertRaisesRegex(ValueError, note, self.review.accept, ask=False)
        self.assertEqual(self.w.trims["cuts"], [])
        self.assertTrue(self.review.accept(ask=False), "Ya está el archivo.")

    def test_accept_and_discard_return_everything_with_undo(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        proposal = copy.deepcopy(self.review.proposal)
        self.assertTrue(self.review.accept(ask=False))
        self.assertEqual((self.review.pending, self.review.proposal, self.saved()), (False, None, {}))
        self.assertEqual(podcast.choices(self.w.trims), podcast.choices(proposal))
        self.assertEqual(read_json(self.w.trims_path)["cuts"], self.w.trims["cuts"])
        self.assertEqual(self.w.codex.archive().load(draft["id"])["status"], "accepted")
        with self.assertRaisesRegex(ValueError, "no se puede aplicar"):
            self.review.accept(ask=False)

        self.w.layers.undo()
        self.assertEqual((self.w.trims["cuts"], set(self.saved())), ([], {"w24-26"}))
        self.assertEqual(podcast.choices(self.review.proposal), podcast.choices(proposal))
        self.w.layers.undo(redo=True)
        self.assertEqual((bool(self.w.trims["cuts"]), self.review.pending, self.saved()), (True, False, {}))
        self.w.layers.undo()

        with patch("codex_review_ui.messagebox.askyesno", side_effect=[False, True]) as question:
            self.assertFalse(self.review.discard())
            self.assertTrue(self.review.pending)
            self.assertTrue(self.review.discard())
        self.assertIn("1 ajuste tuyo", question.call_args.args[1])
        self.assertEqual((self.review.proposal, self.saved(), self.w.trims["cuts"]), (None, {}, []))
        self.w.layers.undo()
        self.assertEqual((set(self.saved()), self.review.pending), ({"w24-26"}, True))

    def test_a_version_that_cannot_be_archived_keeps_its_adjustments(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        with patch("codex_drafts.DraftStore.update", side_effect=OSError("Disco lleno")), self.assertRaises(ValueError):
            self.review.discard(ask=False)
        self.assertEqual((self.review.pending, set(self.saved())), (True, {"w24-26"}))

    def test_an_older_draft_is_seen_and_applied_as_always(self):
        plain = {k: v for k, v in PROPOSAL.items() if k != "pauses"}
        draft, _ = self.propose(plain, APPROVED, pauses=False)
        self.assertFalse({"pauses", "edits", "pause_changes"} & set(draft))
        report = podcast.inspect_draft(self.w.codex.current_master(), self.w.layers.all(), self.w.trims, draft)
        self.assertEqual(self.review.report.intervals, report.intervals)
        self.assertEqual(self.review._counted(draft, report), ["2 recortes"])
        self.assertEqual(self.review._counted(draft, None), ["2 recortes"])
        self.assertFalse((self.root / "views/draft-edits.json").exists())
        self.review.accept(ask=False)
        self.assertEqual(podcast.choices(self.w.trims), podcast.choices(draft["document"]))
        self.assertNotIn("pauses", self.w.trims)

    def test_own_cuts_and_zones_rebuild_the_draft_and_win(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        document, piece = self.review.proposal, self.shown("w3-5")
        by_hand = (piece["t_ini"] - 0.4, piece["t_ini"] + 0.3)
        self.cut_by_hand(*by_hand)
        both = self.review.proposal
        self.assertEqual((both, self.shown("w24-26")["kept"]), (self.w.program.document, True))
        removed = trims.enabled_intervals(both)
        self.assertTrue(any(a <= by_hand[0] and b >= piece["t_fin"] for a, b in removed), removed)
        self.assertEqual(len(self.w.trims["cuts"]), 1)
        self.protect(self.start(20), self.end(21), "proposed")
        self.assertEqual(podcast.choices(self.review.proposal), podcast.choices(both))
        self.protect(piece["t_fin"] - 0.2, piece["t_fin"] + 1)
        self.assertTrue(self.review.pending)
        self.assertFalse(any(b > piece["t_fin"] - 0.2 and a < piece["t_fin"] for a, b in self.review.report.intervals))
        self.protect(0, 0.1, "proposed")

        self.reopen()
        self.assertEqual(podcast.choices(self.review.proposal), podcast.choices(both))
        self.assertTrue(self.review.accept(ask=False))
        self.assertEqual(podcast.choices(self.w.trims), podcast.choices(both))
        self.w.layers.undo()
        self.assertEqual((len(self.w.trims["cuts"]), podcast.choices(self.review.proposal)), (1, podcast.choices(both)))
        self.cut_by_hand(self.start(50), self.end(51))
        for _ in range(2):
            self.w.layers.undo()
            self.assertTrue(self.review.pending)
        self.assertEqual(self.w.f.after.call_args_list, [])
        self.w.codex._commit_cuts({**self.w.trims, "cuts": []}, "borrar")
        self.w.layers._after_write()
        self.assertEqual(podcast.choices(self.review.proposal)["cuts"], podcast.choices(document)["cuts"])
        self.assertEqual(self.review._verified()["id"], draft["id"])

    def test_an_own_cut_that_leaves_no_room_for_the_draft_says_so(self):
        self.propose(options={"target_seconds": self.total - 12})
        self.assertTrue(self.review.proposal)
        self.cut_by_hand(self.start(41), self.end(60))
        self.assertEqual((self.review.pending, self.review.proposal), (True, None))
        self.assertRegex(self.later(), "no se puede aplicar.*mínim.*otra propuesta en IA → Podcast")
        self.w.layers.undo()
        self.assertTrue(self.review.proposal)

    def test_a_draft_that_did_not_note_what_was_said_also_survives_an_own_cut(self):
        draft, _ = self.propose()
        self.earlier(draft)
        self.reopen()
        self.assertNotIn("said", self.review.current)
        self.review.set_keep("w24-26", True)
        for start in (30, 50):
            self.cut_by_hand(self.start(start), self.end(start + 1))
            self.assertEqual((self.review.pending, set(self.saved())), (True, {"w24-26"}))
        self.reopen()
        self.assertTrue(self.review.accept(ask=False))
        self.assertGreater(len(self.w.trims["cuts"]), 2)

    def test_zones_marked_out_of_order_do_not_hide_the_draft_on_reopening(self):
        made, saved = (("m0001", 30.0), ("m0002", 6.0)), (("m0002", 6.0), ("m0001", 30.0))
        self.arrange(*made)
        draft, _ = self.propose()
        codex, timeline = self.w.codex, self.w.layers.all()
        before = podcast.basis(codex.speech, timeline, self.w.trims, {}, zones=timeline[-1]["items"])
        self.assertNotEqual(draft["basis"], before)
        for label, save in (("con lo que se decía", lambda: None), ("sin ello", lambda: self.earlier(draft)),
                            ("de antes de ordenarlas", lambda: self.earlier(draft, basis=before))):
            with self.subTest(label):
                save()
                self.arrange(*saved)
                self.reopen()
                self.assertTrue(self.review.pending)
                self.assertEqual("said" in self.review.current, label == "con lo que se decía")
                self.assertEqual(self.w.codex.basis(), draft["basis"])
                self.arrange(*made)

    def test_an_earlier_draft_stays_when_its_note_cannot_be_saved(self):
        draft, _ = self.propose()
        self.earlier(draft)
        self.reopen()
        missing = FileNotFoundError("No se encuentra la carpeta del proyecto «Episodio».")
        with patch.object(podcast, "carry", side_effect=missing):
            self.protect(self.start(50), self.end(51))
            self.w.layers.undo()
        self.assertTrue(self.review.pending)
        self.assertEqual(self.review._verified(), self.review.current)
        self.assertNotIn("se ha ocultado", self.later() if self.w.f.after.called else "")
        self.assertIn(str(missing), self.w.log[-1])

    def test_a_moved_project_is_not_written_where_it_was(self):
        draft, _ = self.propose()
        doubt = self.w.review_list.items()[0]["id"]
        project = self.root / "master.json"
        watch_project(project)
        self.addCleanup(forget_project, project)
        moved = self.root.with_name(self.root.name + "-movido")
        self.root.rename(moved)
        self.addCleanup(lambda: moved.rename(self.root))
        for write in (lambda: self.w.review_list.mark(doubt), lambda: self.earlier(draft),
                      lambda: marcas._escribir_atomico(self.root / "Secuencia.marcas.json", "{}"),
                      lambda: self.review.accept(ask=False)):
            with self.assertRaisesRegex((OSError, ValueError), "^No se encuentra "):
                write()
        self.assertFalse(self.root.exists())

    def test_the_draft_stays_while_the_folder_of_the_project_is_missing(self):
        self.propose()
        self.w.projects.current = SimpleNamespace(root=self.root, gone=True)
        with patch.object(self.review, "_inspect", side_effect=FileNotFoundError(2, "No such file", "Secuencia.tseq")):
            self.protect(self.start(50), self.end(51))
            self.assertTrue(self.review.pending)
        self.w.f.after.assert_not_called()
        self.w.projects.current = None
        self.w.layers._after_write()  # Ya está: se calcula con la zona nueva.
        self.assertEqual((self.review.pending, self.review._seen), (True, self.review._state(self.review.current)))

    def test_adjustments_belong_to_the_cut_and_not_to_the_version(self):
        first, _ = self.propose()
        self.review.set_keep("w24-26", True)
        second, _ = self.propose({**PROPOSAL, "items": [item(3, 5, "Inicio"), item(24, 26, "Anécdota"), item(50, 52)]}, APPROVED)
        self.assertTrue(self.shown("w24-26")["kept"])
        self.review.set_keep("p40-41", True)
        self.open_version(first)
        self.assertEqual(set(self.review.touched()), {"w24-26", "p40-41"})
        self.review.restore_piece("w24-26")
        self.open_version(second)
        self.assertTrue(self.shown("w24-26")["enabled"])
        self.review.set_keep("w50-52", True)
        self.open_version(first)
        with patch("codex_review_ui.messagebox.askyesno") as question:
            self.review.discard()
            question.assert_not_called()
        self.assertEqual((self.review.current["id"], set(self.saved())), (second["id"], {"p40-41", "w50-52"}))
        # En una pasada de silencios, «w24-26» es el hueco entre esas dos palabras y no lo que dicen.
        gaps, _ = self.propose({"summary": "Un silencio.", "items": [item(10, 11, "Pausa")]}, APPROVED, pauses=False,
                               options={"editorial_pass": "Silencios"})
        self.assertEqual(self.review.touched(), {})
        self.review.set_keep("w10-11", True)
        self.open_version(second)
        self.assertEqual(set(self.review.touched()), {"p40-41", "w50-52"})
        self.assertTrue(self.review.accept(ask=False))
        self.open_version(gaps)
        self.assertEqual(self.review.touched(), {"w10-11": {"keep": True}})

    def renumbered(self, first, by):
        """La misma propuesta y la misma medición cuando las palabras desde `first` tienen otro número."""
        moved = lambda n: n + by if n >= first else n
        self.measured = copy.deepcopy(self.measured)
        for pause in self.measured["pauses"]:
            pause.update(after=moved(pause["after"]), before=moved(pause["before"]))
        items = [item(moved(3), moved(5), "Inicio"), item(moved(24), moved(26), "Anécdota")]
        return self.propose({**PROPOSAL, "items": items}, APPROVED)

    def test_adjustments_follow_their_cut_when_the_words_are_counted_again(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        self.review.set_range("p10-11", 5.9, None)
        self.review.set_keep("w3-5", True)
        old = self.saved()
        self.w.voices.change(["4"], "!false-positive")  # Dentro del primer corte, que deja de ser el mismo.
        self.assertFalse(self.review.pending)
        self.renumbered(5, -1)
        self.assertEqual(self.review.touched(), {"w3-4": {"keep": True}, "w23-25": {"keep": True}, "p9-10": {"t_ini": 5.9}})
        self.assertEqual((self.shown("w23-25")["kept"], self.shown("p9-10")["t_ini"], self.saved()), (True, 5.9, old))
        self.reopen()
        self.assertTrue(self.shown("w23-25")["kept"])
        self.review.restore_piece("w3-4")
        self.assertEqual(set(self.saved()), {"w23-25", "p9-10"})
        self.w.layers.undo()
        self.assertEqual(self.saved(), old)
        self.w.layers.undo(redo=True)
        self.assertTrue(self.review.accept(ask=False))
        self.w.voices.change(["1"], "!false-positive")
        self.renumbered(1, -1)
        self.assertEqual(self.review.touched(), {}, "Ya se aplicaron.")

    def test_giving_a_word_back_keeps_what_was_adjusted_without_it(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        self.review.set_range("p10-11", 5.9, None)
        self.w.voices.change(["1"], "!false-positive")
        self.renumbered(1, -1)
        self.review.set_keep("p39-40", True)
        self.review.set_range("p9-10", 5.8, None)
        self.w.voices.change(["1"], None)
        self.renumbered(1, 1)
        kept = {"w24-26": {"keep": True}, "p40-41": {"keep": True}, "p10-11": {"t_ini": 5.8}}
        self.assertEqual(self.review.touched(), kept)
        self.reopen()
        self.assertEqual((self.review.touched(), self.shown("p40-41")["kept"]), (kept, True))

    def test_adjustments_follow_their_cut_after_transcribing_again(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        self.review.set_keep("p20-21", False)
        master = self.episode()
        rows = master["tracks"]["A"]["words"]
        for word in rows:
            word["word_id"] = f"otra{word['word_id']}"
        rows.insert(0, {**rows[0], "t_fin": 0.1, "word_id": "nueva", "text": "Hola"})
        rows[1]["t_ini"] = 0.15
        master["conversation"]["utterances"][0]["word_ids"] = [w["word_id"] for w in rows]
        self.build(master)
        self.renumbered(1, 1)
        self.assertEqual(self.review.touched(), {"w25-27": {"keep": True}, "p21-22": {"keep": False}})
        with patch("codex_review_ui.messagebox.askyesno", return_value=True) as question:
            self.review.discard()
            self.assertIn("2 ajustes tuyos", question.call_args.args[1])
        self.propose({**PROPOSAL, "items": [item(25, 27)]}, APPROVED)
        self.assertEqual(self.review.touched(), {}, "Se descartaron.")

    def test_a_project_version_from_before_applying_has_its_draft_pending_again(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        paths = [self.w.trims_path, self.root / "views/draft-edits.json"]
        self.cut_by_hand(self.start(50), self.end(51))

        def version():
            return [path.read_text() for path in paths]

        def recover(saved):
            for path, text in zip(paths, saved, strict=True):
                path.write_text(text)
            self.reopen()
            return self.review.pending, self.w.codex.archive().load(draft["id"])["status"]

        before, proposal = version(), podcast.choices(self.review.proposal)
        self.review.accept(ask=False)
        self.w.layers.undo()
        undone = version()
        self.w.layers.undo(redo=True)
        applied = version()
        self.assertEqual(recover(undone), (True, "approved"))
        self.assertEqual(recover(applied), (False, "accepted"))
        self.assertEqual(recover(before), (True, "approved"))
        self.assertEqual(podcast.choices(self.review.proposal), proposal)
        self.assertEqual(recover(applied), (False, "accepted"))
        document = copy.deepcopy(self.w.trims)
        document["cuts"] = [c for c in document["cuts"] if not c.get("codex")]
        self.w.codex._commit_cuts(document, "borrar")
        self.assertEqual(recover(version()), (False, "accepted"), "Los quitó la persona, no una versión anterior.")

    def test_applying_an_older_version_is_not_undone_by_opening_the_project(self):
        first, _ = self.propose()
        second, _ = self.propose()
        original = copy.deepcopy(self.w.trims)
        self.open_version(first)
        self.review.accept(ask=False)
        self.w.layers.undo()
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, first["id"]))
        self.w.layers.undo(redo=True)
        self.assertFalse(self.review.pending)
        applied = copy.deepcopy(self.w.trims)
        for document, pending in ((applied, False), (original, True), (applied, False)):  # Tres versiones del proyecto.
            atomic_write_json(self.w.trims_path, document)
            self.reopen()
            self.assertEqual(self.review.pending, pending)
        self.assertIn("aplicaste otra versión", self.w.editor.said[-1])
        self.cut_by_hand(self.start(50), self.end(51))
        self.assertFalse(self.review.pending)
        self.window(second)
        self.assertFalse(self.review.pending)
        self.open_version(second)
        self.assertTrue(self.review.accept(ask=False))

    def test_going_back_to_before_a_microphone_that_starts_earlier_shows_the_draft_of_those_times(self):
        """El borrador movido con el episodio es el más reciente, pero en la versión de antes no significa nada."""
        first, _ = self.propose()
        proposal, master = podcast.choices(self.review.proposal), self.w.layers.store.master
        moved = first
        for said in ("otra/", "tercera/"):  # Dos micros, cada uno con su sesión.
            moved = self.w.codex.archive().create(sequence_retime.later_draft(moved, 9.0, master, said))
        self.assertFalse(self.w.codex.compatible(moved))
        self.w.editor.said.clear()
        self.reopen()
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, first["id"]))
        self.assertEqual(podcast.choices(self.review.proposal), proposal)
        self.assertTrue(self.review.accept(ask=False))
        self.reopen()
        self.assertEqual((self.review.pending, self.review.current), (False, None))
        self.assertNotIn("no se muestra", "".join(self.w.editor.said))
        atomic_write_json(self.w.trims_path, self.cuts)
        self.reopen()  # Una versión de antes de aplicarlo.
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, first["id"]))
        here = self.w.codex.archive().create(sequence_retime.later_draft(first, 0.0, master, self.w.codex.said))
        self.reopen()
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, here["id"]))
        path, = Path(self.w.codex.archive().directory).glob(first["id"] + "*")
        path.unlink()
        self.w.codex.archive().create(sequence_retime.later_draft(first, 9.0, master, "otra/"))
        self.reopen()
        self.assertFalse(self.review.pending)
        self.assertIn("ha cambiado lo que se dice", self.w.editor.said[-1])

    def test_a_version_undone_is_not_taken_as_applied_because_another_shares_its_cuts(self):
        first, _ = self.propose()
        second, _ = self.propose()
        archive, original = self.w.codex.archive(), copy.deepcopy(self.w.trims)

        def recover():  # Una versión del proyecto de antes de aplicar nada.
            atomic_write_json(self.w.trims_path, original)
            self.reopen()

        for back in (self.w.layers.undo, recover):
            self.open_version(second)
            self.review.accept(ask=False)
            back()
            self.open_version(first)
            self.review.accept(ask=False)
            self.reopen()
            self.assertEqual([archive.load(d["id"])["status"] for d in (first, second)], ["accepted", "approved"])
            recover()

    def test_looking_at_another_version_after_applying_does_not_bring_it_back(self):
        first, _ = self.propose()
        second, _ = self.propose()
        self.window(first)
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, first["id"]), "Sin nada aplicado, se elige.")
        self.open_version(second)
        self.review.accept(ask=False)
        self.window(first)
        self.assertEqual((self.review.pending, self.review.lane.lanes()), (False, []))
        self.window(first, then=lambda: self.review.set_keep("w24-26", True))
        self.assertEqual((self.review.pending, self.review.current["id"]), (True, first["id"]))
        self.w.layers.undo()
        third, _ = self.propose()
        self.review.set_keep("w24-26", True)
        for looked in ((), (first,), (third, second, first)):
            self.window(*looked)
            self.assertEqual((self.review.pending, self.review.current["id"]), (True, third["id"]))

    def test_applying_uses_up_the_adjustments_of_its_kind(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        self.propose({"summary": "Un silencio.", "items": [item(10, 11, "Pausa")]}, APPROVED, pauses=False,
                     options={"editorial_pass": "Silencios"})
        self.review.set_keep("w10-11", True)
        self.review.restore_piece("w10-11")
        self.open_version(draft)
        self.assertEqual(set(self.review.touched()), {"w24-26"})
        self.review.accept(ask=False)
        self.propose()
        self.assertEqual(self.review.touched(), {})

    def test_unreadable_adjustments_are_kept_aside_before_writing(self):
        path = self.root / "views/draft-edits.json"
        self.propose()
        atomic_write_json(path, {"schema": "editorial-draft-edits/2", "speech": "x", "revision": 3, "edits": {}})
        original = path.read_bytes()
        self.reopen()
        self.assertIn("ese archivo se conserva aparte", self.w.editor.said[-1])
        self.assertEqual(path.read_bytes(), original)
        self.review.set_keep("w24-26", True)
        kept, = path.parent.glob("draft-edits-dañado-*.json")
        self.assertEqual((kept.read_bytes(), set(self.saved())), (original, {"w24-26"}))
        self.assertIn(kept.name, self.later())
        self.review.set_keep("w3-5", True)
        self.assertEqual(len(list(path.parent.glob("draft-edits-dañado-*.json"))), 1)

    def test_the_detail_bar_follows_every_decision(self):
        self.propose()
        seen = []
        self.w.layers.sync_detail = lambda *_: seen.append(self.shown("w24-26")["enabled"])
        self.review.set_keep("w24-26", True)
        self.review.restore_piece("w24-26")
        self.assertEqual((seen[0], seen[-1]), (False, True))

    def test_correcting_who_speaks_keeps_the_draft_and_a_false_positive_explains_itself(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        rows, before, material = self.w.review_list, podcast.choices(self.review.proposal), self.review._material[1]
        decisions = [i["id"] for i in rows.items() if i["type"] != "voice"]
        for name in ("B1", "@Carla"):
            self.assertTrue(self.w.voices.change(["b0", "b1", "b2"], name))
            self.assertEqual(podcast.choices(self.review.proposal), before)
            self.assertEqual([i["id"] for i in rows.items() if i["type"] != "voice"], decisions)
        self.assertIsNot(self.review._material[1], material)
        self.assertEqual((set(self.saved()), self.w.f.after.called), ({"w24-26"}, False))
        self.assertEqual(self.review._verified()["id"], draft["id"])

        self.w.voices.change(["b0"], "!false-positive")
        self.assertIsNone(self.review.proposal)
        self.assertIn("Corrección de voz", self.w.editor.said[-1])
        self.assertIn("Deshacer lo recupera", self.later())
        self.w.layers.undo()
        self.assertEqual(podcast.choices(self.review.proposal), before)
        self.assertTrue(self.review.accept(ask=False))

    def test_a_draft_from_before_that_also_noted_the_voices_survives_a_correction(self):
        self.w.voices.change(["b0"], "@Carla")
        with patch.object(Studio, "basis", lambda s: podcast.basis(s.speech, *s._edition())):
            draft, _ = self.propose()
        self.assertNotEqual(draft["basis"], self.w.codex.basis())
        self.w.codex = Studio(self.w)
        self.review = self.w.codex.review
        self.review.restore()
        self.assertTrue(self.review.pending)
        for name in ("@Dani", "A1"):
            self.w.voices.change(["b0"], name)
            self.assertTrue(self.review.pending)
        self.w.codex = Studio(self.w)
        self.w.codex.review.restore()
        self.assertTrue(self.w.codex.review.pending)
        self.assertEqual(self.w.codex.review._verified()["id"], draft["id"])

    def test_discarding_a_version_only_drops_adjustments_nobody_else_uses(self):
        first, _ = self.propose()
        second, _ = self.propose()
        self.review.set_keep("w24-26", True)
        self.ask.side_effect = [{"reply": "Listo.", "changes": [], "read": [],
                                 "pauses": [answer("P004", "keep", "Cierra la idea.")]}, APPROVED]
        done = Mock()
        self.w.codex.revise(second, "Conserva P004", done)
        self.pump()
        third = done.call_args.args[0]
        self.assertEqual(third["parent"], second["id"])
        with patch("codex_review_ui.messagebox.askyesno", return_value=True) as question:
            for other in (first, second):
                self.open_version(other)
                self.assertTrue(self.review.discard())
                self.assertEqual((self.review.current["id"], set(self.saved())), (third["id"], {"w24-26"}))
                self.assertTrue(self.shown("w24-26")["kept"])
            question.assert_not_called()
            self.assertIn("Tus ajustes siguen", self.w.editor.said[-1])
            self.assertTrue(self.review.discard())
            question.assert_called_once()
        self.assertEqual(self.saved(), {})
        self.w.layers.undo()
        self.assertEqual((self.review.current["id"], set(self.saved())), (third["id"], {"w24-26"}))

    def test_a_pause_that_no_longer_fits_is_refused_instead_of_kept(self):
        answers = {"summary": "Solo pausas.", "items": [], "pauses": []}
        self.ask.side_effect, done = [answers], Mock()
        self.w.codex.propose({"target_seconds": self.total - 3}, **CHOICE, pauses=self.measured, on_done=done)
        self.pump()
        piece = next(p for p in self.review.report.pieces if p["enabled"])
        with self.assertRaisesRegex(ValueError, "no se cortaría.*mínimo"):
            self.review.set_range(piece["key"], piece["t_ini"], piece["t_fin"] + 1.5)
        self.assertEqual((self.shown(piece["key"]), self.w.layers.history.peek_undo()), (piece, None))
        self.review.lane.select(piece["key"])
        self.w.editor.t_play = piece["t_fin"] + 1.5
        self.review.lane.action("edit.trim_end")
        self.assertIn("mínimo", self.w.editor.said[-1])
        self.assertTrue(self.review.set_range(piece["key"], piece["t_ini"] + 0.3, piece["t_fin"])["enabled"])

    def test_redoing_an_application_brings_back_the_next_draft(self):
        first, _ = self.propose()
        self.review.accept(ask=False)
        second, _ = self.propose()
        self.w.layers.undo()
        self.assertEqual((self.review.current["id"], self.review.pending), (first["id"], True))
        self.w.layers.undo(redo=True)
        self.assertEqual((self.review.current["id"], self.review.pending), (second["id"], True))
        self.assertTrue(self.review.lane.lanes())
        self.later()
        self.assertIn("Rehecho", self.w.editor.said[-1])

    def test_the_draft_that_undo_brings_back_is_the_one_seen_on_reopening(self):
        first, _ = self.propose()
        self.review.accept(ask=False)
        second, _ = self.propose()
        self.w.layers.undo()
        for _ in range(2):
            self.reopen()
            self.assertEqual((self.review.current["id"], self.review.pending), (first["id"], True))
        self.review.accept(ask=False)
        self.w.layers.undo()
        third, _ = self.propose()
        self.reopen()
        self.assertEqual(self.review.current["id"], third["id"], "Una propuesta posterior manda.")
        self.assertEqual([self.w.codex.archive().load(d["id"])["status"] for d in (first, second)], ["approved"] * 2)

    def test_another_version_chosen_after_undoing_one_is_the_one_seen_on_reopening(self):
        for case in ("elegida", "ajustada", "sin cerrar la ventana", "aplicada", "aplicada y deshecha"):
            with self.subTest(case):
                self.setUp()
                first, second, last = (self.propose()[0]["id"] for _ in range(3))
                seen = lambda: self.reopen() or self.review.pending and self.review.current["id"]
                self.open_version({"id": first})
                self.review.accept(ask=False)
                self.w.layers.undo()
                self.window({"id": second}, {"id": first})
                self.assertEqual(seen(), first, "Mirar otra y volver no cambia nada.")
                if case.startswith("aplicada"):
                    self.open_version({"id": second})
                    self.review.accept(ask=False)
                    if case == "aplicada":
                        self.assertFalse(seen(), "La que se deshizo antes no se ofrece sobre otra ya aplicada.")
                    else:
                        self.w.layers.undo()
                        self.assertEqual(seen(), second)
                    continue

                def then():
                    if case != "elegida":
                        self.review.set_keep("w24-26", True)
                    if case == "sin cerrar la ventana":
                        self.assertEqual(seen(), last)

                self.window({"id": last}, then=then)
                self.assertEqual(seen(), last)

    def test_the_version_chosen_in_the_window_is_the_one_seen_on_reopening(self):
        seen = lambda: self.reopen() or self.review.pending and self.review.current["id"]
        adjust = lambda: self.review.set_keep("w24-26", True)
        for newer in ("abierta", "descartada", "aplicada"):
            with self.subTest(newer):
                self.setUp()
                (first, _), (second, _) = self.propose(), self.propose()
                before = copy.deepcopy(self.w.trims)
                if newer == "descartada":
                    self.review.discard(ask=False)
                    self.assertFalse(seen(), "Al descartar la última no vuelve sola la anterior.")
                elif newer == "aplicada":
                    self.review.accept(ask=False)
                self.window(first, then=adjust if newer == "aplicada" else lambda: None)
                self.assertEqual((self.review.pending, seen(), seen()), (True, first["id"], first["id"]))
                if newer == "aplicada":
                    atomic_write_json(self.w.trims_path, before)
                    self.assertEqual(seen(), second["id"], "Es la que se veía en esa versión del proyecto.")
                    continue
                for close in ("accept", "discard") if newer == "descartada" else ("accept",):
                    self.assertTrue(getattr(self.review, close)(ask=False))
                    self.w.layers.undo()
                    self.assertEqual((self.review.current["id"], self.review.pending), (first["id"], True))
                    self.assertEqual(seen(), first["id"], "⌘Z devuelve la elegida.")
                third, _ = self.propose()
                self.assertEqual(seen(), third["id"], "Una propuesta posterior manda.")
        self.setUp()
        (first, _), (second, _) = self.propose(), self.propose()
        self.open_version(first)
        self.review.accept(ask=False)
        self.window(second)
        self.assertFalse(seen(), "Mirar la que se dejó pasar no la elige.")
        self.window(second, then=adjust)
        self.assertEqual(seen(), second["id"])

    def test_applied_cuts_are_not_reported_as_a_failure_when_the_chat_cannot_be_saved(self):
        self.propose()
        settings(self.w.layers.store).write_text("{roto")
        self.assertTrue(self.review.accept(ask=False))
        self.assertTrue(read_json(self.w.trims_path)["cuts"])
        self.assertIn("No se pudo guardar el historial", self.w.editor.said[-1])


class RequestTests(Workspace):
    def test_a_proposal_travels_with_its_pauses_or_without_them(self):
        pause_analysis.save(self.measured_path, self.measured)
        with patch("pause_analysis.load", return_value={**self.measured, "pace": "calm"}) as load:
            draft, _ = self.propose(pauses=None)
            load.assert_not_called()
            self.assertNotIn("pauses", draft)
            self.ask.side_effect = [copy.deepcopy(PROPOSAL), APPROVED]
            done = Mock()
            self.w.codex.propose({"target_seconds": 5, "pauses": "calm"}, **CHOICE, on_done=done)
            self.pump()
            load.assert_called_once()
        draft, error = done.call_args.args
        self.assertIsNone(error)
        self.assertEqual((draft["pauses"]["pace"], draft["turn"]["options"]["pauses"]), ("calm", "calm"))

    def test_the_ai_continues_a_draft_after_an_own_cut(self):
        draft, _ = self.propose()
        self.cut_by_hand(self.start(50), self.end(51))
        by_hand = self.w.trims["cuts"][0]["cut_id"]
        quiet = {"reply": "Todo bien.", "changes": [], "read": [], "pauses": []}
        change = {**quiet, "pauses": [answer("P004", "keep", "Cierra la idea.")]}
        for start, replies, status in ((lambda done: self.w.codex.revise(draft, "¿Sobra algo?", done), [quiet], "approved"),
                                       (lambda done: self.w.codex.revise(draft, "Conserva P004", done), [change, APPROVED],
                                        "approved"),
                                       (lambda done: self.w.codex.recheck(draft, done), [APPROVED], "approved")):
            self.ask.side_effect, done = replies, Mock()
            start(done)
            self.pump()
            after, error = done.call_args.args
            self.assertEqual((error, after["status"], after["parent"]), (None, status, draft["id"]))
            self.assertIn(by_hand, [c["cut_id"] for c in after["document"]["cuts"]])
            self.assertTrue(self.review.pending)
            self.reopen()
            self.assertEqual((self.review.current["id"], self.review.pending), (after["id"], True))
        self.assertTrue(self.review.accept(ask=False))
        self.assertIn(by_hand, [c["cut_id"] for c in self.w.trims["cuts"]])

    def test_the_second_half_of_a_double_click_does_not_cancel(self):
        codex = self.w.codex
        for name in ("mode", "model", "effort", "memory", "use_guide", "feedback"):
            setattr(codex, name, Mock())
        codex.mode.get.return_value, codex.agent, codex.options = "Podcast", "claude", dict
        codex.feedback.get.return_value = ""
        with patch.object(codex, "_launch", side_effect=lambda *_, **__: setattr(codex, "busy", True)):
            codex.send()
        codex.send()
        self.w.activity.request_cancel.assert_not_called()
        codex.sent -= 1
        codex.send()
        self.w.activity.request_cancel.assert_called_once()

    def test_the_window_starts_with_the_pace_of_the_episode(self):
        codex = self.w.codex
        codex.fields, codex.prefs = Mock(), {"pauses": "calm"}
        for doc, pace, label in (({}, "lively", "lively"), ({}, "none", None), (None, "lively", "calm")):
            self.w.flow = SimpleNamespace(doc=doc if doc is None else {"options": {}}, pace=pace)
            with patch("codex_ui.ctk"):
                codex._pace_menu()
            codex.pace.set.assert_called_once_with(codex_ui.PACES.get(label, codex_ui.UNTOUCHED))

    def test_the_window_brings_the_pauses_back_only_if_the_episode_goes_untouched(self):
        codex = self.w.codex
        for name in ("mode", "pace", "pass_name", "region_only"):
            setattr(codex, name, Mock())
        codex.entries, codex.store = {"target_seconds": Mock()}, self.w.layers.store
        codex.entries["target_seconds"].get.return_value = "0:05"
        codex.mode.get.return_value, codex.region_only.get.return_value = "Podcast", False
        for doc, pace, name, label, sent in (
                ({}, "none", "General", "", "none"), ({}, "none", "General", "Ágil", "lively"),
                ({}, "none", "Muletillas", "", ""), ({}, "balanced", "General", "", ""), (None, "none", "General", "", "")):
            with self.subTest(doc=doc, pace=pace, name=name, label=label):
                self.w.flow = SimpleNamespace(doc=doc if doc is None else {"options": {}}, pace=pace)
                codex.pass_name.get.return_value, codex.pace.get.return_value = name, label or codex_ui.UNTOUCHED
                self.assertEqual(codex.options()["pauses"], sent)
        self.assertEqual(codex._podcast_options({"target_seconds": 5, "pauses": "none"}, None)["pauses"], "none")
        with self.assertRaisesRegex(ValueError, "Ese ritmo no existe"):
            codex._podcast_options({"target_seconds": 5, "pauses": "rápido"}, None)

    def test_exporting_says_which_cuts_premiere_does_not_admit(self):
        codex, target = self.w.codex, Path(self.enterContext(TemporaryDirectory())).resolve() / "episodio.cuts.json"
        codex.win, codex.mode, codex.status, codex.store = Mock(), Mock(), Mock(), self.w.layers.store
        codex.options = lambda: {"target_seconds": 5}
        codex.mode.get.return_value = "Podcast"
        for spans, note in (([(1, 2)], ""), ([(1, 2), (2, 2.06)], ""), ([(1, 2), (1.5, 1.56)], ""),
                            ([(1, 2), (3.01, 3.06)], " sin 1 corte de menos de dos fotogramas, que el panel no admite,"),
                            ([(1, 2), (3.01, 3.06), (4, 4.06)],
                             " sin 2 cortes de menos de dos fotogramas, que el panel no admite,")):
            self.w.trims["cuts"] = []
            for a, b in spans:
                trims.add_cut(self.w.trims, a, b)
            with patch("codex_ui.filedialog.asksaveasfilename", return_value=str(target)), \
                    patch.object(self.w.projects, "exports", lambda _: target.parent, create=True):
                codex.export()
            codex.status.assert_called_with(f"JSON de Podcast guardado{note} en {target}")
            self.assertEqual(len(read_json(target)["cuts"]), 1)

    def test_a_range_seen_with_cuts_is_understood_in_fuente(self):
        self.propose()
        self.assertIsNone(self.w.codex.marked())
        piece, editor = self.shown("w3-5"), self.w.editor
        self.w.program.set(True)
        joint = editor.line_time(piece["t_ini"])
        editor.loop = (joint - 0.5, joint + 0.5)
        a, b = self.w.codex.marked()
        self.assertAlmostEqual(a, piece["t_ini"] - 0.5, places=2)
        self.assertAlmostEqual(b, piece["t_fin"] + 0.5, places=2)
        editor._set_loop, editor._play = Mock(), Mock()
        self.assertFalse(self.w.voices.listen(piece))
        editor._play.assert_not_called()
        self.assertTrue(self.w.voices.listen({"t_ini": piece["t_fin"], "t_fin": piece["t_fin"] + 1}))
        self.assertAlmostEqual(editor._play.call_args.kwargs["desde"], joint, places=3)

    def test_what_is_chosen_in_the_window_counts_without_sending_it(self):
        w, codex, flow = self.w, self.w.codex, object.__new__(episode_flow_ui.Flow)
        flow.w, w.info["path"], root = w, "ensayo.wav", self.root / "proyecto"
        root.mkdir()
        w.projects.current = SimpleNamespace(root=root, gone=False)
        used = lambda: (*(found := flow._chosen())[:3], found[3].get("target_seconds"))
        self.assertIsNone(self.propose(options={"target_seconds": 9})[1])
        codex.catalogs = {"claude": {"opus": ["high"], "haiku": ["medium", "low"]}}

        class Menu(Mock):
            """Un menú o un campo con lo que se ve en él."""

            def set(self, value):
                self.get = lambda: value

        def window(typed):
            codex._attach()
            codex.win, codex.model, codex.effort, codex.draft_key = Mock(), Menu(), Menu(), None
            codex.entries, codex.typed = {"target_seconds": Menu()}, "00:09"
            codex.entries["target_seconds"].set(typed)
            codex.model.set("opus")
            codex.set_model("opus")

        with patch("codex_ui.destroy_view"):
            window("0:07")
            codex.model.set("haiku")
            codex.pick_model("haiku")
            codex.effort.set("low")
            codex.keep_model("low")
            codex.close()
            self.assertEqual((codex.win, used()), (None, ("claude", "haiku", "low", 7)))
            window("0:99")  # No es una duración. Solo mirar no elige nada.
            codex.close()
            self.assertEqual(used(), ("claude", "haiku", "low", 7))
            del codex.catalogs["claude"]["haiku"]  # «Elige otro modelo en IA → Podcast», y ya sale otro elegido.
            window("0:07")
            codex.close()
            self.assertEqual(used(), ("claude", "opus", "high", 7))
        self.assertTrue(self.review.accept(ask=False))
        self.assertEqual(used()[3], 9)

    def test_every_ending_calls_once(self):
        self.assertEqual(self.propose(ValueError("Sin red.")), (None, "Sin red."))
        full = OSError(28, "No space left on device", "/x/chat.json")
        self.assertEqual(self.propose(full), (None, "No queda espacio en el disco."))
        with patch("codex_ui.make_folder", side_effect=full):  # Ni siquiera empieza.
            self.assertEqual(self.propose(), (None, "No queda espacio en el disco."))
        self.assertFalse(self.w.codex.busy or self.w.processing)
        draft, error = self.propose(effort="max")
        self.assertIsNone(draft)
        self.assertIn("no ofrece", error)

        self.w.codex.catalogs = {}
        with patch("ai_agents.TRANSPORTS") as transports:
            transports.__contains__.return_value = True
            transports.__getitem__.return_value.models.side_effect = LoginRequired("Inicia sesión.")
            self.assertEqual(self.propose(), (None, "Inicia sesión."))
        self.assertIn("claude", self.w.codex.signed_out)
        self.w.codex.catalogs = {"claude": {"opus": ["high"]}}

        def cancel():
            self.w.cancel.set()
            raise InterruptedError("Consulta cancelada.")

        self.assertEqual(self.propose(cancel), (None, "Revisión cancelada."))
        draft, error = self.propose(copy.deepcopy(PROPOSAL), cancel)
        self.assertEqual((draft["status"], "cancelada" in error, self.review.pending), ("failed", True, True))

        for chosen in ({}, {"agent": "codex", "model": "gpt", "effort": "low"}):  # Sin elegir otro, el que la hizo.
            done = Mock()
            self.ask.side_effect = [APPROVED]
            self.w.codex.catalogs["codex"] = {"gpt": ["low"]}
            self.w.codex.recheck(draft, done, choice=chosen or None)
            self.pump()
            after = done.call_args.args[0]
            self.assertEqual((after["status"], after["parent"]), ("approved", draft["id"]))
            self.assertEqual({k: after["turn"][k] for k in CHOICE}, chosen or CHOICE)
            self.assertEqual(self.ask.call_args.args[0], after["turn"]["agent"])

    def test_another_transcription_goes_to_the_agent_chosen_in_the_project(self):
        """Al añadir o quitar un micro, volver a lo de fábrica enviaría el texto a otra empresa."""
        w, flow = self.w, object.__new__(episode_flow_ui.Flow)
        flow.w, master, chosen = w, w.layers.store.master, ("claude", "opus", "high", 7)
        flow.picked = None
        used = lambda: (*(found := flow._chosen())[:3], found[3].get("target_seconds"))
        w.projects.current = SimpleNamespace(root=self.root / "proyecto", gone=False)
        self.assertEqual((flow.agent, used()[0]), ("codex", "codex"))
        first = self.root / "proyecto" / "AI" / ("0" * 64 + ".json")
        atomic_write_json(first, {"agent": "codex", "target_seconds": 9})
        os.utime(first, (1, 1))
        self.propose(options={"target_seconds": 7})
        self.assertEqual((flow.agent, used()), ("claude", chosen))
        others = {"con otro micro": {**master, "project": {"name": "Otra"}},
                  "sin transcribir": editorial_layers.media_context(w.info, self.cuts["media"])}
        for name, other in others.items():
            with self.subTest(name):
                w.layers.store = LayerStore(self.root / name, other)
                w.codex._attach()
                self.assertEqual((flow.agent, w.codex.agent, used()), ("claude", "claude", chosen))
        atomic_write_json(w.codex.pref_path, {"agent": "codex"})  # Lo que se elige con esta manda.
        self.assertEqual(flow.agent, "codex")

    def test_another_transcription_goes_on_with_the_same_chat(self):
        w, master = self.w, self.w.layers.store.master
        w.projects.current, w.info["path"] = SimpleNamespace(root=self.root / "proyecto", gone=False), "ensayo.wav"
        for n in range(1, 4):
            self.assertIsNone(self.propose(instruction=f"Encargo {n}")[1])
            self.assertEqual([f"Encargo {i}" in self.ask.call_args_list[0].args[2] for i in range(1, 4)],
                             [i <= n for i in range(1, 4)])
            self.assertTrue(self.review.accept(ask=False))
            self.ask.reset_mock()
            w.layers.store = LayerStore(self.root / f"otra{n}", {**master, "project": {"name": f"Otra {n}"}})
            w.codex._attach()
            path, turns = w.codex._chat("Podcast")[1:3]
            self.assertEqual([turn["feedback"] for turn in turns], [f"Encargo {i}" for i in range(1, n + 1)])
        self.assertEqual([p.name for p in (self.root / "proyecto/AI/chats").rglob("chat-*.json")], [path.name])
        w.projects.current = None  # Sin proyecto, cada medio tiene los suyos.
        w.codex._attach()
        self.assertEqual(w.codex._chat("Podcast")[1:3], (None, []))

    def test_a_request_from_outside_respects_what_is_being_typed(self):
        codex = self.w.codex
        codex._attach()
        codex.win = Mock()
        for name in ("mode", "model", "effort", "memory", "use_guide", "feedback", "agents", "message"):
            setattr(codex, name, Mock())
        codex.mode.get.return_value, codex.feedback.get.return_value = "Podcast", "Mi petición"
        codex.model.get.return_value, codex.effort.get.return_value = "opus", "high"
        codex.memory.get.return_value, codex.agent = "Últimas 4", "claude"
        codex.root, codex.path, codex.turns, codex.chat_stamp = *codex._chats("Podcast")[:1], None, [], None
        codex.draft_key = codex.root, None
        codex.drafts = {codex.draft_key: "Mi petición"}
        codex.options = lambda: {"target_seconds": 5, "editorial_pass": "General"}
        for name in ("controls", "show_activity", "clear_activity"):
            self.enterContext(patch.object(codex, name))
        self.enterContext(patch.object(codex.review, "show"))
        self.enterContext(patch("codex_ui.ActivityFeed"))
        codex.live_button = Mock()
        self.assertIsNone(self.propose()[1])
        codex.feedback.delete.assert_not_called()
        self.assertEqual(codex.drafts, {codex.draft_key: "Mi petición"})
        self.ask.side_effect = [{k: v for k, v in PROPOSAL.items() if k != "pauses"}, APPROVED]
        codex.send()
        self.pump()
        codex.feedback.delete.assert_called_once_with("1.0", "end")
        self.assertEqual(codex.drafts, {})

    def test_a_busy_app_and_another_project_refuse_without_losing_the_call(self):
        gate, other = threading.Event(), Mock()
        done = Mock()
        self.ask.side_effect = lambda *_, **__: gate.wait(5) and copy.deepcopy(PROPOSAL)
        self.w.codex.propose({"target_seconds": 5}, **CHOICE, on_done=done)
        self.w.codex.propose({"target_seconds": 5}, **CHOICE, on_done=other)
        other.assert_not_called()
        self.w.codex.reset()
        self.w.layers.store = LayerStore(self.root, self.w.layers.store.master)
        gate.set()
        self.pump()
        other.assert_called_once_with(None, "Espera a que termine el trabajo en curso.")
        done.assert_called_once()
        self.assertIsNone(done.call_args.args[0])
        self.assertIn("Cambió el proyecto", done.call_args.args[1])
        self.assertIsNone(self.review.current)

    def test_a_revision_shows_which_pauses_change_and_keeps_the_adjustments(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        self.ask.side_effect = [{"reply": "Listo.", "changes": [], "read": [],
                                 "pauses": [answer("P004", "keep", "Cierra la idea.")]}, APPROVED]
        done = Mock()
        self.w.codex.revise(draft, "Conserva P004", done)
        self.pump()
        revised, error = done.call_args.args
        self.assertIsNone(error)
        self.assertEqual([(c["id"], c["previous"], c["action"]) for c in revised["pause_changes"]],
                         [("P004", "remove", "keep")])
        self.assertIn("Cambia 1 pausa.", self.w.editor.said[-1])
        self.assertTrue(self.shown("w24-26")["kept"])
        self.assertEqual(revised["edits"], {"w24-26": {"keep": True}})
        self.review.body, self.review.parent_version = Mock(), "V1"
        self.review._describe_turn(revised)
        text = "".join(call.args[1] for call in self.review.body.insert.call_args_list)
        self.assertIn("Pausas que cambian respecto a V1", text)
        self.assertIn("Se quita  →  se conserva", text)
        done.reset_mock()
        self.w.codex.revise(revised, "  ", done)
        self.pump()
        done.assert_called_once_with(None, "Escribe qué quieres cambiar en la propuesta.")


class LaneTests(Workspace):
    def event(self, t, y=20):
        return SimpleNamespace(x=self.w.editor._t2x(t, G), y=y)

    def test_a_drag_writes_once_and_keys_decide(self):
        self.propose()
        lane, piece = self.review.lane, self.shown("w3-5")
        gesture = lane.lanes()[0]["gesto"]
        with patch.object(self.review, "_inspect", wraps=self.review._inspect) as plan:
            gesture("press", self.event(piece["t_ini"]), G, 10)
            for step in range(1, 30):
                gesture("motion", self.event(piece["t_ini"] - step * 0.2), G, 10)
            plan.assert_not_called()
            gesture("release", self.event(0), G, 10)
            plan.assert_called_once()
        self.assertEqual(self.shown("w3-5")["t_ini"], piece["limits"][0])
        self.assertEqual(lane.selected, "w3-5")
        for action, state in (("edit.toggle", "kept"), ("edit.activate", "cut"), ("edit.delete", "cut")):
            self.assertTrue(self.w.layers.action(action))
            self.assertEqual("cut" if self.shown("w3-5")["enabled"] else "kept", state)
        self.assertEqual(self.shown("w3-5"), piece)
        self.w.layers.action("edit.item_next")
        self.assertEqual(lane.selected, "p10-11")
        gesture("press", self.event(piece["t_ini"]), G, 10)
        gesture("motion", self.event(piece["t_ini"] - 1), G, 10)
        self.w.layers.action("edit.deselect")
        gesture("release", self.event(piece["t_ini"] - 1), G, 10)
        self.assertEqual(self.saved(), {})

    def test_tab_enters_the_draft_with_nothing_chosen(self):
        """Al entrar a revisar y después de Esc no hay nada elegido."""
        self.propose()
        lane, layers, editor = self.review.lane, self.w.layers, self.w.editor
        keys = [row["key"] for row in lane.stops()]
        near = self.shown(keys[2])
        for t, action, expected in ((0, "next", keys[0]), (0, "prev", keys[0]), (near["t_ini"], "next", keys[2]),
                                    (near["t_fin"] + 0.01, "next", keys[3]), (near["t_fin"] + 0.01, "prev", keys[2]),
                                    (self.total, "next", keys[-1]), (self.total, "prev", keys[-1])):
            for lane_clicked in (None, "autor"):  # También después de pulsar un carril vacío.
                with self.subTest(t=t, action=action, lane=lane_clicked):
                    layers.clear_selection(lane_clicked)
                    editor.t_play = t
                    self.assertTrue(layers.action("edit.item_" + action))
                    self.assertEqual((lane.selected, editor.t_play), (expected, self.shown(expected)["t_ini"]))
        layers.action("edit.deselect")
        self.assertIsNone(lane.selected)
        layers.action("edit.item_next")
        self.assertEqual(lane.selected, keys[-1])

    def test_what_is_chosen_in_the_lane_is_chosen_in_the_list(self):
        """Los botones del panel actúan sobre lo que se acaba de pulsar."""
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        rows.go("cut:w3-5")
        lane.select("w24-26")
        self.assertEqual(rows.selected, "cut:w24-26")
        self.w.layers.action("edit.item_next")
        self.assertEqual((lane.selected, rows.selected, rows.previous()["id"]), ("p40-41", "pause:p40-41", "pause:p30-31"))
        lane.select("p10-11")
        self.assertEqual(rows.selected, "pause:p10-11")

    def test_a_voice_or_a_shot_empties_the_detail_of_the_draft(self):
        self.propose()
        lane, layers = self.review.lane, self.w.layers
        layers.detail = Mock()
        for choose in (lambda: self.w.voices.select("A", self.w.voices.review.row_at("A", 1.0)),
                       lambda: self.w.angles.lane.select(1.0)):
            lane.select("p10-11")
            layers.detail.reset_mock()
            choose()
            self.assertIsNone(lane.selected)
            layers.detail.clear.assert_called()

    def test_the_help_about_zones_shows_only_where_they_can_be_drawn(self):
        layers, montage = self.w.layers, self.w.montage
        layers.detail = bar = Mock(ZONES="Arrastra en Zonas IA")
        montage.sync_detail = lambda: bar.clear()
        for program, mode, store, expected in ((None, "source", layers.store, bar.ZONES), (Mock(), "source", layers.store, ""),
                                               (None, "source", None, ""), (None, "montage", layers.store, None)):
            self.w.editor.mapa_tiempo, montage.mode, layers.store = program, mode, store
            bar.clear.reset_mock()
            layers.leave()
            bar.clear.assert_called_once_with(*(() if expected is None else (expected,)))

    def test_a_pause_that_stays_shorter_is_not_said_to_go(self):
        self.propose()
        badge = {key: self.review.lane._described(self.shown(key))[1]["state"] for key in ("w3-5", "p10-11")}
        state = {i["id"]: review_list.STATES[i["state"]] for i in self.w.review_list.items()}
        self.assertEqual((badge, state["cut:w3-5"], state["pause:p10-11"]),
                         ({"w3-5": "SE QUITA", "p10-11": "SE ACORTA"}, "Se quita", "Se acorta"))
        for key, said, why in (("p20-21", "Se quita", "La quitaste tú."), ("p30-31", "Se acorta", "La acortaste tú.")):
            self.review.lane.select(key)
            self.review.lane.remove()
            self.assertEqual(self.w.editor.said[-1], said + " al aplicar · Deshacer lo recupera")
            self.assertEqual(self.review.lane.chosen()["reason"], why)

    def test_a_cut_set_aside_says_what_it_would_take_with_it(self):
        """Quien pulsa «Quitar» en la lista no ha abierto la ventana del borrador."""
        n = [w["text"] for w in cep.words(self.w.layers.store.master)].index("eco1") + 1
        self.propose({"summary": "", "items": [item(n, n, "Eco")], "pauses": []}, APPROVED)
        key, rows, lane = f"w{n}-{n}", self.w.review_list, self.review.lane
        note = self.review.report.problems[0]["note"]
        self.assertIn("que suena a la vez y se queda", note)
        said = lambda: (rows.find("cut:" + key)["detail"], lane._described(self.shown(key))[1]["comment"])
        self.assertEqual((rows.find("cut:" + key)["state"], said()), ("aside", (f"{note} No aporta",) * 2))
        rows.decide("cut:" + key, "remove")  # Ya está decidido: vuelve a leerse por qué se quita.
        self.assertEqual((rows.find("cut:" + key)["state"], said()), ("cut", ("No aporta",) * 2))

    def test_removing_what_a_manual_cut_already_covers_says_so(self):
        """La pieza deja de estar en el carril."""
        self.propose()
        piece, lane = self.shown("w24-26"), self.review.lane
        lane.select("w24-26")
        lane.keep()
        self.w.layers.apply_box("trims:main", piece["t_ini"] - 0.3, piece["t_fin"] + 0.3)
        lane.select("w24-26")
        lane.remove()
        self.assertIsNone(lane.chosen())
        self.assertEqual(self.w.editor.said[-1], "Se quita al aplicar · Deshacer lo recupera")

    def test_a_thousand_pieces_draw_no_more_than_the_pixels(self):
        lane = self.review.lane
        pieces = [{"key": f"p{i}-{i + 1}", "type": "pause" if i % 3 else "content", "t_ini": i * 5.0, "t_fin": i * 5.0 + 2,
                   "enabled": bool(i % 7), "kept": bool(i % 2), "edited": False, "title": "Pausa", "reason": "Motivo"}
                  for i in range(1000)]
        pauses = [{"key": f"p{i}-{i + 1}", "t_ini": i * 5.0 + 3, "t_fin": i * 5.0 + 4, "action": "keep", "covered": False,
                   "reason": "Natural", "seconds": 1.0} for i in range(2000, 2500)]
        lane.set_preview([], [], pieces=pieces, pauses=pauses)
        self.w.info["duracion"] = 5000.0
        for view, most in (([0.0, 5000.0], 2200), ([2000.0, 50.0], 60)):
            self.w.editor.view = view
            canvas = Mock()
            started = time.perf_counter()
            lane.lanes()[0]["dibujar"](canvas, G, 10)
            self.assertLess(time.perf_counter() - started, 0.5)
            self.assertLess(canvas.create_rectangle.call_count, most)
            self.assertGreater(canvas.create_rectangle.call_count, 10)


class OpeningTests(Workspace):
    """Lo que queda en el estado al abrir un proyecto con un borrador guardado."""

    LOST = [{"track": "Micro A", "t": 0.0, "t_fin": 60.0, "voice": "Eva", "text": "hola"}]

    def open(self, apart=False):
        """Lo mismo que hace la app con lo que leyó del disco. Devuelve el último mensaje."""
        w = self.w
        workspace = automatico_ui.AutomaticWorkspace
        vars(w).update(flow=Mock(), shorts=Mock(), mics=Mock(), listeners={}, montage_changed=Mock(), _poll_counter=0,
                       sel_cut=None, _opening=True, result=None, review_dialog=None)
        w.projects.restore = Mock()
        w._on_trims_loaded = lambda event: workspace._on_trims_loaded(w, event)
        w.montage = MontageController(w)
        w.editor.said.clear()
        w.f.after.reset_mock()
        try:
            w.angles.load(self.root, w.info)
        except ValueError:
            pass  # La app lo anota en el registro.
        master = str(w._master_path())
        store = LayerStore(self.root, w.layers.store.master)
        w.events.put({"tipo": "layers_loaded", "master": master, "store": store, "voices": Review(self.root, store.master)})
        if apart:  # Los recortes llegan después, cuando los avisos de las capas ya se han dado.
            workspace._drain(w)
            w.editor.said.append("")
            self.later()
        w.events.put({"tipo": "trims_loaded", "master": master, "path": str(w.trims_path), "quiet": True,
                      "doc": trims.load_document(w.trims_path) or copy.deepcopy(self.cuts)})
        workspace._drain(w)
        self.assertTrue(self.review.pending)
        return self.later()

    def test_what_could_not_be_read_is_not_covered_by_the_saved_draft(self):
        self.propose()
        self.assertEqual(self.open(), "Podcast · Borrador guardado. Ábrelo en IA para revisarlo.")
        for name, said in (("angles.json", "No se pudieron leer las cámaras guardadas"),
                           ("montaje.json", "No se pudo leer el montaje guardado"),
                           ("voice-review.json", "No se pudieron cargar las correcciones de voz. El archivo está dañado.")):
            path = self.root / "views" / name
            path.write_text("{otra versión")
            for apart in (False, True):
                with self.subTest(name, apart=apart):
                    self.assertTrue(self.open(apart).startswith(said), self.w.editor.said)
            path.unlink()

    def test_lost_voice_corrections_are_told_until_they_are_seen(self):
        self.propose()
        review = self.w.voices.review
        review.lost = self.LOST
        review.save({})
        for apart in (False, True):
            self.assertIn("Revísalas: Micro A", self.open(apart))
        found = next(i for i in self.w.review_list.items() if i["state"] == "lost")
        self.w.review_list.mark(found["id"])
        self.assertEqual(self.open(), "Podcast · Borrador guardado. Ábrelo en IA para revisarlo.")
        self.w.trims = None  # Las voces se leen antes que los recortes.
        self.w.editor.said.append("Abriendo…")
        self.w.voices.load(Review(self.root, self.w.layers.store.master))
        self.assertEqual(self.later(), "Abriendo…")


class CameraTests(Workspace):
    def test_shots_follow_the_draft_and_respect_what_was_fixed(self):
        self.cameras()
        self.w.angles.fix([(12.0, 18.0, 1)], "usar V2")
        plain = self.w.angles.track
        self.propose()
        during = self.w.angles.track
        self.assertIsNot(during, plain)
        self.assertEqual(tuple(self.w.angles.cuts), self.w.program.cuts)
        self.assertEqual({during.at(t).camera for t in (12.5, 15, 17.5)}, {1})
        self.review.set_keep("w24-26", True)
        self.assertEqual(self.w.angles.track.at(15).camera, 1)
        self.w.layers.undo()
        self.w.layers.undo()
        self.assertEqual(self.w.angles.doc["fixes"], [])

    def test_many_short_pauses_leave_no_flashes(self):
        """Dos personas que se turnan cada tres segundos, con una pausa quitada en cada turno."""
        length, shortest = 600.0, angle_director.PACES["balanced"].shortest
        turns = [(t, t + 2.4) for t in range(0, 600, 3)]
        activity = {"A1": turns[::2], "B1": turns[1::2]}
        kept = trims.kept_segments([(b, b + 0.5) for _, b in turns], 0.0, length, min_keep=0)
        shots = angle_director.direct(activity, [frozenset({"A1"}), frozenset({"B1"})], kept, length, pace="balanced")
        self.assertGreater(len(shots), 5)
        for shot in shots:
            left = sum(b - a for a, b in ((max(a, shot.t_ini), min(b, shot.t_fin)) for a, b in kept) if b > a)
            self.assertGreaterEqual(left, shortest - 0.1, shot)


class ReviewListTests(Workspace):
    def test_it_gathers_every_type_and_remembers_what_was_seen(self):
        rows = self.w.review_list
        self.assertEqual({i["type"] for i in rows.items()}, {"voice"})
        self.measured["pauses"][2]["why"] = "Pausa breve, natural para el ritmo de alrededor."
        self.propose()
        items = rows.items()
        self.assertEqual([i["id"] for i in items if i["type"] != "voice"],
                         ["cut:w3-5", "cut:w24-26", "pause:p10-11", "pause:p20-21", "pause:p40-41"])
        self.assertEqual({i["state"] for i in items if i["type"] == "voice"}, {"doubt", "overlap"})
        self.assertEqual(set(items[0]), {"id", "type", "t", "end", "title", "detail", "seen", "state"})
        self.assertEqual(rows.count, len(items))

        steps = len(self.w.layers.history)
        self.assertTrue(rows.mark("cut:w3-5")["seen"])
        self.assertEqual((rows.count, len(self.w.layers.history)), (len(items) - 1, steps))
        doubtful = next(i["id"] for i in items if i["state"] == "doubt")
        self.assertEqual(rows.go(doubtful)["id"], doubtful)
        self.assertEqual(self.w.voices.selected_track, "B")
        rows.show("cut")
        self.assertEqual(rows.next()["id"], "cut:w24-26")
        self.assertEqual(self.w.editor.t_play, self.shown("w24-26")["t_ini"])
        self.assertEqual(self.review.lane.selected, "w24-26")
        self.assertEqual(rows.previous()["id"], "cut:w3-5")
        self.assertIsNone(rows.previous())

        self.assertEqual(rows.decide("cut:w24-26", "keep")["state"], "kept")
        self.assertIsNone(rows.next())
        rows.show()
        self.assertEqual(rows.decide("pause:p20-21", "remove")["state"], "cut")
        self.assertEqual(rows.decide("pause:p20-21", "restore")["state"], "kept")
        for identifier, action in ((doubtful, "keep"), ("cut:w24-26", "borrar"), ("cut:w1-2", "keep")):
            with self.assertRaises(ValueError):
                rows.decide(identifier, action)
        again = ReviewList(self.w)
        self.assertEqual([i for i in again.items() if i["seen"]], [i for i in rows.items() if i["seen"]])

        atomic_write_json(self.measured_path, self.measured)
        self.review.accept(ask=False)
        self.assertEqual([i["id"] for i in rows.items() if i["type"] == "pause"], ["pause:p20-21"])
        with self.assertRaisesRegex(ValueError, "ya se aplicó"):
            rows.decide("pause:p20-21", "remove")
        rows.selected, rows.detail = "pause:p20-21", Mock()
        rows.buttons = {name: (Mock(), {"row": row}) for name, row in
                        (("keep", 1), ("remove", 1), ("restore", 1), ("seen", 2))}
        with patch("review_list.grid_when") as grid:
            rows._show_actions()
        self.assertEqual([bool(call.args[1]) for call in grid.call_args_list], [False] * 3)
        pause = self.measured["pauses"][1]
        self.cut_by_hand(pause["t_ini"] + 0.4, pause["t_fin"] - 0.4)
        self.assertEqual([i["id"] for i in rows.items() if i["type"] == "pause"], [])

    def test_another_row_ends_the_loop_of_the_voice_heard_and_not_the_one_of_the_ruler(self):
        self.propose()
        rows, editor = self.w.review_list, self.w.editor
        editor._play, editor._dibujar_timeline = Mock(), Mock()
        editor._set_loop = lambda a, b: setattr(editor, "loop", (a, b))
        voice, other = [i["id"] for i in rows.items() if i["type"] == "voice"][:2]
        rows.go(voice)
        self.assertTrue(self.w.voices.listen({"t_ini": 1.0, "t_fin": 2.0}))
        rows.go(voice)
        self.assertEqual(editor.loop, (1.0, 2.0))
        rows.go(other)
        self.assertIsNone(editor.loop)
        self.w.voices.listen({"t_ini": 1.0, "t_fin": 2.0})
        editor.loop = (5.0, 9.0)  # La fija la persona.
        rows.go(voice)
        self.assertEqual(editor.loop, (5.0, 9.0))

    def test_another_row_ends_that_loop_also_after_changing_the_view(self):
        self.propose()
        rows, editor, program, montage = self.w.review_list, self.w.editor, self.w.program, self.w.montage
        editor._play = Mock()
        voice, other = [i["id"] for i in rows.items() if i["type"] == "voice"][:2]
        end = program.cuts[0][1]

        def back(mode):
            montage.mode, editor.loop = mode, montage.kept  # Fuente recupera el rango que tenía.

        self.w.set_mode.side_effect = back
        for start in (False, True):
            program.set(start)
            rows.go(voice)
            self.assertTrue(self.w.voices.listen({"t_ini": end + 1, "t_fin": end + 2}))
            heard = editor.loop
            program.toggle()
            self.assertNotIn(editor.loop, (None, heard))  # El mismo rango, en el reloj de la otra vista.
            rows.go(other)
            self.assertIsNone(editor.loop)
            program.toggle()
            self.assertIsNone(editor.loop)
        program.set(False)
        for looped, kept in ((None, None), ((5.0, 9.0), (5.0, 9.0))):  # El segundo lo fija la persona.
            rows.go(voice)
            self.w.voices.listen({"t_ini": end + 1, "t_fin": end + 2})
            montage.mode, montage.kept, editor.loop = "montage", looped or editor.loop, None
            rows.go(other)
            self.assertEqual((montage.mode, editor.loop), ("source", kept))

    def test_what_the_person_decides_stays_seen_and_another_proposal_does_not(self):
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        lane.select("w3-5")
        lane.keep()
        self.assertTrue(rows.find("cut:w3-5")["seen"], "Lo decidió la persona.")
        for item in rows.items():
            rows.mark(item["id"])
        for key, decide in (("w24-26", lane.keep), ("p20-21", lane.remove), ("p20-21", lane.restore)):
            lane.select(key)
            decide()
            self.assertEqual(rows.count, 0)
        self.w.layers.undo()
        self.assertEqual(rows.count, 0)
        answers = [*PROPOSAL["pauses"][:3], answer("P004", "keep", "Cierra.")]
        self.propose({**PROPOSAL, "pauses": answers}, APPROVED)
        self.assertEqual([i["id"] for i in rows.items() if not i["seen"]], ["pause:p40-41"], "Se vio cuando se quitaba.")

    def test_undoing_a_decision_brings_back_the_row_as_it_was(self):
        """Con teclas, con los botones o moviendo un borde. Lo que ya se había visto sigue visto."""
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        key, row = "w3-5", lambda: rows.find("cut:w3-5")["seen"]
        piece = self.shown(key)
        middle = (piece["t_ini"] + piece["t_fin"]) / 2
        ways = {"conservar": lane.keep, "el borde": lambda: lane._run(lambda: self.review.set_range(key, middle, None)),
                "el botón": lambda: rows.decide("cut:" + key, "keep")}
        for before in (False, True):
            rows.mark("cut:" + key, before)
            for name, decide in ways.items():
                with self.subTest(name, before=before):
                    steps = len(self.w.layers.history)
                    lane.select(key)
                    decide()
                    lane.restore()  # Dos decisiones seguidas: cada ⌘Z devuelve la suya.
                    self.assertEqual((row(), len(self.w.layers.history)), (True, steps + 2))
                    self.w.layers.undo()
                    self.assertTrue(row())
                    self.w.layers.undo()
                    self.assertEqual((row(), self.saved()), (before, {}))
                    for _ in range(2):
                        self.w.layers.undo(redo=True)
                    self.assertTrue(row())
                    for _ in range(2):
                        self.w.layers.undo()
                    self.assertEqual((row(), "cut:w3-5:cut" in read_json(rows._path)["seen"]), (before, before))

    def test_a_key_that_changes_nothing_also_counts_as_seen(self):
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        self.review.set_keep("w3-5", True)
        steps, edits = len(self.w.layers.history), self.review.edits
        for key, press in (("w3-5", lane.keep), ("w24-26", lane.restore)):
            self.assertFalse(rows.find("cut:" + key)["seen"])
            lane.select(key)
            press()
            self.assertEqual(self.w.editor.said[-1], "Este corte ya estaba así.")
            self.assertTrue(rows.find("cut:" + key)["seen"])
        self.assertEqual((len(self.w.layers.history), self.review.edits), (steps, edits))
        lane.select("p20-21")
        with patch.object(self.review, "set_keep", side_effect=ValueError("Está protegida.")):
            lane.remove()
        self.assertFalse(rows.find("pause:p20-21")["seen"], "No se pudo decidir nada.")

    def test_e_approves_what_is_there_without_changing_it(self):
        self.propose()
        rows, lane, said = self.w.review_list, self.review.lane, self.w.editor.said
        edits, steps = self.review.edits, len(self.w.layers.history)
        for key, text in (("w3-5", "Se quita al aplicar"), ("p10-11", "Se acorta al aplicar"), ("p20-21", "Se queda")):
            lane.select(key)
            self.assertTrue(self.w.layers.action("edit.accept"))
            self.assertEqual((said[-1], lane.selected, rows._of(key)["seen"]), ("Visto · " + text, key, True))
        self.assertEqual((self.review.edits, len(self.w.layers.history)), (edits, steps), "Ver no es decidir.")
        self.assertFalse(lane.action("edit.accept"), "Ya no quita el corte.")

    def test_the_whole_list_is_reviewed_with_shift_e(self):
        """Cortes, pausas, voces, planos y lo que dejó el agente, sin tocar el ratón."""
        self.w.agent = SimpleNamespace(points=lambda: [
            {"ref": "w3-5", "t": 1.0, "end": 2.5, "title": "Reserva del agente", "detail": "No hay otra toma."}])
        self.w.voices.review.lost = [{"track": "Micro C", "t": 3.0, "voice": "Eva", "text": "bien"}]
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        self.cameras()
        shot = self.w.angles.track.shots[0]
        camera = [review_list._item("camera", f"{round(shot.t_ini * 1000)}-{shot.camera}", shot.t_ini, shot.t_fin, "V1",
                                    "Motivo", "doubt")]
        with patch("review_list.camera_items", return_value=camera):
            rows.refresh()
            self.assertEqual({i["type"] for i in rows.items()}, set(review_list.KINDS))
            rows.next()
            for left in range(rows.count, 0, -1):
                self.assertEqual(rows.count, left)
                self.assertTrue(self.w.layers.action("edit.accept_next"), rows.selected)
            self.assertEqual((rows.count, self.w.editor.said[-1]), (0, "No queda nada por revisar."))

    def test_a_row_left_behind_is_not_approved(self):
        self.w.agent = SimpleNamespace(points=lambda: [
            {"ref": "w3-5", "t": 1.0, "end": 2.5, "title": "Reserva del agente", "detail": "No hay otra toma."}])
        self.propose()
        self.cut_by_hand(1.0, 2.0)
        rows, lane, everything = self.w.review_list, self.review.lane, self.w.review_list.count
        cut = self.w.trims["cuts"][0]
        other = ("trims:main", cut["cut_id"], 0)
        for item in {i["type"]: i for i in rows.items()}.values():
            with self.subTest(item["type"]):
                rows.go(item["id"])
                self.w.layers.select([other])
                self.assertTrue(self.w.layers.action("edit.accept"))
                self.assertEqual(rows.count, everything)
                self.w.layers.action("edit.activate")
        self.assertFalse(self.w.trims["cuts"][0].get("accepted"))
        rows.go("cut:w3-5")
        rows.go(next(i["id"] for i in rows.items() if i["type"] == "agent"))
        self.assertIsNone(lane.selected, "Las teclas ya no actúan sobre el corte de antes.")
        rows.go("cut:w3-5")
        lane.select(None)
        self.w.layers.action("edit.accept")
        self.assertEqual(rows.count, everything)

    def test_with_the_cuts_view_the_keys_follow_the_list_too(self):
        """La unión elegida, la barra de detalle y las teclas al volver a Original señalan la misma fila."""
        self.propose()
        rows, lane, program = self.w.review_list, self.review.lane, self.w.program
        rows.go("cut:w3-5")
        program.set(True)
        for identifier, joint in (("cut:w24-26", True), ("pause:p20-21", False)):  # La segunda se queda: no hay unión.
            rows.go(identifier)
            self.assertEqual((lane.selected, program.selected is not None), (identifier.partition(":")[2], joint))
        program.set(False)
        self.assertTrue(self.w.layers.action("edit.accept"))
        self.assertEqual([i["id"] for i in rows.items() if i["seen"]], ["pause:p20-21"])

    def test_nothing_left_in_a_filter_is_not_nothing_left(self):
        self.propose()
        rows, said = self.w.review_list, self.w.editor.said
        rows.show("pause")
        rows.mark_shown()
        self.assertIsNone(rows.next())
        self.assertEqual(said[-1], "En Pausas ya está todo visto. Elige Todo para ver lo demás.")
        rows.show()
        rows.mark_shown()
        rows.show("pause")
        rows.next()
        self.assertEqual((rows.count, said[-1]), (0, "No queda nada por revisar."))

    def test_the_list_says_where_the_cuts_are_applied(self):
        self.propose()
        rows = self.w.review_list
        rows.page = rows.filter = rows.all_seen = Mock()
        rows.canvas, rows.summary, rows._show = Mock(), Mock(), False
        waiting = rows.count
        plain = f"Quedan {waiting} de {waiting}. Pulsa una para ir a ese punto."

        def said(**flow):
            self.w.flow = SimpleNamespace(**{"doc": {"seen": False}, "covered": False, "unapplied": 4, **flow})
            with patch.multiple(rows, _draw=Mock(), _show_actions=Mock()), patch("review_list.grid_when"):
                rows._render()
            return rows.summary.configure.call_args.kwargs["text"]

        self.assertEqual(said(), plain + " Con todo visto, arriba sale Aplicar cortes.")
        for flow in ({"doc": None}, {"doc": {"seen": True}}, {"covered": True}, {"unapplied": 0}):
            with self.subTest(flow):
                self.assertEqual(said(**flow), plain)
        for item in [i for i in rows.items() if not i["seen"]][1:]:
            rows.mark(item["id"])
        self.assertTrue(said(unapplied=0).startswith(f"Queda 1 de {waiting}. "))

    def test_the_buttons_say_the_same_as_the_keys(self):
        self.propose()
        rows, lane = self.w.review_list, self.review.lane
        lane.select("w24-26")
        lane.keep()  # Lo último que dijo el teclado.
        for key, action, key_does in (("pause:p30-31", "remove", lane.remove), ("pause:p30-31", "restore", lane.restore),
                                      ("cut:w3-5", "keep", lane.keep), ("cut:w3-5", "remove", lane.remove)):
            rows.go(key)
            self.w.editor.said.clear()
            rows._decide(action)
            self.w.layers.undo()
            key_does()
            said, undone, same = self.w.editor.said
            self.assertEqual((said, undone[:8]), (same, "Deshecho"))
            self.assertIn("Deshacer lo recupera", said)

    def test_all_the_rows_on_screen_are_seen_at_once_and_undone(self):
        """Con el filtro en Pausas solo se marcan las pausas. Nada se decide y ⌘Z no toca lo que se vio aparte."""
        self.propose()
        rows, history = self.w.review_list, self.w.layers.history
        everything = rows.count
        rows.mark("pause:p10-11")
        edits, steps = self.review.edits, len(history)
        rows.show("pause")
        with patch("review_list.atomic_write_json", side_effect=atomic_write_json) as write:
            self.assertEqual(rows.mark_shown(), 3)
            write.assert_called_once()
        self.assertEqual(self.w.editor.said[-1], "3 cosas vistas · Deshacer lo recupera")
        self.assertEqual((rows.mark_shown(), rows.count, len(history)), (0, everything - 4, steps + 1))
        self.assertIs(self.review.edits, edits)
        self.assertEqual({i["type"] for i in rows.items() if i["seen"]}, {"pause"})

        rows.mark("pause:p20-21", False)  # Fila a fila se sigue pudiendo cambiar, antes y después de deshacer.
        rows.mark("cut:w3-5")
        rows.decide("cut:w24-26", "keep")
        for _ in range(2):
            self.w.layers.undo()
        self.assertEqual(self.w.editor.said[-1], "Deshecho: 3 cosas vistas")
        self.assertEqual([i["id"] for i in rows.items() if i["seen"]], ["cut:w3-5", "pause:p10-11"])
        self.w.layers.undo(redo=True)
        self.assertEqual([i["id"] for i in rows.items() if i["type"] == "pause" and not i["seen"]], [])
        self.assertEqual(ReviewList(self.w).items(), rows.items(), "Al abrir el proyecto otra vez sigue igual.")

    def test_the_button_of_seen_does_not_turn_around_under_the_finger(self):
        """Después de decidir o de ver lo último, otro clic en el mismo sitio no lo desmarca. Al volver a la fila, sí."""
        self.propose()
        rows = self.w.review_list
        rows.detail, seen = Mock(), Mock()
        rows.buttons = {"seen": (seen, {"row": 2})}

        def button():
            rows._show_actions()
            return seen.configure.call_args_list[-1].kwargs.get("text") or seen.configure.call_args_list[-2].kwargs["text"]

        rows.show("cut")
        rows.go("cut:w3-5")
        rows._decide("keep")
        self.assertEqual((rows.find("cut:w3-5")["seen"], button()), (True, "Visto"))
        rows._toggle_seen()
        self.assertEqual((rows.find("cut:w3-5")["seen"], rows.selected), (True, "cut:w24-26"))
        for _ in range(2):
            rows._toggle_seen()
            self.assertEqual((rows.selected, rows.find("cut:w24-26")["seen"], button()), ("cut:w24-26", True, "Visto"))
        rows.go("cut:w24-26")
        self.assertEqual(button(), "Sin ver")
        rows._toggle_seen()
        self.assertEqual((rows.find("cut:w24-26")["seen"], button()), (False, "Visto"))

    def test_voice_corrections_that_were_lost_wait_in_the_list(self):
        rows, voices = self.w.review_list, self.w.voices
        first = voices.review.lanes["A"].rows[0]
        voices.review.lost = [{"track": "Micro A", "t": first["t_ini"], "voice": "Eva", "text": "hola"},
                              {"track": "Micro A", "t": self.total - 0.1, "voice": "Eva", "text": "adiós"},
                              {"track": "Micro C", "t": 3.0, "voice": "Eva", "text": "bien"}]
        voices.load(voices.review)
        self.assertIn("Revísalas: Micro A", self.later())

        def lost():
            return [item for item in rows.items() if item["state"] == "lost"]

        found = lost()
        self.assertEqual([(i["title"], i["detail"]) for i in found], [("Corregir otra vez · Eva", text)
                                                                      for text in ("hola", "bien", "adiós")])
        for item in found:
            rows.go(item["id"])
        with patch.object(voices, "dialog") as dialog, patch.object(rows, "_run", lambda change: change()):
            rows.selected = found[0]["id"]
            rows._correct()
            dialog.assert_called_once_with("A", first)
            rows.selected = found[1]["id"]
            with self.assertRaisesRegex(ValueError, "Márcalo como visto"):
                rows._correct()
        rows.mark(found[1]["id"])
        self.assertTrue(voices.change(first["word_ids"], "@Eva"))
        self.assertEqual([(i["id"], i["seen"]) for i in lost()], [(found[1]["id"], True), (found[2]["id"], False)])
        self.w.layers.undo()
        self.assertEqual([i["id"] for i in lost()], [i["id"] for i in found])

    def test_what_was_seen_with_the_earlier_format_stays_seen(self):
        self.propose()
        rows = self.w.review_list
        atomic_write_json(rows._path, {"schema": review_list.SCHEMA, "seen": ["cut:w3-5", "pause:p20-21"]})
        self.assertEqual([i["id"] for i in rows.items() if i["seen"]], ["cut:w3-5", "pause:p20-21"])
        for seen in (False, True, False):
            self.assertEqual(rows.mark("cut:w3-5", seen)["seen"], seen)
            self.assertEqual(ReviewList(self.w).find("cut:w3-5")["seen"], seen)
        self.assertTrue(rows.find("pause:p20-21")["seen"])

    def test_the_lane_of_the_chosen_row_comes_into_sight(self):
        self.propose()
        ed, rows, view = self.w.editor, self.w.review_list, self.w.editor.timeline_view
        ed.carriles_extra = lambda: [{"nombre": name, "alto": high} for name, high in (
            ("codex:draft", 60), ("voice:A", 30), ("voice:B", 30), ("autor", 34), ("angles", 32), ("camera-0", 46))]
        total, view.winfo_height.return_value = ed._alto_total() + 12, 170

        def moved(kind, top):
            """A dónde baja el timeline, en píxeles, si lo que se ve empieza en `top`."""
            view.canvasy.return_value = top
            view.yview_moveto.reset_mock()
            rows.go(next(item["id"] for item in found if item["type"] == kind))
            return [round(call.args[0] * total) for call in view.yview_moveto.call_args_list]

        found = [*rows.items(), review_list._item("camera", "10000-0", 10, 20, "V1", "Motivo", "doubt")]
        with patch.object(rows, "items", return_value=found):
            self.assertEqual([moved("camera", top) for top in (0, 42, 200)], [[42], [], [42]])
            self.assertEqual([moved("voice", top) for top in (0, 130)], [[], [0]])
            self.assertEqual([moved("cut", top) for top in (0, 42)], [[], [0]])

    def test_doubtful_shots(self):
        shot = editorial_angles.Shot
        lane = SimpleNamespace(heard=lambda s, seen: ["Eva"] * (s.t_ini == 20), why=lambda s: "Motivo", name=lambda c: "C")
        shots = [shot(0, 10, 0, "voice"), shot(10, 20, 1, "quiet"), shot(20, 30, 0, "quiet"), shot(30, 31, 1, "voice"),
                 shot(31, 40, 0, "picture"), shot(40, 41, 1, "manual")]
        found = review_list.camera_items(shots, lane, 2.5, lambda t: t)
        self.assertEqual([(i["id"], i["detail"]) for i in found],
                         [("camera:20000-0", "Motivo"), ("camera:30000-1", "Dura solo 1,0 s"), ("camera:31000-0", "Motivo")])

    def test_hundreds_of_rows_draw_only_what_is_visible(self):
        rows = self.w.review_list
        rows.page, rows.canvas = Mock(), Mock()
        rows.filter, rows.summary, rows.scrollbar, rows.fonts = Mock(), Mock(), Mock(), (Mock(), Mock())
        rows.all_seen = Mock()
        for font in rows.fonts:
            font.measure = lambda text: len(text) * 6
        rows._show_actions, rows._show = Mock(), False
        rows.canvas.canvasy.side_effect = lambda y: 4200 + y
        rows.canvas.winfo_width.return_value, rows.canvas.winfo_height.return_value = 280, 420
        many = [review_list._item("pause", f"p{i}-{i + 1}", i, i + 1, "Pausa", "Motivo", "cut") for i in range(900)]
        with patch.object(rows, "_collect", return_value=many):
            rows._render()
            self.assertEqual(rows.canvas.create_rectangle.call_count, 2 * 11)
            rows.all_seen.configure.assert_called_with(text="Dar 900 por vistas")
            self.assertEqual(rows._at(SimpleNamespace(y=0))["id"], "pause:p99-100")
        rows.canvas.configure.assert_called_with(scrollregion=(0, 0, 1, ANY))


if __name__ == "__main__":
    unittest.main()
