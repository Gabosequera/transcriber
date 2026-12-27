import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from test_timeline_ai import conversation, make_store

import app_paths
import codex_editor as edit
import codex_local
import editorial_trims as trims
from codex_drafts import DraftStore
from codex_podcast import Request


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(conversation())
        self.cuts = trims.new_document(self.store.master["media"]["fingerprint"], 8)
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.archive = DraftStore(self.folder / "podcast")
        self.events = []

    def podcast(self, options, feedback="", guide=None):
        turn = {"options": options, "model": "mock", "effort": "medium", "feedback": feedback}
        return Request(self.archive, {"turn": turn}).run(
            self.store, [], self.cuts, [], self.folder, Event(), self.events.append, guide=guide,
        )

    def test_progress_distinguishes_proposal_validation_and_waits_for_editor(self):
        draft = {
            "summary": "Una repetición",
            "items": [{"title": "Muletilla", "reason": "Ritmo", "first": 3, "last": 3}],
        }
        issue = {"join": 1, "note": "Se pierde la pregunta."}
        replies = iter([draft, {"approved": False, "note": "Revisar", "issues": [issue]}])

        def reply(*_, progress):
            progress(codex_local.Update("started", "Turno iniciado"))
            return next(replies)

        with patch("codex_local.ask", side_effect=reply) as ask:
            saved = self.podcast({"target_seconds": 3})
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(saved["status"], "warning")
        self.assertEqual(saved["issues"], [{"start": 2, "end": 2.48, "note": issue["note"]}])
        self.assertEqual(self.archive.active(), saved)
        self.assertEqual(self.cuts["cuts"], [])
        self.assertEqual(
            [e.kind for e in self.events],
            ["context", "proposal", "started", "validation", "draft", "review", "started", "revision"],
        )
        self.assertIn("Borrador · 1 propuesta", self.events[4].text)
        self.assertIn("Muletilla · Ritmo", self.events[4].text)

    def test_failed_review_connection_does_not_trigger_a_new_proposal(self):
        draft = {
            "summary": "Prueba",
            "items": [{"title": "Muletilla", "reason": "Ritmo", "first": 3, "last": 3}],
        }

        def reply(*_, progress):
            pending = self.archive.active()
            if not pending:
                return draft
            self.assertEqual(pending["status"], "checking")
            self.assertEqual(pending["result"], draft)
            self.assertTrue(pending["document"]["cuts"])
            raise ValueError("Sin conexión")

        with patch("codex_local.ask", side_effect=reply) as ask:
            saved = self.podcast({"target_seconds": 3})
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(saved["status"], "failed")
        self.assertIn("Sin conexión", saved["note"])
        self.assertEqual(saved["result"], draft)
        self.assertTrue(saved["document"]["cuts"])
        self.assertEqual(DraftStore(self.folder / "podcast").active(), saved)
        self.assertEqual(self.cuts["cuts"], [])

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
                review = {"approved": True, "note": ""}
                if mode == "Podcast":
                    review["issues"] = []
                with patch("codex_local.ask", side_effect=[draft, review]) as ask:
                    if mode == "Podcast":
                        saved = self.podcast(options, feedback, guide)
                        self.assertEqual(saved["status"], "approved")
                        self.assertEqual(self.archive.active(), saved)
                        self.assertEqual(self.events[-1].kind, "approved")
                    else:
                        edit.interpret(
                            self.store, [], self.cuts, mode, options, [], feedback,
                            None, None, None, None, lambda _: None, guide=guide,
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

    def test_claude_answers_zones_and_shorts_in_their_own_lanes(self):
        zone = {"item_id": "z1", "state": "proposed", "label": "Zona", "ranges": [{"t_ini": 0, "t_fin": 3}]}
        short = {"title": "Inicio", "reason": "Gancho", "reorder_reason": "",
                 "segments": [{"first": 1, "last": 4, "role": "Gancho"}]}
        answer = {"title": "Respuesta", "reason": "Se entiende", "zone_id": "z1", "first": 1, "last": 2}
        for mode, lane, options, timeline, item in (
            ("Zonas", "Respuestas", {}, [{"layer_id": "autor", "items": [zone]}], answer),
            ("Shorts", "Shorts", {"minimum_clips": 1, "min_clip_seconds": 1, "max_clip_seconds": 7}, [], short),
        ):
            def run(agent, options=options, timeline=timeline, mode=mode, item=item):
                replies = [{"summary": "Listo", "items": [item]}, {"approved": True, "note": ""}]
                with patch(f"{agent}_local.ask", side_effect=replies) as ask:
                    doc, *_ = edit.interpret(self.store, timeline, self.cuts, mode, options, [], "", self.folder,
                                             "modelo", "high", Event(), lambda _: None, agent=agent)
                self.assertEqual(ask.call_args_list[0].args[3:5], ("modelo", "high"))
                self.store.layers[doc["layer_id"]] = doc
                return doc

            with self.subTest(mode=mode):
                self.assertEqual(run("codex")["name"], f"{lane} · Codex")
                doc = run("claude")
                self.assertEqual((doc["name"], len(doc["items"])), (f"{lane} · Claude", 1))
                doc["name"] = "Mis favoritos"
                self.assertEqual(run("codex")["name"], "Mis favoritos")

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
            "codex_local.ask", side_effect=[draft, {"approved": True, "note": "", "issues": []}]
        ) as ask:
            saved = self.podcast({"target_seconds": 3})
        self.assertEqual(saved["status"], "approved")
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
