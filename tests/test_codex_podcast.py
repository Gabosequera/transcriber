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


def restore():
    return {
        "action": "restore",
        "first": 145,
        "last": 149,
        "reason": "Conservar la pregunta.",
    }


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
            "basis": podcast.basis(self.store.source_digest, [], self.cuts, {}, {}),
            "turn": {
                "options": {"editorial_pass": "General", "target_seconds": 180},
                "feedback": "Primer borrador",
                "model": "simulado",
                "effort": "medium",
            },
        }

    def request(self, responses, *, parent=None, index=0, focus=None, progress=None, recheck=False):
        self.ask.reset_mock()
        self.ask.side_effect = responses
        request = podcast.Request(
            self.archive,
            self.metadata,
            parent=parent,
            issue_index=index,
            focus=focus,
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
            self.assertEqual(checking["intervals"], [[34, 37.5], [144, 148.5]])
            self.assertNotIn("voz035", prompt)
            self.assertNotIn("voz196", prompt)
            self.assertIn("voz039", prompt)
            self.assertIn("issues", shape["required"])
            return approved()

        draft = self.request(reply)
        self.assertEqual(draft["status"], "approved")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(podcast.duration(draft["document"]), 211.5)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(len(self.archive.list_recent()), 1)

    def test_rejection_keeps_draft_and_anchors_without_regeneration(self):
        draft = self.request([proposal(), warnings()])
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(draft["status"], "warning")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(draft["result"], proposal())
        spans = [[34, 37.5], [144, 148.5]]
        self.assertEqual([[i["start"], i["end"]] for i in draft["issues"]], spans)
        self.assertEqual(draft["intervals"], spans)
        self.assertTrue(draft["document"]["cuts"][-1]["accepted"])

    def test_repair_only_selected_warning_and_local_review(self):
        parent = self.request([proposal(), warnings()])
        repair = {**restore(), "action": "shorten", "first": 147}
        child = self.request([repair, approved()], parent=parent, index=1)
        self.assertEqual(self.ask.call_count, 2)
        change, review = self.ask.call_args_list
        self.assertIn("action", change.args[2]["required"])
        self.assertIn("issues", review.args[2]["required"])
        for prompt in (change.args[1], review.args[1]):
            self.assertIn("voz145", prompt)
            self.assertNotIn("voz030", prompt)
            self.assertNotIn("voz219", prompt)
            self.assertNotIn(parent["issues"][0]["note"], prompt)
            self.assertNotIn(parent["result"]["summary"], prompt)
        self.assertEqual(child["parent"], parent["id"])
        self.assertEqual(self.archive.load(parent["id"]), parent)
        self.assertEqual(child["status"], "warning")
        self.assertEqual(child["issues"], [parent["issues"][0]])
        self.assertEqual(child["intervals"], [[34, 37.5], [146, 148.5]])
        self.assertEqual(child["result"]["items"][0], parent["result"]["items"][0])

    def test_untimed_warning_can_be_corrected_with_source_loop(self):
        note = "Se pierde el hilo de una respuesta."
        parent = self.request([proposal(), {"approved": False, "note": note}])
        self.assertEqual(parent["issues"], [{"start": None, "end": None, "note": note}])
        with self.assertRaises(ValueError):
            self.request([], parent=parent)
        self.ask.assert_not_called()
        focus = {**parent["issues"][0], "start": 140, "end": 150}
        child = self.request([restore(), approved()], parent=parent, focus=focus)
        self.assertEqual(child["status"], "approved")
        self.assertEqual(child["issues"], [])
        self.assertEqual(child["intervals"], [[34, 37.5]])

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

    def test_failed_local_review_retains_all_prior_warnings(self):
        parent = self.request([proposal(), warnings()])
        child = self.request(
            [restore(), TimeoutError("Sin respuesta")], parent=parent, index=1
        )
        self.assertEqual(child["status"], "failed")
        self.assertEqual(child["issues"], parent["issues"])
        self.assertEqual(child["intervals"], [[34, 37.5]])
        self.assertEqual(self.archive.load(parent["id"]), parent)
        self.assertEqual(self.ask.call_count, 2)
        checked = self.request([approved()], parent=child, recheck=True)
        self.ask.assert_called_once()
        self.assertNotIn("voz030", self.ask.call_args.args[1])
        self.assertEqual(checked["document"], child["document"])
        self.assertEqual(checked["issues"], [parent["issues"][0]])

    def test_repeat_only_interrupted_audit_without_regenerating(self):
        original = self.request([proposal(), TimeoutError("Sin respuesta")])
        checked = self.request([warnings()], parent=original, recheck=True)
        self.ask.assert_called_once()
        self.assertEqual(checked["document"], original["document"])
        self.assertEqual(checked["status"], "warning")
        self.assertEqual(self.archive.load(original["id"]), original)
        self.assertIn("issues", self.ask.call_args.args[2]["required"])

    def test_manual_loop_cannot_redirect_a_located_warning(self):
        parent = self.request([proposal(), warnings()])
        with self.assertRaisesRegex(ValueError, "fuera de este aviso"):
            self.request([], parent=parent, index=0, focus=parent["issues"][1])
        self.ask.assert_not_called()

    def test_local_fix_respects_original_source_selection_in_both_calls(self):
        self.metadata["turn"]["options"]["region"] = [140, 152]
        result = proposal()
        result["items"].pop(0)
        audit = warnings()
        audit["issues"].pop()
        parent = self.request([result, audit])
        child = self.request([restore(), approved()], parent=parent)
        self.assertEqual(child["status"], "approved")
        for call in self.ask.call_args_list:
            self.assertIn("voz141", call.args[1])
            self.assertNotIn("voz140", call.args[1])
            self.assertNotIn("voz153", call.args[1])

    def test_invalid_plan_is_saved_without_retry_or_review(self):
        invalid = proposal()
        invalid["items"][1]["last"] = 999
        draft = self.request([invalid])
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(draft["status"], "invalid")
        self.assertEqual(draft["result"], invalid)
        self.assertFalse(podcast.can_apply(draft))

    def test_malformed_review_never_approves_a_draft(self):
        draft = self.request(
            [proposal(), {"approved": "false", "note": "", "issues": []}]
        )
        self.assertEqual(draft["status"], "failed")
        self.assertTrue(podcast.can_apply(draft))
        self.assertEqual(self.ask.call_count, 2)

    def test_invalid_repair_cannot_change_other_cuts(self):
        parent = self.request([proposal(), warnings()])
        invalid = {**restore(), "first": 35, "last": 38}
        child = self.request([invalid], parent=parent, index=1)
        self.assertEqual(child["status"], "invalid")
        self.assertFalse(podcast.can_apply(child))
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(self.archive.load(parent["id"]), parent)

    def test_dismissed_version_cannot_trigger_another_model_call(self):
        parent = self.request([proposal(), warnings()])
        self.archive.update(parent, status="dismissed")
        with self.assertRaises(ValueError):
            self.request([], parent=parent, index=1)
        self.ask.assert_not_called()
        self.assertIsNone(self.archive.active())

    def test_invalid_selection_or_different_source_stops_before_repair(self):
        parent = self.request([proposal(), warnings()])
        with self.assertRaises(ValueError):
            self.request([], parent=parent, index=-1)
        self.ask.assert_not_called()
        self.metadata["basis"] = "otra-fuente"
        with self.assertRaises(ValueError):
            self.request([], parent=parent, index=0)
        self.ask.assert_not_called()
        self.assertEqual(self.archive.active(), parent)
