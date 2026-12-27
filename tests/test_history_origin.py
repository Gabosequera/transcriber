"""Quién hizo cada cosa: el origen en el historial y en lo que llega después, y lo de la persona intacto."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_review
from test_podcast_pauses import APPROVED, answer, item

import editorial_history as history
import review_list

CHOICE = test_review.CHOICE


class StackTests(unittest.TestCase):
    def setUp(self):
        self.stack, self.heard = history.HistoryStack(), []
        self.stack.listener = lambda act, entry: self.heard.append((act, entry.label, entry.origin))

    def record(self, label, a, b):
        return self.stack.record(label, {"trims": a}, {"trims": b}, {"trims": b})

    def test_the_origin_lasts_as_long_as_the_order(self):
        self.record("a mano", 1, 2)
        with self.stack.by("agente"):
            self.record("suyo", 2, 3)
            with self.stack.by("app"):
                self.record("de la app", 3, 4)
            self.record("otro suyo", 4, 5)
        with self.assertRaises(KeyError), self.stack.by("agente"):
            raise KeyError
        self.record("a mano otra vez", 5, 6)
        self.assertEqual([entry.origin for entry in self.stack._undo], ["persona", "agente", "app", "agente", "persona"])
        self.assertEqual([act for act, *_ in self.heard], ["hecho"] * 5)

    def test_undoing_keeps_who_did_it(self):
        with self.stack.by("agente"):
            self.record("suyo", 1, 2)
        entry = self.stack.undo({"trims": 2})
        self.stack.settle(entry, {"trims": 1})
        entry = self.stack.redo({"trims": 1})
        self.stack.settle(entry, {"trims": 2})
        self.assertEqual(self.heard, [("hecho", "suyo", "agente"), ("deshecho", "suyo", "agente"), ("rehecho", "suyo", "agente")])

    def test_what_changes_nothing_is_not_told(self):
        self.record("nada", 1, 1)
        self.assertEqual(self.heard, [])


class StudioTests(test_review.Workspace):
    """Una propuesta que pide el agente, con el resultado en un evento posterior."""

    def setUp(self):
        super().setUp()
        self.heard = []
        self.w.layers.history.listener = lambda act, entry: self.heard.append((act, entry.origin))

    def test_the_result_carries_the_origin_and_the_person_keeps_hers(self):
        studio = self.w.codex
        studio.agent = "codex"
        seen = []
        with patch.object(studio, "_remember") as remember, \
                patch("codex_podcast.Request", side_effect=lambda *a, **k: seen.append((a, k)) or Mock(run=Mock())):
            studio.propose({"target_seconds": 5}, **CHOICE, findings=[{"type": "tema"}], on_done=Mock(), origin="agente")
        remember.assert_not_called()
        (_, metadata), options = seen[0][0][:2], seen[0][1]
        self.assertEqual((metadata["turn"]["origin"], metadata["turn"]["agent"]), ("agente", "claude"))
        self.assertEqual(options["findings"], [{"type": "tema"}])
        self.assertEqual(studio.agent, "codex")

    def test_applied_by_each_one(self):
        draft, error = self.propose(origin="agente")
        self.assertIsNone(error)
        self.assertEqual(draft["turn"]["origin"], "agente")
        with patch.object(self.w.codex, "record_podcast") as chat, self.w.layers.history.by("agente"):
            self.review.accept(ask=False)
        chat.assert_not_called()
        self.assertEqual(self.heard, [("hecho", "agente")])
        self.w.layers.undo()
        self.assertEqual(self.heard[-1], ("deshecho", "agente"))
        with patch.object(self.w.codex, "record_podcast") as chat:
            self.review.accept(ask=False)
        chat.assert_called_once()
        self.assertEqual(self.heard[-1], ("hecho", "persona"))

    def test_a_proposal_of_the_person_does_not_say_it(self):
        draft, _ = self.propose()
        self.assertNotIn("origin", draft["turn"])

    def test_the_agent_knows_at_once_that_it_cannot_start(self):
        draft, _ = self.propose(origin="agente")
        self.w.processing, done = True, Mock()
        for order in (lambda: self.w.codex.propose({"target_seconds": 5}, **CHOICE, on_done=done, origin="agente"),
                      lambda: self.w.codex.revise(draft, "Más.", done, choice=CHOICE, origin="agente"),
                      lambda: self.w.codex.recheck(draft, done, origin="agente"),
                      lambda: self.w.codex.amend(draft, {"changes": [], "pauses": []}, done)):
            with self.assertRaisesRegex(ValueError, "Espera a que termine"):
                order()
        self.assertTrue(self.w.events.empty())
        done.assert_not_called()
        self.w.codex.recheck(draft, done)  # A la persona se lo dice el mismo aviso de siempre.
        self.assertFalse(self.w.events.empty())

    def test_an_answer_makes_another_version_with_the_chosen_agent(self):
        draft, _ = self.propose({"summary": "x", "items": [item(3, 5), item(24, 26)], "pauses": [answer("P002", "keep")]}, APPROVED,
                                origin="agente")
        self.ask.reset_mock(side_effect=True)
        self.ask.return_value, done = APPROVED, Mock()
        self.w.codex.amend(draft, {"changes": [{"replaces": [2], "cuts": [], "reason": "Hace falta."}], "pauses": []}, done,
                           choice=CHOICE)
        self.pump()
        after, error = done.call_args.args
        self.assertIsNone(error)
        self.assertEqual((after["status"], after["turn"]["origin"]), ("approved", "agente"))
        self.assertEqual([(i["first"], i["last"]) for i in after["result"]["items"] if i.get("first")], [(3, 5)])
        self.assertEqual(self.ask.call_count, 1, "Solo se consulta la continuidad.")
        # Solo pausas: nadie tiene que consultar nada.
        self.w.codex.amend(after, {"changes": [], "pauses": [answer("P002", "tighten", "Se hace larga.")]}, done, choice=CHOICE)
        self.pump()
        self.assertEqual((done.call_args.args[1], self.ask.call_count), (None, 1))

    def test_what_the_agent_left_to_listen_is_in_the_list(self):
        point = {"ref": "w3-5", "t": 1.0, "end": 2.5, "title": "Reserva del agente", "detail": "No hay otra toma."}
        self.w.agent = SimpleNamespace(points=lambda: [point])
        self.w.review_list.refresh()
        row = next(row for row in self.w.review_list.items() if row["type"] == "agent")
        self.assertEqual((row["t"], row["title"], row["state"]), (1.0, "Reserva del agente", "listen"))
        self.assertEqual(review_list.KINDS["agent"], "Agente")


if __name__ == "__main__":
    unittest.main()
