"""Flujo de Podcast sobre borradores temporales y respuestas simuladas, sin medios."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from test_timeline_ai import make_store

import codex_podcast as podcast
import editorial_trims as trims
from codex_drafts import DraftStore
from editorial_io import digest_json


def proposal():
    return {
        "summary": "Propuesta del episodio completo",
        "items": [
            {"first": 35, "last": 38, "title": "Desvío", "reason": "Sin relación"},
            {"first": 145, "last": 149, "title": "Anécdota", "reason": "Repetición"},
        ],
    }


def warnings():
    return {
        "approved": False,
        "note": "Dos transiciones a revisar",
        "issues": [
            {"join": 1, "note": "Falta presentar a la invitada."},
            {"join": 2, "note": "La respuesta perdió su pregunta."},
        ],
    }


def approved():
    return {"approved": True, "note": "Enlace claro.", "issues": []}


def restore(n):
    return {"reply": "Recupero la pregunta.", "read": [],
            "changes": [{"replaces": [n], "cuts": [], "reason": "Conservar la pregunta."}]}


class PodcastTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.archive = DraftStore(self.root / "borradores")
        self.ask = self.enterContext(patch("codex_local.ask"))
        self.cancel = Event()
        self.updates = []
        fingerprint = {"size": 123, "hash_muestreado": "a", "inventario_sha256": "b"}
        words = [
            {
                "t_ini": i - 1,
                "t_fin": i - 0.5,
                "word_id": str(i),
                "track_id": "A",
                "text": f"voz{i:03d}",
            }
            for i in range(1, 221)
        ]
        self.store = make_store(
            {
                "media": {
                    "path": "fuente.wav",
                    "duration": 220,
                    "fingerprint": fingerprint,
                },
                "tracks": {"A": {"words": words}},
                "conversation": {"utterances": []},
            }
        )
        self.cuts = trims.new_document(fingerprint, 220)
        trims.add_cut(self.cuts, 195, 195.5, accepted=True)
        self.original = deepcopy(self.cuts)
        self.metadata = {
            "basis": podcast.basis(self.store.source_digest, [], self.cuts, {}),
            "turn": {
                "options": {"editorial_pass": "General", "target_seconds": 180},
                "feedback": "Primer borrador",
                "model": "simulado",
                "effort": "medium",
            },
        }

    def basis(self, timeline=(), voices=None):
        return podcast.basis(self.store.source_digest, list(timeline), self.cuts, voices or {})

    def request(self, responses, *, parent=None, progress=None, recheck=False):
        self.ask.reset_mock()
        self.ask.side_effect = responses
        request = podcast.Request(
            self.archive,
            self.metadata,
            parent=parent,
            feedback="Recupera la pregunta.",
            recheck=recheck,
        )
        draft = request.run(
            self.store,
            [],
            self.cuts,
            [],
            self.root,
            self.cancel,
            progress or self.updates.append,
        )
        self.assertEqual(self.cuts, self.original)
        self.assertEqual(DraftStore(self.archive.directory).active(), draft)
        return draft

    def test_unwritable_archive_stops_before_spending_a_call(self):
        with (
            patch.object(self.archive, "prepare", side_effect=PermissionError("Sin permiso")),
            self.assertRaisesRegex(ValueError, "guardar el borrador"),
        ):
            self.request([])
        self.ask.assert_not_called()

    def test_checkpoint_is_recoverable_before_review(self):
        def reply(folder, prompt, shape, *args, **kwargs):
            if self.ask.call_count == 1:
                self.assertIn("voz035", prompt)
                return proposal()
            checking = DraftStore(self.archive.directory).active()
            self.assertEqual(checking["status"], "checking")
            self.assertEqual(checking["result"], proposal())
            self.assertTrue(podcast.can_apply(checking))
            self.assertEqual(checking["intervals"], [[33.92, 37.58], [143.92, 148.58]])
            self.assertNotIn("voz035", prompt)
            self.assertNotIn("voz196", prompt)
            self.assertIn("voz039", prompt)
            self.assertIn("issues", shape["required"])
            return approved()

        draft = self.request(reply)
        self.assertEqual(draft["status"], "approved")
        self.assertTrue(podcast.can_apply(draft))
        self.assertAlmostEqual(podcast.duration(draft["document"]), 211.18)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(len(self.archive.list_recent()), 1)

    def test_rejection_keeps_draft_and_anchors_without_regeneration(self):
        draft = self.request([proposal(), warnings()])
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(draft["status"], "warning")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(draft["result"], proposal())
        spans = [[33.92, 37.58], [143.92, 148.58]]
        self.assertEqual([[i["start"], i["end"]] for i in draft["issues"]], spans)
        self.assertEqual(draft["intervals"], spans)
        self.assertTrue(draft["document"]["cuts"][-1]["accepted"])

    def test_review_timeout_or_interruption_keeps_validated_proposal(self):
        for error in (TimeoutError("Sin respuesta"), InterruptedError("Cancelado")):
            with self.subTest(error=error):
                draft = self.request([proposal(), error])
                self.assertEqual(self.ask.call_count, 2)
                self.assertEqual(draft["status"], "failed")
                self.assertIn(str(error), draft["note"])
                self.assertTrue(podcast.can_apply(draft))
                self.assertEqual(draft["result"], proposal())

    def test_cancel_after_save_skips_review(self):
        def cancel_after_draft(update):
            if update.kind == "draft":
                self.cancel.set()

        draft = self.request([proposal()], progress=cancel_after_draft)
        self.assertEqual(draft["status"], "failed")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(self.ask.call_count, 1)

    def test_cancel_at_end_of_review_prevents_false_approval(self):
        def reply(*args, **kwargs):
            if self.ask.call_count == 1:
                return proposal()
            self.cancel.set()
            return approved()

        draft = self.request(reply)
        self.assertEqual(draft["status"], "failed")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(self.ask.call_count, 2)

    def test_repeat_only_interrupted_audit_without_regenerating(self):
        original = self.request([proposal(), TimeoutError("Sin respuesta")])
        checked = self.request([warnings()], parent=original, recheck=True)
        self.ask.assert_called_once()
        self.assertEqual(checked["document"], original["document"])
        self.assertEqual(checked["status"], "warning")
        self.assertEqual(self.archive.load(original["id"]), original)
        self.assertIn("issues", self.ask.call_args.args[2]["required"])

    def test_local_fix_respects_original_source_selection_in_both_calls(self):
        self.metadata["turn"]["options"]["region"] = [140, 152]
        result = proposal()
        result["items"].pop(0)
        audit = warnings()
        audit["issues"].pop()
        parent = self.request([result, audit])
        child = self.request([restore(1), approved()], parent=parent)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(child["status"], "approved")
        for call in self.ask.call_args_list:
            self.assertIn("voz141", call.args[1])
            self.assertNotIn("voz140", call.args[1])
            self.assertNotIn("voz153", call.args[1])

    def test_one_broken_cut_is_set_aside_and_the_rest_is_reviewed(self):
        broken = proposal()
        broken["items"][1]["last"] = 999
        draft = self.request([broken, approved()])
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(draft["result"], broken)
        self.assertEqual(draft["intervals"], [[33.92, 37.58]])
        self.assertTrue(podcast.can_apply(draft))
        report = podcast.inspect_draft(self.store.master, [], self.cuts, draft)
        self.assertEqual([p["numbers"] for p in report.problems], [[2]])

    def test_plan_below_the_minimum_is_saved_without_retry_or_review(self):
        self.metadata["turn"]["options"]["target_seconds"] = 215
        draft = self.request([proposal()])
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(draft["status"], "invalid")
        self.assertEqual(draft["result"], proposal())
        self.assertFalse(podcast.can_apply(draft))

    def test_malformed_review_never_approves_a_draft(self):
        draft = self.request(
            [proposal(), {"approved": "false", "note": "", "issues": []}]
        )
        self.assertEqual(draft["status"], "failed")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(self.ask.call_count, 2)

    def test_saving_or_undoing_the_same_cuts_keeps_the_draft(self):
        draft = self.request([proposal(), approved()])
        path = self.root / "trims.json"
        trims.save_document(path, self.cuts)
        before = deepcopy(self.cuts)
        trims.add_cut(self.cuts, 100, 101)
        trims.save_document(path, self.cuts)
        self.assertNotEqual(self.basis(), draft["basis"])
        trims.save_document(path, before)
        self.cuts = trims.load_document(path)
        self.cuts["lanes"][0].update(name="Otro nombre", color="#123456")
        self.assertNotEqual(self.cuts["revision"], self.original["revision"])
        self.assertEqual(self.basis(), draft["basis"])
        self.assertEqual(podcast.inspect_draft(self.store.master, [], self.cuts, draft).intervals, draft["intervals"])

    def test_only_the_layers_that_decide_the_cuts_change_the_basis(self):
        topics = {"layer_id": "temas", "items": [{"item_id": "t1"}]}
        self.assertEqual(self.basis([topics]), self.basis())
        self.assertEqual(self.basis([{"layer_id": "autor", "items": []}]), self.basis())
        zone = {"item_id": "z1", "ranges": [{"t_ini": 1, "t_fin": 2}]}
        self.assertNotEqual(self.basis([{"layer_id": "autor", "items": [zone]}]), self.basis())
        self.assertNotEqual(self.basis(voices={"1": "!false-positive"}), self.basis())

    def test_old_drafts_open_after_an_undone_edit_but_not_after_a_real_one(self):
        empty = trims.new_document(self.cuts["media"], 220)
        files = ((1, 2), None, (3, 4), None)
        content = {k: v for k, v in empty.items() if k != "updated_at"}
        saved = digest_json([self.store.source_digest, [], content, {}, files])
        path = self.root / "trims.json"
        trims.save_document(path, empty)
        later = ((1, 2), (5, 6), (3, 4), None)
        self.assertIn(saved, podcast.old_bases(self.store.source_digest, [], empty, {}, later))
        self.assertNotIn(saved, podcast.old_bases(self.store.source_digest, [], empty, {}, ((9, 9), *later[1:])))
        trims.add_cut(empty, 100, 101)
        self.assertNotIn(saved, podcast.old_bases(self.store.source_digest, [], empty, {}, later))
