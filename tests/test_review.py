"""La revisión sin ventana: ajustes del borrador, pedidos, planos y lista por revisar. Todo inventado."""

import copy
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
import codex_podcast as podcast
import editorial_angles
import editorial_trims as trims
import pause_analysis
import review_list
from agent_process import LoginRequired
from angles_control import Angles
from codex_ui import Studio, settings
from editorial_io import atomic_write_json, read_json
from editorial_layers import LayerStore
from editorial_layers_ui import LayersController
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
        editor._redibujar = Mock()
        w = self.w = SimpleNamespace(
            editor=editor, info=info, plan=None, trims=copy.deepcopy(self.cuts), trims_path=self.root / "views/trims.json",
            worker=None, processing=False, cancel=threading.Event(), events=Queue(), transcript=None, inspector=Mock(),
            angles_button=Mock(), pipeline_title=Mock(), f=Mock(), activity=Mock(), log=[], _skip_intervals=[],
            montage=SimpleNamespace(mode="source", doc=None, _after_write=Mock()), set_mode=Mock(),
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
        options = {"target_seconds": 5, **({"pauses": "balanced"} if pauses else {})}
        self.w.codex.propose(options, **{**CHOICE, "pauses": self.measured if pauses else None, "on_done": done, **changes})
        self.pump()
        done.assert_called_once()
        return done.call_args.args

    def cut_by_hand(self, a, b):
        document = copy.deepcopy(self.w.trims)
        trims.add_cut(document, a, b)
        self.w.codex._commit_cuts(document, "corte a mano")
        self.w.layers._after_write()

    def open_version(self, draft):
        """Lo que hace el menú de versiones de la ventana."""
        self.review._preview(self.w.codex.archive().load(draft["id"]), compatible=True)

    def later(self):
        """Los avisos que esperan a que termine la acción. Devuelve el último que se ve."""
        for call in self.w.f.after.call_args_list:
            call.args[1](*call.args[2:])
        self.w.f.after.reset_mock()
        return self.w.editor.said[-1]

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
        self.w.codex = Studio(self.w)
        self.w.codex.review.restore()
        self.assertEqual(self.w.codex.review.proposal, document)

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

    def test_other_cuts_hide_the_draft_and_undo_brings_it_back(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        document = self.review.proposal
        self.cut_by_hand(1.0, 2.0)
        self.assertEqual((self.review.proposal, self.w.program.document), (None, self.w.trims))
        self.assertRegex(self.later(), "se ha ocultado porque han cambiado .* Deshacer lo recupera")
        self.w.layers.undo()
        self.assertEqual(podcast.choices(self.review.proposal), podcast.choices(document))
        said = len(self.w.editor.said)
        self.later()
        self.assertEqual(len(self.w.editor.said), said)

        self.review.accept(ask=False)
        self.later()
        self.assertNotIn("ocultado", self.w.editor.said[-1])
        self.propose()
        self.cut_by_hand(1.0, 2.0)
        self.propose()
        self.w.layers.undo()
        self.assertIn("Rehacer lo recupera", self.later())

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

    def test_every_ending_calls_once(self):
        self.assertEqual(self.propose(ValueError("Sin red.")), (None, "Sin red."))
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

        done = Mock()
        self.ask.side_effect = [APPROVED]
        self.w.codex.recheck(draft, done)
        self.pump()
        self.assertEqual((done.call_args.args[0]["status"], done.call_args.args[0]["parent"]), ("approved", draft["id"]))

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


class CameraTests(Workspace):
    def cameras(self, **fields):
        doc = editorial_angles.new_document(self.cuts["media"], self.total, 2)
        doc.update(cameras=[["A1"], ["B1"]], **fields)
        self.w.angles.save(doc)
        self.w.angles.edited()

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
        for font in rows.fonts:
            font.measure = lambda text: len(text) * 6
        rows._show_actions, rows._show = Mock(), False
        rows.canvas.canvasy.side_effect = lambda y: 4200 + y
        rows.canvas.winfo_width.return_value, rows.canvas.winfo_height.return_value = 280, 420
        many = [review_list._item("pause", f"p{i}-{i + 1}", i, i + 1, "Pausa", "Motivo", "cut") for i in range(900)]
        with patch.object(rows, "_collect", return_value=many):
            rows._render()
            self.assertEqual(rows.canvas.create_rectangle.call_count, 2 * 11)
            self.assertEqual(rows._at(SimpleNamespace(y=0))["id"], "pause:p99-100")
        rows.canvas.configure.assert_called_with(scrollregion=(0, 0, 1, ANY))


if __name__ == "__main__":
    unittest.main()
