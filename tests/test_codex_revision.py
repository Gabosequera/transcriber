"""Conversación sobre un borrador guardado, con respuestas del modelo buenas, parciales y erróneas."""

import json
import re
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from test_podcast_conflicts import episode, item

import codex_podcast as podcast
import codex_revision as revision
import premiere_json as cep
from codex_drafts import DraftStore


def change(replaces, *cuts, reason="Se recupera la frase."):
    return {"replaces": list(replaces), "reason": reason, "cuts": [
        {"first": a, "last": b, "title": f"Tramo {a}", "reason": "Repetición"} for a, b in cuts]}


def reply(*changes, text="Hecho.", read=()):
    return {"reply": text, "changes": list(changes), "read": [{"first": a, "last": b} for a, b in read]}


APPROVED = {"approved": True, "note": "Se entiende.", "issues": []}


class Conversation(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.source = cep.words(self.store.master)
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.archive = DraftStore(root / "AI/drafts/ensayo/podcast")
        self.ask = self.enterContext(patch("codex_local.ask"))
        self.cancel = Event()
        self.timeline = []
        self.updates = []
        self.options = {"editorial_pass": "General", "target_seconds": 2700}

    @property
    def meta(self):
        return {"basis": podcast.basis(self.store.source_digest, self.timeline, self.cuts, {}),
                "turn": {"model": "simulado", "effort": "medium", "feedback": "Conserva el tono íntimo",
                         "options": self.options}}

    def save(self, status="invalid", **fields):
        return self.archive.create({**self.meta, "status": status, "result": self.result,
                                    "note": "Error antiguo sin identificar", **fields})

    def send(self, parent, *responses, feedback="Arregla lo que está mal", **kwargs):
        """Comprueba en cada envío que la versión de partida y el montaje activo no cambian."""
        self.ask.reset_mock()
        self.ask.side_effect = responses
        self.updates.clear()
        path, cuts = self.archive.directory / (parent["id"] + ".json"), deepcopy(self.cuts)
        data = path.read_bytes()
        try:
            return podcast.Request(self.archive, self.meta, parent=parent, feedback=feedback, **kwargs).run(
                self.store, self.timeline, self.cuts, [], self.archive.directory.parent, self.cancel,
                self.updates.append)
        finally:
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(self.cuts, cuts)

    def inspect(self, draft):
        return podcast.inspect_draft(self.store.master, self.timeline, self.cuts, draft)

    def prompt(self, call=-1):
        return self.ask.call_args_list[call].args[1]

    def context(self, call=-1):
        text = self.prompt(call)
        return json.JSONDecoder().raw_decode(text, text.index('{"peticion"'))[0]

    def protect(self, start, end):
        self.timeline = [{"layer_id": "autor", "items": [
            {"item_id": "m0001", "state": "accepted", "label": "Presentación", "ranges": [{"t_ini": start, "t_fin": end}]}]}]


class RecoveryTests(Conversation):
    def test_v1_with_an_overlap_needs_no_model_and_reaches_premiere(self):
        parent = DraftStore(self.archive.directory).load(self.save()["id"])
        report = self.inspect(parent)
        self.assertEqual(report.problems, [])
        self.assertTrue(podcast.can_apply(parent, report))
        self.ask.assert_not_called()
        checked = self.send(parent, APPROVED, recheck=True)
        self.ask.assert_called_once()
        self.assertEqual((checked["status"], checked["parent"]), ("approved", parent["id"]))
        self.assertEqual(checked["result"], self.result)
        self.assertEqual(len(cep.podcast(self.store.master, checked["document"], 2700)["cuts"]), 62)

    def test_older_drafts_and_their_versions_keep_their_exact_times(self):
        for old in ({}, {"resolver": 1}, {"resolver": 2}):
            with self.subTest(old):
                parent = self.save(**old)
                before = self.inspect(parent)
                self.assertEqual((before.ranges[6], before.ranges[7]), ((503.954, 521.441), (504.134, 522.901)))
                self.assertEqual(before.intervals[5:8], [[503.954, 522.901], [580.0, 580.4], [581.0, 581.4]])
                child = self.send(parent, reply(change([1])), target="all")
                self.assertEqual((child["resolver"], child["intervals"]), (2, before.intervals[1:]))
                self.assertEqual(self.inspect(child).intervals, child["intervals"])
        broken = self.save(status="warning", document={"cuts": [], "duration": 3600}, intervals=[], resolver=2)
        self.assertRaisesRegex(ValueError, "no coincide", self.inspect, broken)
        new = self.inspect(self.save(resolver=3))
        self.assertEqual((new.ranges[6], new.ranges[7]), ((503.874, 504.774), (520.834, 522.981)))

    def test_result_without_summary_or_with_a_broken_cut_is_recovered(self):
        del self.result["summary"]
        self.result["items"][2] = {"first": "x"}
        report = self.inspect(self.save())
        self.assertEqual([p["numbers"] for p in report.problems], [[3]])
        self.assertEqual(len(report.document["cuts"]), 61)

    def test_document_from_older_timing_rules_is_recalculated_not_rejected(self):
        old = {"cuts": [], "duration": 3600}
        self.assertIsNotNone(self.inspect(self.save(status="warning", document=old, intervals=[])).document)
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.inspect(self.save(status="warning", document=old, intervals=[], resolver=podcast.RESOLVER))


class FreedomTests(Conversation):
    """La aplicación acepta cualquier solución editorial razonable, no una lista de operaciones."""

    def setUp(self):
        super().setUp()
        self.result["items"] = [item(100, 104, "Antes"), item(200, 220, "Presentación repetida"), item(400, 404, "Después")]
        self.protect(105, 106)  # Palabras 210 a 212.

    def solve(self, *changes, **kwargs):
        child = self.send(self.save(), reply(*changes), **kwargs)
        self.ask.assert_called_once()
        self.assertEqual((child["status"], child["rejected"]), ("pending", []))
        self.assertEqual(self.inspect(child).problems, [])
        kept = [row for row in child["result"]["items"] if row in self.result["items"]]
        self.assertEqual([row["title"] for row in kept if row["title"] != "Presentación repetida"], ["Antes", "Después"])
        return child

    def test_restore_shorten_move_split_replace_and_add(self):
        for cuts in ([], [(200, 208)], [(214, 220)], [(214, 230)], [(200, 208), (214, 220)], [(190, 195)],
                     [(190, 200), (202, 204), (240, 260)]):
            with self.subTest(cuts=cuts):
                child = self.solve(change([2], *cuts))
                self.assertEqual(len(child["result"]["items"]), 2 + len(cuts))
                self.assertEqual(child["changes"][0]["numbers"], [2])
                self.assertEqual(len(child["changes"][0]["ranges"]), len(cuts))
        added = self.solve(change([2], (200, 208)), change([], (240, 244)))
        self.assertEqual([row["first"] for row in added["result"]["items"]], [100, 200, 240, 400])

    def test_every_safe_limit_inside_the_original_cut_is_accepted(self):
        # Antes solo 1 de los 28 acortamientos del recorte real superaba la validación.
        self.result["items"] = episode()[2]["items"]
        self.protect(506, 507)
        parent = self.save()
        self.assertEqual(self.inspect(parent).affected, {6, 7})
        for first in range(875, 882):
            for last in range(first, 881):
                child = self.send(parent, reply(change([6], (first, last)), change([7])))
                self.assertEqual(self.inspect(child).problems, [], (first, last))

    def test_one_decision_may_replace_several(self):
        self.result["items"].insert(2, item(221, 230, "Segunda toma"))
        self.protect(110.5, 111)
        child = self.send(self.save(), reply(change([2, 3], (200, 219))))
        self.assertEqual([row["first"] for row in child["result"]["items"]], [100, 200, 400])
        self.assertEqual(child["changes"][0]["previous"], [[100.0, 110.25], [110.5, 115.25]])

    def test_untouched_cuts_keep_their_text_and_exact_times(self):
        parent = self.save()
        child = self.solve(change([2], (200, 208)))
        before, after = self.inspect(parent), self.inspect(child)
        self.assertEqual((before.ranges[1], before.ranges[3]), (after.ranges[1], after.ranges[3]))


class ContextTests(Conversation):
    def setUp(self):
        super().setUp()
        self.result["items"] = [item(100, 104, "Antes"), item(200, 220, "Presentación repetida"), item(700, 704, "Lejos")]
        self.protect(105, 106)

    def test_model_gets_purpose_map_surroundings_and_every_reason(self):
        self.send(self.save(), reply(change([2])), feedback="Que se entienda quién habla")
        context = self.context()
        self.assertEqual(context["peticion"], "Que se entienda quién habla")
        self.assertEqual(context["encargo_original"]["instruccion"], "Conserva el tono íntimo")
        self.assertEqual(context["encargo_original"]["resumen"], "Pasada completa")
        self.assertEqual([(row["titulo"], row["editable"]) for row in context["recortes"]],
                         [("Antes", False), ("Presentación repetida", True), ("Lejos", False)])
        self.assertTrue(context["recortes"][1]["apartado"])
        self.assertIn("Presentación", context["problemas"][0]["nota"])
        self.assertEqual(context["protegido"][0]["segundos"], [105, 106])
        text = self.prompt()
        for wanted in ("120:palabra120", "⟦2 200:palabra200", "220:palabra220 2⟧", "330:palabra330"):
            self.assertIn(wanted, text)
        self.assertNotIn("palabra600", text)

    def test_duration_deficit_is_solvable_with_what_the_model_may_change(self):
        # El fallo real. Se pedían 40 s con permiso para tocar solo 19 s.
        self.timeline = []
        self.options["target_seconds"] = 3590
        parent = self.save()
        report = self.inspect(parent)
        self.assertEqual([p["code"] for p in report.problems], ["duration"])
        self.assertFalse(podcast.can_apply(parent, report))
        child = self.send(parent, reply(change([2], (200, 208))))
        context = self.context()
        editable = sum(b - a for row in context["recortes"] if row["editable"] for a, b in [row["segundos"]])
        self.assertGreaterEqual(editable, -context["duracion"]["margen_para_quitar"])
        self.assertIn("700:palabra700", self.prompt())
        self.assertEqual(child["status"], "pending")
        self.assertGreaterEqual(podcast.duration(child["document"]), 3590)

    def test_one_problem_is_not_blamed_for_a_global_deficit_it_cannot_fix(self):
        self.options["target_seconds"] = 3598
        parent = self.save()
        self.assertEqual({p["code"] for p in self.inspect(parent).problems}, {"zone", "duration"})
        self.send(parent, reply(change([2], (200, 208))), target="issue", issue_index=0)
        self.ask.assert_called_once()
        self.assertEqual([p["recortes"] for p in self.context()["problemas"]], [[2]])

    def test_model_can_ask_to_read_before_deciding(self):
        child = self.send(self.save(), reply(text="Necesito ver la respuesta.", read=[(600, 610), (0, 9999)]),
                          reply(change([2], (200, 208)), text="La respuesta posterior lo explica."))
        self.assertEqual(self.ask.call_count, 2)
        self.assertNotIn("605:palabra605", self.prompt(0))
        self.assertIn("605:palabra605", self.prompt(1))
        self.assertEqual(child["reply"], "La respuesta posterior lo explica.")

    def test_a_draft_without_cuts_sends_the_conversation(self):
        self.result = {**self.result, "items": []}
        parent = self.save()
        with patch.multiple(revision, _TEXT_LIMIT=40, _READ_LIMIT=30):
            self.send(parent, reply(read=[(41, 10**6), (0, 9), (10**6, 10**6 + 1)]), reply(text="No hay nada que recuperar."),
                      target="all")
        first, second = (len(re.findall(r"\b\d+:\S", self.prompt(call).split("Transcripción de los pasajes")[1]))
                         for call in (0, 1))
        self.assertEqual((first, second), (40, 70))

    def test_long_cut_shows_both_edges_and_the_middle_on_request(self):
        self.result["items"] = [item(10, 1090, "Bloque"), item(2, 3, "Inicio")]
        parent = self.save()
        with patch.object(revision, "_LONG_CUT", 400):
            self.send(parent, reply(read=[(500, 510)]), reply(change([1], (10, 40), (500, 505))))
        self.assertNotIn("505:palabra505", self.prompt(0))
        self.assertIn("505:palabra505", self.prompt(1))

    def test_source_selection_limits_every_text(self):
        self.options["region"] = [90, 115]
        self.result["items"] = [item(200, 220, "Presentación repetida")]
        self.send(self.save(), reply(read=[(300, 310)]), reply(change([1])))
        for call in (0, 1):
            self.assertIn("181:palabra181", self.prompt(call))
            for word in ("palabra170", "palabra240", "palabra305"):
                self.assertNotIn(word, self.prompt(call))

    def test_unlocated_cut_searches_between_its_neighbours(self):
        self.timeline = []
        self.result["items"][1].update(first=9999, last=9999)
        self.send(self.save(), reply(change([2], (300, 305))))
        self.assertIn("300:palabra300", self.prompt())
        self.ask.assert_called_once()


class ReturnedTests(unittest.TestCase):
    def test_only_what_the_editor_moved_counts_as_given_back(self):
        source = [{"t_ini": i, "t_fin": i + .8} for i in range(12)]
        report = SimpleNamespace(ranges={1: (3, 6.8)}, intervals=[[3, 6.8]])

        def back(ranges=((3, 6.8),), **touch):
            report.intervals = [list(r) for r in ranges]
            return revision.returned(source, [item(2, 9, "a")], report, {"w2-9": touch} if touch else {})
        self.assertEqual(back(), {})
        self.assertEqual(back(keep=False), {})  # Un borde sin mover puede haber cedido ante otra voz.
        self.assertEqual(back(t_ini=3), {2: 1, 3: 1})
        self.assertEqual(back(t_fin=6.8), {8: 1, 9: 1})
        self.assertEqual(back(t_ini=3, t_fin=6.8), {2: 1, 3: 1, 8: 1, 9: 1})
        self.assertEqual(back(ranges=[(1, 6.8)], t_ini=3, t_fin=6.8), {8: 1, 9: 1})  # Lo que otro corte ya se lleva.
        self.assertEqual(back(t_ini=3, keep=True), {})  # Conservado entero: lo protege la app.


class ImperfectAnswerTests(Conversation):
    """El modelo puede equivocarse. Cada rechazo se explica, se reintenta con límite y se conserva."""

    def setUp(self):
        super().setUp()
        self.result["items"] = [item(100, 104, "Antes"), item(200, 220, "Presentación repetida"), item(700, 704, "Lejos")]
        self.protect(105, 106)

    def test_the_reason_for_a_rejection_reaches_the_model_and_it_can_recover(self):
        child = self.send(self.save(), reply(change([2], (200, 215))), reply(change([2], (200, 208))))
        self.assertEqual(self.ask.call_count, 2)
        self.assertNotIn("Ya respondiste", self.prompt(0))
        retry = self.prompt(1)
        self.assertIn("zona protegida «Presentación»", retry.split("Ya respondiste")[1])
        self.assertIn('"last":215', retry)
        self.assertEqual(self.inspect(child).problems, [])
        self.assertIn("zona protegida", next(u.text for u in self.updates if u.kind == "revision"))

    def test_valid_changes_survive_next_to_a_rejected_one(self):
        answer = reply(change([2], (200, 208)), change([3]))
        child = self.send(self.save(), answer, answer, answer)
        self.assertEqual(self.ask.call_count, revision.MAX_CALLS)
        self.assertEqual([row["first"] for row in child["result"]["items"]], [100, 200, 700])
        self.assertEqual(child["rejected"], ["#3 está fuera del alcance elegido y se conserva igual."])
        self.assertEqual(self.inspect(child).problems, [])

    def test_never_removes_words_the_model_has_not_read(self):
        answer = reply(change([2], (200, 208)), change([], (500, 520)))
        child = self.send(self.save(), answer, answer, answer)
        self.assertIn("500–520", child["rejected"][0])
        self.assertEqual(len(child["result"]["items"]), 3)

    def test_nonsense_never_reaches_the_montage(self):
        for bad in (change([99]), change([True]), change([2, 2]), change([2], (0, 5)), change([2], (9, 4)),
                    {"replaces": 2, "cuts": [], "reason": ""}, {"replaces": [2], "cuts": ["x"], "reason": ""}):
            with self.subTest(bad=bad):
                child = self.send(self.save(), *[reply(bad)] * 3)
                self.assertEqual(self.ask.call_count, revision.MAX_CALLS)
                self.assertEqual(child["result"]["items"], self.result["items"])
                self.assertEqual(len(child["rejected"]), 1)

    def test_unreadable_answer_is_not_reported_as_a_refusal(self):
        parent = self.save()
        with self.assertRaisesRegex(ValueError, "formato que Transcriptor no reconoce"):
            self.send(parent, {}, {"reply": "x"}, {"reply": "x", "changes": [], "read": None})
        self.assertEqual(self.ask.call_count, revision.MAX_CALLS)
        self.assertEqual(self.archive.active(), parent)
        self.assertEqual(self.send(parent, {}, reply(change([2])))["status"], "pending")

    def test_partial_fix_is_kept_as_a_step_forward(self):
        self.options["target_seconds"] = 3595
        parent = self.save()
        answer = reply(change([1]))
        child = self.send(parent, answer, answer, answer, target="all")
        self.assertEqual(self.ask.call_count, revision.MAX_CALLS)
        self.assertEqual([p["numbers"] for p in self.inspect(child).problems], [[1]])
        self.assertEqual([row["title"] for row in child["result"]["items"]], ["Presentación repetida", "Lejos"])
        self.assertEqual(len(self.send(child, reply(change([1])))["result"]["items"]), 1)

    def test_a_correction_that_breaks_the_minimum_is_sent_back(self):
        self.options["target_seconds"] = 3590
        child = self.send(self.save(), reply(change([2], (190, 208), (214, 240))), reply(change([2], (200, 208))))
        self.assertEqual(self.ask.call_count, 2)
        self.assertIn("Hay que recuperar", self.prompt(1).split("Ya respondiste")[1])
        self.assertEqual(self.inspect(child).problems, [])

    def test_paid_answer_survives_a_failure_in_the_retry(self):
        answer = reply(change([2], (200, 208)), change([3]))
        for error in (TimeoutError("Lento"), ValueError("Límite de uso de Codex alcanzado.")):
            with self.subTest(error=error):
                child = self.send(self.save(), answer, error)
                self.assertEqual(child["result"]["items"][1]["last"], 208)
                self.assertIn(str(error), child["rejected"][-1])

    def test_failed_first_call_or_cancel_leaves_the_version_active(self):
        parent = self.save()
        with self.assertRaises(TimeoutError):
            self.send(parent, TimeoutError("Lento"))
        self.assertEqual(self.archive.active(), parent)

        def cancelled(*args, **kwargs):
            self.cancel.set()
            return reply(change([2]))

        self.ask.side_effect = cancelled
        with self.assertRaises(InterruptedError):
            podcast.Request(self.archive, self.meta, parent=parent).run(
                self.store, self.timeline, self.cuts, [], self.archive.directory, self.cancel, lambda _: None)
        self.assertEqual(self.archive.active(), parent)

    def test_changed_source_or_archived_version_never_spends_a_call(self):
        parent = self.save()
        self.archive.update(parent, status="dismissed")
        with self.assertRaisesRegex(ValueError, "Reabre"):
            podcast.Request(self.archive, self.meta, parent=parent).run(
                self.store, self.timeline, self.cuts, [], self.archive.directory, self.cancel, lambda _: None)
        fresh = self.save()
        self.timeline = []
        with self.assertRaisesRegex(ValueError, "Reabre"):
            self.send(fresh)
        self.ask.assert_not_called()


class TalkTests(Conversation):
    def setUp(self):
        super().setUp()
        self.result["items"] = [item(100, 104, "Antes"), item(200, 220, "Presentación repetida"), item(700, 704, "Lejos")]

    def warned(self):
        parent = self.save()
        return self.send(parent, {"approved": False, "note": "Revisar", "issues": [
            {"join": 1, "note": "Falta la pregunta."}, {"join": 3, "note": "Falta la invitada."}]}, recheck=True)

    def test_a_question_gets_an_answer_and_changes_nothing(self):
        parent = self.warned()
        child = self.send(parent, reply(text="Repetía la presentación del minuto uno."),
                          feedback="¿Por qué quitaste ese fragmento?")
        self.ask.assert_called_once()
        self.assertEqual(child["reply"], "Repetía la presentación del minuto uno.")
        for key in ("status", "result", "document", "issues", "intervals"):
            self.assertEqual(child[key], parent[key], key)
        self.assertNotIn("changes", child)
        self.assertTrue(podcast.can_apply(child, self.inspect(child)))

    def test_conservative_answer_is_respected_without_more_calls(self):
        self.protect(105, 106)
        child = self.send(self.save(), reply(text="Lo dejaría como está."))
        self.ask.assert_called_once()
        self.assertEqual(child["status"], "pending")
        self.assertEqual([p["numbers"] for p in self.inspect(child).problems], [[2]])

    def test_later_turns_remember_the_conversation_and_the_original_brief(self):
        first = self.send(self.save(), reply(text="Porque se repite."), feedback="¿Por qué quitas la presentación?", target="all")
        second = self.send(first, reply(change([2], (210, 220)), text="Recupero el comienzo."),
                           feedback="Conserva el comienzo", target="all")
        self.send(second, reply(text="Nada más."), feedback="¿Algo más?", target="all")
        context = self.context()
        self.assertEqual(context["conversacion"], [
            {"editor": "¿Por qué quitas la presentación?", "agente": "Codex", "respuesta": "Porque se repite."},
            {"editor": "Conserva el comienzo", "agente": "Codex", "respuesta": "Recupero el comienzo."}])
        self.assertEqual(context["encargo_original"]["resumen"], "Pasada completa")

    def test_claude_continues_a_draft_that_codex_started_and_back(self):
        first = self.send(self.save(), reply(text="Porque se repite."), feedback="¿Por qué quitas la presentación?", target="all")
        old, claude = self.meta, patch("claude_local.ask", side_effect=[reply(change([2], (210, 220)))])
        turn = {**old["turn"], "agent": "claude", "model": "claude-opus-5-6", "effort": "high"}
        with patch.object(type(self), "meta", {**old, "turn": turn}), claude as ask:
            second = self.send(first, feedback="Conserva el comienzo", target="all")
        self.ask.assert_not_called()
        self.assertEqual(ask.call_args.args[3:5], ("claude-opus-5-6", "high"))
        self.assertIn("Claude estudia", " ".join(u.text for u in self.updates))
        self.assertEqual(second["turn"]["agent"], "claude")
        self.assertEqual(second["result"]["items"][1]["first"], 210)
        third = self.send(second, reply(text="Nada más."), feedback="¿Algo más?", target="all")
        self.assertEqual([t["agente"] for t in self.context()["conversacion"]], ["Codex", "Claude"])
        self.assertEqual(self.context()["encargo_original"]["agente"], "Codex")
        self.assertEqual(third["result"], second["result"])

    def test_editor_prefers_a_longer_episode(self):
        child = self.send(self.warned(), reply(change([2])), APPROVED, target="all",
                          feedback="Prefiero conservar esa conversación aunque dure más")
        self.assertEqual([row["title"] for row in child["result"]["items"]], ["Antes", "Lejos"])
        # Los avisos señalados se vuelven a comprobar junto al cambio, no se dan por resueltos.
        self.assertEqual(child["regions"], [[20.0, 140.25], [320.0, 382.25]])
        self.assertIn("Falta la invitada.", self.prompt())
        self.assertEqual((child["status"], child["issues"]), ("approved", []))

    def test_continuity_is_reviewed_again_only_where_it_changed(self):
        parent = self.warned()
        child = self.send(parent, reply(change([1], (102, 104))), APPROVED, target="issue", issue_index=0)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(child["issues"], [parent["issues"][1]])
        self.assertEqual(child["regions"], [[20.0, 82.25]])
        audit = self.prompt()
        self.assertIn("palabra101", audit)
        self.assertIn("Falta la pregunta.", audit)
        self.assertNotIn("palabra600", audit)

    def test_failed_review_after_a_change_keeps_it_with_all_the_warnings(self):
        parent = self.warned()
        child = self.send(parent, reply(change([1])), TimeoutError("Lento"), target="issue", issue_index=0)
        self.assertEqual((child["status"], child["issues"]), ("failed", parent["issues"]))
        self.assertEqual(len(child["result"]["items"]), 2)
        done = self.send(child, APPROVED, recheck=True)
        self.assertEqual((done["status"], done["issues"]), ("warning", [parent["issues"][1]]))
        self.assertNotIn("palabra600", self.prompt())

    def test_source_range_and_unlocated_warnings(self):
        parent = self.warned()
        child = self.send(parent, reply(change([1]), change([2])), APPROVED, target="range", area=(40, 115))
        self.assertEqual([row["title"] for row in child["result"]["items"]], ["Lejos"])
        vague = self.archive.create({**{k: v for k, v in parent.items() if k[0] != "_" and k not in ("id", "created")},
                                     "issues": [{"start": None, "end": None, "note": "Se pierde el hilo."}]})
        child = self.send(vague, reply(change([3])), APPROVED)
        self.assertEqual((child["status"], child["issues"]), ("approved", []))
        for kwargs in ({"target": "range"}, {"target": "issue", "issue_index": 7}, {"target": "otro"}):
            with self.assertRaises(ValueError):
                self.send(parent, **kwargs)
            self.ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
