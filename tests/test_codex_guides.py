import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_timeline_ai import conversation, make_store

import app_paths
import codex_editor as edit
import editorial_trims as trims


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(conversation())
        self.cuts = trims.new_document(self.store.master["media"]["fingerprint"], 8)

    def test_guide_and_personal_request_reach_proposal_only_audit_gets_review(self):
        for mode, options, item, omitted in (
            ("Podcast", {"target_seconds": 3}, {"first": 3, "last": 3}, "Pues…"),
            (
                "Shorts",
                {"minimum_clips": 1, "min_clip_seconds": 1, "max_clip_seconds": 7},
                {
                    "reorder_reason": "",
                    "segments": [{"first": 1, "last": 4, "role": "Gancho"}],
                },
                "publiqué.",
            ),
        ):
            with self.subTest(mode=mode):
                guide = edit.load_guide(mode)
                feedback = "Mantén intacta la primera pregunta."
                draft = {
                    "summary": "Prueba",
                    "items": [dict(item, title="Inicio", reason="Ritmo")],
                }
                with patch(
                    "codex_local.ask",
                    side_effect=[draft, {"approved": True, "note": ""}],
                ) as ask:
                    edit.interpret(
                        self.store,
                        [],
                        self.cuts,
                        mode,
                        options,
                        [],
                        feedback,
                        None,
                        None,
                        None,
                        None,
                        lambda _: None,
                        guide=guide,
                    )
                proposal, audit = [call.args[1] for call in ask.call_args_list]
                self.assertEqual(proposal.count(guide.text), 1)
                self.assertEqual(proposal.count(feedback), 1)
                self.assertIn("¿Cómo", proposal)
                self.assertIn(guide.review, audit)
                self.assertNotIn(guide.text, audit)
                self.assertNotIn(feedback, audit)
                self.assertNotIn(omitted, audit)
                self.assertIn("¿Cómo", audit)

    def test_off_excludes_previous_guide_and_preserves_chat_and_prompt(self):
        for mode in ("Podcast", "Shorts"):
            with self.subTest(mode=mode):
                guide = edit.load_guide(mode)
                history = [
                    {"summary": "Anterior"},
                    {"guide": guide.name, "feedback": "Conservar"},
                ]
                prompt, *_ = edit.prepare(
                    self.store, [], self.cuts, mode, {}, history, "Mi instrucción"
                )
                self.assertNotIn(guide.name, prompt)
                self.assertNotIn(guide.review, prompt)
                self.assertIn("Anterior", prompt)
                self.assertIn("Conservar", prompt)
                self.assertIn("Mi instrucción", prompt)
                self.assertEqual(history[-1]["guide"], guide.name)

    def test_off_skips_guide_in_both_calls(self):
        draft = {
            "summary": "Listo",
            "items": [{"title": "Muletilla", "reason": "Ritmo", "first": 3, "last": 3}],
        }
        with patch(
            "codex_local.ask", side_effect=[draft, {"approved": True, "note": ""}]
        ) as ask:
            edit.interpret(
                self.store,
                [],
                self.cuts,
                "Podcast",
                {"target_seconds": 3},
                [],
                "",
                None,
                None,
                None,
                None,
                lambda _: None,
            )
        self.assertEqual(ask.call_count, 2)
        guide = edit.load_guide("Podcast")
        for call in ask.call_args_list:
            self.assertNotIn(guide.name, call.args[1])
            self.assertNotIn(guide.review, call.args[1])

    def test_guides_cannot_be_swapped(self):
        with self.assertRaisesRegex(ValueError, "no corresponde"):
            edit.prepare(
                self.store,
                [],
                self.cuts,
                "Shorts",
                {},
                [],
                "",
                guide=edit.load_guide("Podcast"),
            )

    def test_missing_wrong_or_incomplete_guide_never_silently_substituted(self):
        with (
            TemporaryDirectory() as root,
            patch.object(app_paths, "SOURCE_DIR", Path(root)),
        ):
            path = Path(root) / "skills" / "recortes-podcast" / "SKILL.md"
            with self.assertRaisesRegex(ValueError, "No se pudo leer"):
                edit.load_guide("Podcast")
            path.parent.mkdir(parents=True)
            for content in (
                "---\nname: recortes-podcast\n---\nSin revisión",
                "---\nname: recortes-shorts\n---\nHola\n## Revisión del montaje\nRevisar",
            ):
                path.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "incompleta"):
                    edit.load_guide("Podcast")
            prompt, *_ = edit.prepare(
                self.store, [], self.cuts, "Podcast", {}, [], "Mi instrucción"
            )
            self.assertIn("Mi instrucción", prompt)
