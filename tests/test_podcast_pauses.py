"""Pausas y ajustes del usuario sobre una propuesta de Podcast. Mediciones inventadas y respuestas simuladas."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from test_timeline_ai import make_store

import codex_editor as edit
import codex_podcast as podcast
import codex_revision as revision
import draft_edits
import editorial_trims as trims
import pause_analysis
import premiere_json as cep
import sequence_retime
from codex_drafts import DraftStore

APPROVED = {"approved": True, "note": "Se entiende.", "issues": []}


def item(first, last, title="Desvío"):
    return {"first": first, "last": last, "title": title, "reason": "No aporta"}


def answer(name, action, reason="Da peso a la respuesta."):
    return {"id": name, "action": action, "reason": reason}


class Episode(unittest.TestCase):
    """Sesenta palabras de 0,4 s cada medio segundo, con silencios de tres segundos tras algunas."""

    LONG = (10, 20, 30, 40)

    def setUp(self):
        self.times, t = [], 0.0
        for i in range(1, 61):
            self.times.append((round(t, 3), round(t + 0.4, 3)))
            t += 3.4 if i in self.LONG else 0.5
        self.total = round(t + 1, 3)
        words = [{"t_ini": a, "t_fin": b, "track_id": "A", "speaker_id": "A1", "word_id": str(i), "text": f"voz{i:03d}"}
                 for i, (a, b) in enumerate(self.times, 1)]
        fingerprint = {"size": 9, "hash_muestreado": "h", "inventario_sha256": "i"}
        self.store = make_store({"media": {"path": "ensayo.wav", "duration": self.total, "fingerprint": fingerprint},
                                 "conversation": {"utterances": []}, "tracks": {"A": {"words": words, "laughter": []}}})
        self.master = self.store.master
        self.cuts = trims.new_document(fingerprint, self.total)
        self.options = {"editorial_pass": "General", "target_seconds": 5, "pauses": "balanced"}
        self.zones = []
        kinds = ("dead", "doubtful", "protected", "dead")
        self.measured = {"schema": "editorial-pauses/1", "pace": "balanced", "tracks": {}, "brief": [],
                         "pauses": [self.pause(n, k, kind) for n, (k, kind) in enumerate(zip(self.LONG, kinds, strict=True), 1)]}

    def end(self, i):
        return self.times[i - 1][1]

    def start(self, i):
        return self.times[i - 1][0]

    def pause(self, n, after, kind):
        a, b = round(self.end(after) + 0.2, 3), self.start(after + 1)
        return {"id": f"P{n:03d}", "after": after, "before": after + 1, "t_ini": a, "t_fin": b, "seconds": round(b - a, 3),
                "kind": kind, "why": f"Motivo {n}.", "suggest": {"dead": "remove", "doubtful": "tighten"}.get(kind, "keep"),
                "cut": {"remove": [round(a + 0.2, 3), round(b - 0.15, 3)], "tighten": [round(a + 0.5, 3), round(b - 0.35, 3)]},
                "context": {"left": "voice", "right": "voice"}, "sound": {}}

    def zone(self, a, b, label="Presentación"):
        return {"state": "accepted", "label": label, "item_id": "z", "ranges": [{"t_ini": a, "t_fin": b}]}

    def plan(self, items=(), answers=(), edits=None, *, cuts=None, measured=True, options=None):
        cuts = self.cuts if cuts is None else cuts
        before = deepcopy(cuts), deepcopy(self.measured)
        report = edit.podcast_plan(self.master, cuts, options or self.options, cep.words(self.master), self.zones, list(items),
                                   pauses=self.measured if measured else None, answers=list(answers), edits=edits)
        self.assertEqual((cuts, self.measured), before)
        if report.document:
            self.check(report)
        return report

    def check(self, report):
        """Lo que se quita nunca parte una palabra que se queda y las piezas explican todo lo que se quita."""
        gone = trims.enabled_intervals({"cuts": [c for c in report.document["cuts"] if c["enabled"]]})
        shown = trims.merge_intervals((p["t_ini"], p["t_fin"]) for p in report.pieces if p["enabled"])
        for a, b in report.intervals:
            self.assertTrue(any(x <= a and b <= y for x, y in shown), (a, b, shown))
        self.assertEqual([p["t_ini"] for p in report.pieces], sorted(p["t_ini"] for p in report.pieces))
        for p in report.pieces:
            if p["enabled"]:
                self.assertLessEqual(p["limits"][0], p["t_ini"])
                self.assertGreaterEqual(p["limits"][1], p["t_fin"])
            self.assertFalse(p["enabled"] and any(
                z["ranges"][0]["t_ini"] < min(b, p["t_fin"]) and max(a, p["t_ini"]) < z["ranges"][0]["t_fin"]
                for z in self.zones for a, b in gone), p)

    @staticmethod
    def row(report, name):
        return next(r for r in report.pauses if r["id"] == name)

    @staticmethod
    def piece(report, key):
        return next((p for p in report.pieces if p["key"] == key), None)


class DefaultRuleTests(Episode):
    def test_dead_air_goes_and_the_rest_stays_with_its_reason(self):
        report = self.plan()
        self.assertEqual(report.intervals, [self.measured["pauses"][i]["cut"]["remove"] for i in (0, 3)])
        self.assertEqual([(r["id"], r["action"], r["by"], r["reason"]) for r in report.pauses], [
            ("P001", "remove", "app", "Motivo 1."), ("P002", "keep", "app", "Motivo 2."),
            ("P003", "keep", "app", "Motivo 3."), ("P004", "remove", "app", "Motivo 4.")])
        self.assertEqual([r["left"] for r in report.pauses], [0.35, 2.8, 2.8, 0.35])
        first = report.pieces[0]
        self.assertEqual(first, {
            "key": "p10-11", "type": "pause", "numbers": [], "pause": "P001", "title": "Pausa de 2,8 s", "reason": "Motivo 1.",
            "action": "remove", "kind": "dead", "by": "app", "t_ini": 5.3, "t_fin": 7.75, "enabled": True, "kept": False,
            "edited": False, "limits": [0.0, self.total]})
        cut = report.document["cuts"][0]
        self.assertEqual(cut["pause"], {"id": "P001", "kind": "dead", "action": "remove"})
        self.assertEqual((cut["origin"], cut["codex"], cut["editorial_pass"], cut["edited"]), ("ai", True, "General", False))
        self.assertEqual(edit.tally(report), {"content": 0, "pauses": 2, "kept": 2, "pause_seconds": 4.9})

    def test_answers_win_and_odd_ones_are_explained(self):
        report = self.plan(answers=[answer("P001", "keep", "Deja caer la frase."), answer("P002", "tighten"),
                                    answer("P003", "remove", "Sobra."), answer("P099", "remove"), answer("P001", "remove"),
                                    answer("P004", "borrar"), "nada"])
        self.assertEqual([(r["action"], r["by"]) for r in report.pauses],
                         [("keep", "ai"), ("tighten", "ai"), ("tighten", "ai"), ("remove", "app")])
        self.assertEqual(self.row(report, "P001")["reason"], "Deja caer la frase.")
        self.assertGreaterEqual(sum(n["code"] == "pauses" for n in report.notices), 4)
        self.assertEqual(report.problems, [])

    def test_without_a_measurement_nothing_changes(self):
        items = [item(5, 8), item(12, 14)]
        plain = {k: v for k, v in self.options.items() if k != "pauses"}
        a, b = self.plan(items, measured=False), self.plan(items, measured=False, options=plain)
        self.assertEqual(podcast.choices(a.document), podcast.choices(b.document))
        self.assertEqual((a.pauses, [p["key"] for p in a.pieces]), ([], ["w5-8", "w12-14"]))
        self.assertNotIn("pauses", a.document)
        self.assertEqual(a.pieces[0], {
            "key": "w5-8", "type": "content", "numbers": [1], "pause": None, "title": "Desvío", "reason": "No aporta",
            "action": "remove", "kind": None, "by": "ai", "t_ini": 2.0, "t_fin": 3.92, "enabled": True, "kept": False,
            "edited": False, "limits": [0.0, self.total]})

    def test_a_pause_that_is_no_longer_there_is_ignored_with_a_notice(self):
        self.measured["pauses"][0].update(after=400, before=401)
        self.measured["pauses"][3].update(after=12, before=13)  # Otras palabras en ese sitio.
        report = self.plan()
        self.assertEqual([r["id"] for r in report.pauses], ["P002", "P003"])
        self.assertEqual(report.intervals, [])
        self.assertIn("2 pausas ya no están", report.notices[0]["note"])

    def test_source_range_leaves_the_other_pauses_alone(self):
        self.options["region"] = [0, 12]
        self.assertEqual([r["id"] for r in self.plan().pauses], ["P001"])


class ContentTests(Episode):
    def test_a_pause_inside_a_cut_counts_again_when_its_content_is_kept(self):
        inside = self.plan([item(8, 13)])
        self.assertEqual([p["key"] for p in inside.pieces], ["w8-13", "p40-41"])
        self.assertEqual((self.row(inside, "P001")["covered"], self.row(inside, "P001")["left"]), (True, 0))
        self.assertEqual(edit.tally(inside)["pauses"], 1)
        kept = self.plan([item(8, 13)], edits={"w8-13": {"keep": True}})
        self.assertEqual([(p["key"], p["enabled"]) for p in kept.pieces], [("w8-13", False), ("p10-11", True), ("p40-41", True)])
        self.assertFalse(self.row(kept, "P001")["covered"])

    def test_nothing_is_left_between_a_cut_and_the_pause_beside_it(self):
        left = self.plan([item(8, 10)])
        self.assertEqual(trims.enabled_intervals(left.document)[0], (3.5, 7.75))
        self.assertEqual((self.piece(left, "p10-11")["t_ini"], self.row(left, "P001")["left"]), (5.1, 0.15))
        right = self.plan([item(11, 13)])
        self.assertEqual(trims.enabled_intervals(right.document)[0], (5.3, self.end(13) + 0.02))
        both = self.plan([item(8, 10), item(11, 13)])
        self.assertEqual(trims.enabled_intervals(both.document)[0], (3.5, self.end(13) + 0.02))
        tight = self.plan([item(18, 20)], [answer("P002", "tighten")])
        self.assertIn((self.start(18), round(self.start(21) - 0.35, 3)), trims.enabled_intervals(tight.document))

    def test_a_word_a_laugh_or_an_unknown_sound_in_between_is_never_swallowed(self):
        expected = [[3.5, 4.42], [5.3, 7.75]]
        self.assertEqual(self.plan([item(8, 9)]).intervals[:2], expected)
        self.master["tracks"]["A"]["laughter"] = [{"t_ini": 4.92, "t_fin": 5.05}]
        self.assertEqual(self.plan([item(8, 10)]).intervals[1], [5.3, 7.75])
        self.master["tracks"]["A"]["laughter"] = []
        self.measured["pauses"][0]["context"]["left"] = "sound"
        self.assertEqual(self.plan([item(8, 10)]).intervals[1], [5.3, 7.75])

    def test_a_cut_reaches_a_measured_pause_and_leaves_it_whole(self):
        for name, first, last, after, interval in (("P002", 18, 20, 20, [self.start(18), self.end(20) + 0.2]),
                                                   ("P002", 21, 23, 20, [self.start(21), self.end(23) + 0.02])):
            with self.subTest(first=first):
                report = self.plan([item(first, last)], [answer(name, "keep")])
                self.assertIn([round(t, 3) for t in interval], report.intervals)
                self.assertEqual(self.row(report, name)["left"], self.row(report, name)["seconds"])
        # Una pausa corta, de las que no se listan, también dice dónde calla.
        brief = {**self.measured["pauses"].pop(1), "t_ini": self.end(20) + 0.25}
        self.measured["brief"] = [brief]
        self.assertIn([self.start(18), round(self.end(20) + 0.25, 3)], self.plan([item(18, 20)]).intervals)
        brief["t_ini"] = self.end(20) + 0.5  # Tan lejos ya no dice si lo de en medio es de la palabra.
        self.assertIn([self.start(18), round(self.end(20) + 0.08, 3)], self.plan([item(18, 20)]).intervals)

    def test_near_the_minimum_a_pause_goes_before_the_tails_of_the_cuts(self):
        cuts = [item(3, 4), item(14, 15), item(24, 25), item(34, 35)]
        loose = self.plan(cuts)
        self.assertEqual(loose.intervals[0], [self.start(3), self.end(4) + 0.02])
        self.options["target_seconds"] = self.total - 0.9 * 4 - 2.45 * 2  # Justo lo que piden los cortes y las pausas.
        report = self.plan(cuts)
        self.assertEqual([r["action"] for r in report.pauses], [r["action"] for r in loose.pauses])
        self.assertEqual(report.intervals[0], [self.start(3), self.end(4)])

    def test_a_silence_alone_between_two_cuts_is_not_left_floating(self):
        cuts = [item(18, 20), item(21, 23)]
        report = self.plan(cuts)
        self.assertIn((self.start(18), self.end(23) + 0.02), trims.enabled_intervals(report.document))
        self.assertIn("sola", self.row(report, "P002")["reason"])
        self.assertEqual(self.row(self.plan(cuts, [answer("P002", "keep")]), "P002")["action"], "keep")
        self.assertEqual(self.row(self.plan([item(28, 30), item(31, 33)]), "P003")["action"], "keep")

    def test_protected_zones_manual_and_disabled_cuts_always_win(self):
        pause = self.measured["pauses"][0]
        self.zones = [self.zone(pause["t_fin"] - 0.1, self.end(12))]
        report = self.plan(answers=[answer("P001", "remove")])
        self.assertEqual((self.row(report, "P001")["action"], self.row(report, "P001")["reason"]),
                         ("keep", "Coincide con la zona protegida «Presentación»."))
        self.zones = []
        trims.add_cut(self.cuts, 6, 6.5, enabled=False, reason="No tocar")
        self.assertIn("desactivaste", self.row(self.plan(), "P001")["reason"])
        self.cuts["cuts"].clear()
        manual = trims.add_cut(self.cuts, 6, 6.5)
        report = self.plan()
        self.assertTrue(self.row(report, "P001")["covered"])
        self.assertEqual([c for c in report.document["cuts"] if c["t_ini"] < 10], trims.validate_document(
            {**self.cuts, "cuts": [manual]})["cuts"])
        self.assertEqual(self.row(report, "P001")["left"], 2.3)

    def test_content_goes_first_when_premiere_or_the_minimum_leave_no_room(self):
        self.measured["pauses"][3]["cut"]["remove"][1] -= 0.5
        with patch.object(edit, "_MAX_CUTS", 2):
            report = self.plan([item(50, 52)])
        self.assertEqual([p["key"] for p in report.pieces], ["p10-11", "w50-52"])
        self.assertIn("No cabe", self.row(report, "P004")["reason"])
        self.assertIn("1 pausa se conserva", report.notices[-1]["note"])
        self.assertEqual(report.problems, [])
        self.options["target_seconds"] = self.total - self.end(52) + self.start(50) - 2
        report = self.plan([item(50, 52)])
        self.assertEqual((report.problems, [p["key"] for p in report.pieces]), ([], ["p40-41", "w50-52"]))
        self.assertIn("mínimo", self.row(report, "P001")["reason"])
        self.options["target_seconds"] = self.total - 1
        report = self.plan([item(50, 52)])
        self.assertEqual([p["code"] for p in report.problems], ["duration"])
        self.assertEqual([r["action"] for r in report.pauses], ["keep"] * 4)

    def test_every_minimum_is_reached_exactly_or_from_above(self):
        for cents in range(0, 700, 13):
            self.options["target_seconds"] = round(self.total - cents / 100, 2)
            report = self.plan(answers=[answer("P002", "remove"), answer("P003", "tighten")])
            self.assertEqual(report.problems, [], cents)
            self.assertGreaterEqual(podcast.duration(report.document), self.options["target_seconds"] - 1e-7)


class AdjustmentTests(Episode):
    def test_moved_edges_win_over_words_and_laughter(self):
        self.master["tracks"]["A"]["laughter"] = [{"t_ini": 1.9, "t_fin": 2.6}]
        edits = {"w3-8": {"t_ini": 2.2, "t_fin": 4.63}}
        report = self.plan([item(3, 8)], edits=edits)
        self.assertEqual((report.problems, report.intervals[0]), ([], [2.2, 4.63]))
        piece = self.piece(report, "w3-8")
        self.assertEqual((piece["edited"], piece["by"], report.ranges[1]), (True, "user", (2.2, 4.63)))
        self.assertTrue(report.document["cuts"][0]["edited"])
        # El borde que el usuario no tocó se sigue comprobando, y apartado no es lo mismo que conservado.
        half = self.plan([item(5, 8)], edits={"w5-8": {"t_fin": 4.63}})
        self.assertEqual(([p["code"] for p in half.problems], self.piece(half, "w5-8")["kept"]), (["laughter"], False))
        self.assertEqual([c["enabled"] for c in half.document["cuts"]], [True, True])
        # Con las reglas anteriores, un borde justo en la palabra repite la propuesta. Ahora el corte llega más allá.
        for blocks in (True, False):
            same = edit.podcast_plan(self.master, self.cuts, self.options, cep.words(self.master), [], [item(3, 8)],
                                     edits={"w3-8": {"t_ini": 1.0, "t_fin": 3.9}}, blocks=blocks)
            self.assertEqual((same.intervals, self.piece(same, "w3-8")["edited"]), ([[1.0, 3.9]], not blocks))

    def test_edges_stop_at_the_limits(self):
        self.zones = [self.zone(0.4, 0.9), self.zone(4.6, 4.8)]
        self.assertEqual(self.piece(self.plan([item(3, 8)]), "w3-8")["limits"], [0.9, 4.6])
        report = self.plan([item(3, 8)], edits={"w3-8": {"t_ini": 0.1, "t_fin": 20}})
        self.assertEqual(report.intervals[0], [0.9, 4.6])
        lost = self.plan([item(3, 8)], edits={"w3-8": {"t_ini": 0.5, "t_fin": 0.8}})
        self.assertEqual((lost.intervals[0], lost.notices[0]["code"]), ([1.0, 3.9], "edits"))

    def test_dragging_an_edge_out_of_a_conflict_solves_it(self):
        self.zones = [self.zone(3.6, 3.8)]
        report = self.plan([item(3, 8)])
        piece = self.piece(report, "w3-8")
        self.assertEqual((report.affected, piece["enabled"], piece["edited"], piece["limits"]), ({1}, False, False, [0.0, 3.6]))
        solved = self.plan([item(3, 8)], edits={"w3-8": {"t_fin": 3.5}})
        self.assertEqual((solved.problems, solved.intervals[0]), ([], [1.0, 3.5]))
        forced = self.plan([item(3, 8)], edits={"w3-8": {"keep": False}})
        self.assertEqual((forced.problems, forced.intervals[0]), ([], [1.0, 3.6]))

    def test_overlapping_cuts_are_one_union_and_two_adjustable_pieces(self):
        items = [item(3, 8, "Uno"), item(6, 9, "Dos")]
        report = self.plan(items)
        self.assertEqual((report.intervals[0], len(report.pieces)), ([1.0, 4.42], 4))
        moved = self.plan(items, edits={"w6-9": {"t_fin": 4.6}})
        self.assertEqual(moved.intervals[0], [1.0, 4.6])
        kept = self.plan(items, edits={"w6-9": {"keep": True}})
        self.assertEqual(kept.intervals[0], [1.0, 2.5])
        self.assertEqual(self.piece(kept, "w3-8")["limits"], [0.0, 2.5])
        self.assertEqual([p["enabled"] for p in kept.pieces[:2]], [True, False])
        inside = self.plan([item(3, 12), item(6, 7)], edits={"w6-7": {"keep": True}})
        self.assertEqual(inside.intervals[:2], [[1.0, 2.5], [3.4, self.end(12) + 0.02]])

    def test_repeated_items_share_one_piece(self):
        report = self.plan([item(3, 8), item(3, 8)])
        self.assertEqual(self.piece(report, "w3-8")["numbers"], [1, 2])

    def test_pauses_are_kept_removed_and_dragged_by_the_user(self):
        edits = {"p10-11": {"keep": True}, "p20-21": {"keep": False}, "p30-31": {"keep": False},
                 "p40-41": {"t_ini": self.end(40) + 1}}
        report = self.plan(edits=edits)
        self.assertEqual([(r["action"], r["by"]) for r in report.pauses],
                         [("keep", "user"), ("remove", "user"), ("tighten", "user"), ("remove", "user")])
        self.assertEqual([(p["key"], p["enabled"], p["edited"]) for p in report.pieces],
                         [("p10-11", False, True), ("p20-21", True, True), ("p30-31", True, True), ("p40-41", True, True)])
        self.assertEqual(report.intervals[-1], [round(self.end(40) + 1, 3), round(self.start(41) - 0.15, 3)])
        kept = report.document["cuts"][0]
        self.assertEqual((kept["enabled"], kept["pause"]["action"], kept["reason"]), (False, "keep", "Conservaste esta pausa."))
        self.assertTrue(all(c["edited"] for c in report.document["cuts"] if c["enabled"]))

    def test_a_dragged_pause_goes_if_its_edges_take_as_much_as_removing_it(self):
        a, b = self.end(20) + 0.2, self.start(21)  # La IA la conserva. Quitarla se lleva de a + 0,2 a b - 0,15.
        for edges, action in (((a, b), "remove"), ((a + 0.2, b - 0.05), "remove"), ((a + 0.2, b - 0.15), "remove"),
                              ((a + 0.2, b - 0.3), "tighten"), ((a + 1, b), "tighten")):
            edits = {"p20-21": dict(zip(("t_ini", "t_fin"), (round(t, 3) for t in edges)), keep=False)}
            report = self.plan(answers=[answer("P002", "keep")], edits=edits)
            self.assertEqual((self.row(report, "P002")["action"], self.piece(report, "p20-21")["action"]), (action,) * 2, edges)

    def test_a_dragged_pause_is_not_stretched_to_the_cut_beside_it(self):
        report = self.plan([item(8, 10)], edits={"p10-11": {"t_ini": 6.0}})
        self.assertEqual(report.intervals[:2], [[3.5, 5.1], [6.0, 7.75]])

    def test_a_stretched_pause_stops_at_what_the_user_kept(self):
        far = {"p10-11": {"t_fin": self.end(24)}}
        for key, items, stop in (("w14-16", [item(14, 16)], self.start(14)), ("p20-21", [], round(self.end(20) + 0.2, 3))):
            with self.subTest(key=key):
                self.assertEqual(trims.enabled_intervals(self.plan(items, edits=far).document)[0], (5.3, self.end(24)))
                report = self.plan(items, edits={**far, key: {"keep": True}})
                self.assertEqual(report.intervals[0], [5.3, stop])
                self.assertEqual(self.piece(report, "p10-11")["limits"][1], stop)
        # Lo que se conserva es la conversación. La pausa que tiene dentro se sigue ajustando.
        inside = {"w8-13": {"keep": True}, "p10-11": {"t_fin": self.end(11)}}
        self.assertEqual(self.plan([item(8, 13)], edits=inside).intervals[0], [5.3, self.end(11)])

    def test_edits_of_other_versions_are_harmless(self):
        report = self.plan([item(3, 8)], edits={"w1-60": {"keep": True}, "p1-2": {"keep": False}})
        self.assertEqual(podcast.choices(report.document), podcast.choices(self.plan([item(3, 8)]).document))


class ApplyTests(Episode):
    def apply(self, report):
        path = Path(self.enterContext(TemporaryDirectory())) / "trims.json"
        doc = trims.validate_document(deepcopy(report.document), fingerprint=self.cuts["media"], duration=self.total)
        trims.save_document(path, doc)
        return trims.load_document(path, fingerprint=self.cuts["media"], duration=self.total)

    def test_reasons_survive_and_do_not_count_as_decisions(self):
        saved = self.apply(self.plan(answers=[answer("P001", "keep", "Prepara el remate.")]))
        self.assertEqual(saved["pauses"]["pace"], "balanced")
        self.assertEqual([(r["id"], r["reason"], r["by"]) for r in saved["pauses"]["kept"]], [
            ("P001", "Prepara el remate.", "ai"), ("P002", "Motivo 2.", "app"), ("P003", "Motivo 3.", "app")])
        self.assertEqual(set(saved["pauses"]["kept"][0]),
                         {"id", "key", "t_ini", "t_fin", "seconds", "kind", "reason", "by"})
        bare = {k: v for k, v in saved.items() if k != "pauses"}
        self.assertEqual(podcast.basis("d", [], saved, {}), podcast.basis("d", [], bare, {}))

    def test_what_the_user_kept_protects_that_passage_next_time(self):
        items, edits = [item(8, 13), item(50, 52)], {"w8-13": {"keep": True}, "p40-41": {"keep": True}}
        first = self.plan(items, edits=edits)
        self.cuts = self.apply(first)
        off = [c for c in self.cuts["cuts"] if not c["enabled"]]
        self.assertEqual([(c["title"], c.get("kept")) for c in off], [("Desvío", "content"), ("Pausa de 2,8 s", None)])
        self.assertIn("No aporta", off[0]["reason"])
        again = self.plan(items)
        self.assertEqual([p["code"] for p in again.problems], ["fixed"])
        # Conservar la conversación no devuelve el aire muerto que tenía dentro. La pausa conservada sí se queda.
        self.assertEqual(again.intervals, first.intervals)
        self.assertEqual((self.row(again, "P001")["action"], self.row(again, "P004")["action"]), ("remove", "keep"))

    def test_a_stretched_pause_stops_at_what_was_kept_in_an_applied_proposal(self):
        empty = self.cuts
        for (first, last), end, stop in (((14, 16), self.end(24), self.start(14)), ((8, 13), self.end(11), self.end(11))):
            with self.subTest(first=first):
                self.cuts = empty
                self.cuts = self.apply(self.plan([item(first, last)], edits={f"w{first}-{last}": {"keep": True}}))
                report = self.plan(edits={"p10-11": {"t_fin": end}})
                self.assertEqual(report.intervals[0], [5.3, stop])
                self.assertGreaterEqual(self.piece(report, "p10-11")["limits"][1], stop)
        self.assertEqual([c["kept"] for c in self.cuts["cuts"] if not c["enabled"]], ["content"])

    def test_a_content_only_proposal_keeps_the_pauses_already_removed(self):
        self.cuts = self.apply(self.plan())
        plain = {k: v for k, v in self.options.items() if k != "pauses"}
        report = self.plan([item(50, 52)], measured=False, options=plain)
        self.assertEqual([bool(c.get("pause")) for c in report.document["cuts"]], [True, True, False])
        self.assertEqual(report.document["pauses"], self.cuts["pauses"])
        redone = self.plan(answers=[answer("P001", "keep")])
        self.assertEqual([c["pause"]["id"] for c in redone.document["cuts"]], ["P004"])

    def test_untouched_pauses_bring_back_the_ones_already_removed(self):
        self.cuts = self.apply(self.plan([item(50, 52)], [answer("P002", "remove")], edits={"p40-41": {"t_ini": self.end(40) + 1}}))
        self.assertEqual([c.get("pause", {}).get("id") for c in self.cuts["cuts"]], ["P001", "P002", "P004", None])
        self.options["pauses"] = "none"
        part = self.plan([item(50, 52)], measured=False, options={**self.options, "region": [0, 12]}).document
        self.assertEqual([c.get("pause", {}).get("id") for c in part["cuts"]][:2], ["P002", "P004"])
        self.assertEqual(part["pauses"]["pace"], "balanced")  # Lo demás sigue con el suyo.
        self.cuts = self.apply(self.plan([item(50, 52)], measured=False))
        self.assertEqual([c.get("pause", {}).get("id") for c in self.cuts["cuts"]], ["P004", None])  # La ajustó la persona.
        self.assertEqual(self.cuts["pauses"], {"pace": "none", "kept": []})
        self.options["pauses"] = "balanced"
        self.assertEqual(self.plan().document["pauses"]["pace"], "balanced")

    def test_a_pass_on_a_range_only_updates_its_own_reasons(self):
        self.cuts = self.apply(self.plan())
        self.options["region"] = [0, self.end(22)]
        report = self.plan(answers=[answer("P002", "remove")])
        self.assertEqual([r["id"] for r in report.document["pauses"]["kept"]], ["P003"])
        self.assertEqual([c["pause"]["id"] for c in report.document["cuts"]], ["P001", "P002", "P004"])
        # El ritmo del episodio tampoco pasa a ser el de una pasada sobre un trozo.
        self.cuts["pauses"]["pace"] = "calm"
        self.assertEqual(self.plan().document["pauses"]["pace"], "calm")
        del self.options["region"]
        self.assertEqual(self.plan().document["pauses"]["pace"], self.measured["pace"])

    def test_continuity_only_sees_the_joins_of_the_content(self):
        source = cep.words(self.master)
        doc = self.plan([item(8, 10), item(50, 52)]).document
        blocks, = edit.projection("Podcast", doc, source)
        self.assertEqual([(b["start"], b["end"]) for b in blocks],
                         [(0, 3.5), (5.1, self.start(50)), (self.end(52) + 0.02, self.total)])
        # Si el usuario estira una pausa sobre lo que se dice, eso sí se quita de la conversación.
        doc = self.plan(edits={"p10-11": {"t_fin": self.end(13)}}).document
        blocks, = edit.projection("Podcast", doc, source)
        self.assertEqual(len(blocks), 2)


class RequestTests(Episode):
    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.archive = DraftStore(root / "podcast")
        self.ask = self.enterContext(patch("codex_local.ask"))
        self.updates, self.feedback = [], ""

    @property
    def timeline(self):
        return [{"layer_id": "autor", "items": self.zones}]

    def send(self, *responses, parent=None, origin=None, **kwargs):
        self.ask.reset_mock()
        self.ask.side_effect = responses[0] if responses and callable(responses[0]) else responses
        self.updates.clear()
        turn = {"model": "simulado", "effort": "medium", "feedback": "", "options": self.options}
        meta = {"basis": podcast.basis("d", self.timeline, self.cuts, {}), "turn": turn}
        if parent:
            meta["turn"]["options"] = parent["turn"]["options"]
        if origin:
            turn["origin"] = origin
        before = deepcopy(self.cuts)
        draft = podcast.Request(self.archive, meta, parent=parent, **kwargs).run(
            self.store, self.timeline, self.cuts, [], self.archive.directory.parent, Event(), self.updates.append)
        self.assertEqual(self.cuts, before)
        return self.archive.load(draft["id"])

    def propose(self, items=(), answers=(), audit=APPROVED, **kwargs):
        result = {"summary": "Primer montaje", "items": list(items), "pauses": list(answers)}
        return self.send(result, *([audit] if items else []), pauses=self.measured, **kwargs)

    def talk(self, parent, *pauses, changes=(), text="Hecho.", **kwargs):
        """El modelo insiste en la misma respuesta y aprueba cualquier revisión de continuidad."""
        reply = {"reply": text, "changes": list(changes), "read": [], "pauses": list(pauses)}
        return self.send(lambda folder, prompt, shape, *_, **__: APPROVED if "issues" in shape["properties"] else reply,
                         parent=parent, **{"target": "all", **kwargs})

    def inspect(self, draft, edits=None, **kwargs):
        return podcast.inspect_draft(self.master, self.timeline, self.cuts, draft, edits, **kwargs)

    def prompt(self, call=0):
        return self.ask.call_args_list[call].args[1]

    def context(self, call=0):
        text = self.prompt(call)
        return json.JSONDecoder().raw_decode(text, text.index('{"peticion"'))[0]


class ProposalTests(RequestTests):
    def test_pauses_travel_in_place_and_the_answer_is_saved(self):
        draft = self.propose([item(50, 52)], [answer("P002", "tighten", "Se enfría.")])
        text = self.prompt()
        for mark in ("10:voz010 \n[P001 2,8 s · aire muerto] \n[7.9s A1] 11:voz011", "[P002 2,8 s · dudosa]",
                     "[P003 2,8 s · protegida]", '"seconds_removed_by_default":4.9'):
            self.assertIn(mark, text)
        shape = self.ask.call_args_list[0].args[2]
        self.assertEqual(shape["required"], ["summary", "items", "pauses"])
        self.assertEqual(set(shape["properties"]["pauses"]["items"]["properties"]), {"id", "action", "reason"})
        self.assertEqual((draft["pauses"], draft["result"]["pauses"][0]["id"]), (self.measured, "P002"))
        self.assertEqual((draft["status"], draft["turn"]["options"]["pauses"]), ("approved", "balanced"))
        self.assertIn("3 se acortan o se quitan", next(u.text for u in self.updates if u.kind == "draft"))
        audit = self.prompt(1)
        self.assertIn(f"[[0,0.0,0.0],[1,{self.start(50)},{self.end(52) + 0.02}],[2,{self.total},{self.total}]]", audit)
        self.assertEqual(self.inspect(draft).intervals, draft["intervals"])
        self.assertTrue(podcast.can_apply(draft, self.inspect(draft)))

    def test_a_microphone_that_ends_later_keeps_the_draft(self):
        last = self.end(60)
        end = dict(self.measured["pauses"][0], id="P005", after=60, before=61, t_ini=last, t_fin=self.total,
                   seconds=round(self.total - last, 3), context={"left": "voice", "right": "edge"},
                   cut=dict.fromkeys(("remove", "tighten"), [round(last + 0.5, 3), self.total]))
        self.measured["pauses"].append(end)
        draft = self.propose()
        self.assertEqual(draft["intervals"][-1][1], self.total)
        self.master["media"]["duration"] = self.cuts["duration"] = self.total + 40
        self.assertEqual(self.inspect(draft).intervals, draft["intervals"])

    def test_a_cut_at_the_edge_does_not_take_what_a_later_microphone_brings(self):
        draft = self.propose([item(1, 2), item(59, 60)])
        original = draft["intervals"]
        self.assertEqual((original[0][0], original[-1][1]), (0, self.total))
        for lead in (0, 12.0):  # Uno que solo acaba más tarde, y otro que además empezó antes.
            with self.subTest(lead=lead):
                for word in self.master["tracks"]["A"]["words"] if lead else ():
                    word.update(t_ini=round(word["t_ini"] + lead, 3), t_fin=round(word["t_fin"] + lead, 3))
                self.master["media"]["duration"] = self.cuts["duration"] = self.total + lead + 20
                if lead:
                    moved = sequence_retime.later_draft(draft, lead, self.master, "")
                    draft = self.archive.load(self.archive.create(moved)["id"])
                read = [[round(a + lead, 3), round(b + lead, 3)] for a, b in original]
                self.assertEqual(self.inspect(draft).intervals, read)
                self.measured = draft["pauses"]
                child = self.talk(draft, text="No cambio nada.")  # La versión que sale de conversar tampoco lo quita.
                self.assertEqual((child["parent"], self.inspect(child).intervals), (draft["id"], read))
                draft = child

    def test_only_pauses_need_no_second_reading(self):
        draft = self.propose(answers=[answer("P002", "tighten")])
        self.ask.assert_called_once()
        self.assertEqual((draft["status"], len(draft["intervals"])), ("approved", 3))
        self.assertIn("Solo se ajustan pausas", draft["note"])

    def test_without_measurement_the_request_is_the_old_one(self):
        draft = self.send({"summary": "x", "items": []})
        self.assertEqual(self.ask.call_args.args[2], edit.schema("Podcast"))
        self.assertNotIn("[P0", self.prompt())
        self.assertNotIn("aire muerto", self.prompt())
        self.assertFalse({"pauses", "edits"} & draft.keys())
        self.assertNotIn("pauses", draft["turn"]["options"])
        self.assertNotIn("pauses", draft["document"])

    def test_untouched_pauses_are_a_pace_of_the_request(self):
        self.cuts = self.propose([item(50, 52)])["document"]
        self.options["pauses"] = "none"
        draft = self.propose([item(50, 52)])  # Aunque llegue la medición, no se usa.
        self.assertNotIn("[P0", self.prompt())
        self.assertIn('"seconds_already_removed":0', self.prompt())
        self.assertEqual((draft["turn"]["options"]["pauses"], draft.get("pauses")), ("none", None))
        self.assertEqual(draft["intervals"], [[self.start(50), self.end(52) + 0.02]])
        child = self.talk(draft, text="No cambio nada.")
        for version in (draft, child):
            self.assertEqual(self.inspect(version).document["pauses"], {"pace": "none", "kept": []})
            self.assertEqual(self.inspect(version).intervals, draft["intervals"])

    def test_range_and_decided_pauses_are_not_asked(self):
        self.options["region"] = [0, self.end(35)]
        self.zones = [{**self.zone(self.start(29), self.end(32)), "comment": ""}]
        trims.add_cut(self.cuts, 6, 6.5, accepted=True)
        self.propose()
        text = self.prompt()
        self.assertIn("[P002", text)
        for name in ("[P001", "[P003", "[P004"):
            self.assertNotIn(name, text)

    def test_the_chosen_pace_reaches_the_measurement(self):
        self.options["pauses"] = "lively"
        retimed = {**self.measured, "pace": "lively"}
        with patch.object(pause_analysis, "retime", return_value=retimed) as retime:
            draft = self.propose()
        retime.assert_called_once_with(self.measured, "lively")
        self.assertEqual((draft["pauses"]["pace"], draft["document"]["pauses"]["pace"]), ("lively", "lively"))

    def test_silence_pass_uses_the_measured_pauses(self):
        self.options["editorial_pass"] = "Silencios"
        draft = self.propose(answers=[answer("P002", "remove")])
        self.assertIn("Decide en pauses y deja items vacío", self.prompt())
        self.assertNotIn("Para cada pausa usa first", self.prompt())
        self.assertEqual(len(draft["intervals"]), 3)

    def test_a_tampered_montage_is_still_detected(self):
        draft = self.propose([item(50, 52)])
        broken = deepcopy(draft)
        broken["document"]["cuts"][0]["pause"]["action"] = "tighten"
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.inspect(broken)
        material = edit.Material(self.master)
        self.inspect(draft, material=material)
        with patch.object(podcast, "verify_document") as verify:
            report = self.inspect(draft, {"p10-11": {"keep": True}}, material=material)
        verify.assert_not_called()
        self.assertEqual(self.row(report, "P001")["by"], "user")


class ConversationTests(RequestTests):
    def test_a_named_pause_can_change_from_any_scope_without_another_review(self):
        audit = {"approved": False, "note": "Revisar", "issues": [{"join": 1, "note": "Falta la pregunta."}]}
        parent = self.propose([item(50, 52)], audit=audit)
        child = self.talk(parent, answer("P002", "remove", "Se enfría."), answer("P001", "keep"), target="range",
                          area=(36, 38), feedback="quita también p002")
        self.assertEqual(self.ask.call_args.args[2]["required"], ["reply", "changes", "read", "pauses"])
        self.assertIn("[P002 2,8 s · dudosa · se conserva]", self.prompt())
        self.assertEqual([(c["id"], c["previous"], c["action"]) for c in child["pause_changes"]], [("P002", "keep", "remove")])
        self.assertEqual(child["rejected"], ["P001 está fuera del alcance elegido y se conserva igual."])
        self.assertEqual((child["status"], child["issues"]), ("warning", parent["issues"]))
        self.assertNotIn("changes", child)
        self.assertEqual(self.row(self.inspect(child), "P002")["reason"], "Se enfría.")

    def test_more_pauses_in_one_part_changes_only_that_part(self):
        parent = self.propose(answers=[answer("P002", "tighten")])
        child = self.talk(parent, answer("P001", "keep"), answer("P004", "keep"), target="range", area=(0, 12),
                          feedback="Deja más pausas en esta parte")
        self.assertEqual(child["rejected"], ["P004 está fuera del alcance elegido y se conserva igual."])
        self.assertEqual([r["action"] for r in self.inspect(child).pauses], ["keep", "tighten", "keep", "remove"])
        self.assertEqual([p["id"] for p in self.context()["pausas"] if p["editable"]], ["P001"])
        self.assertEqual(child["result"]["pauses"], [answer("P002", "tighten"), answer("P001", "keep")])

    def test_a_question_changes_nothing(self):
        parent = self.propose([item(50, 52)], [answer("P002", "tighten")])
        child = self.talk(parent, answer("P002", "tighten"), text="Porque ahí baja el ritmo.")
        self.ask.assert_called_once()
        for key in ("status", "result", "document", "intervals", "pauses"):
            self.assertEqual(child[key], parent[key], key)
        self.assertNotIn("pause_changes", child)

    def test_what_cannot_be_done_is_explained_once(self):
        self.zones = [{**self.zone(self.start(19), self.end(22)), "comment": ""}]
        child = self.talk(self.propose(), answer("P002", "remove"), answer("P077", "remove"))
        self.assertIn("La pausa P077 no existe en esta versión.", child["rejected"])
        self.assertTrue(any("P002 se conserva. Coincide con la zona" in text for text in child["rejected"]))

    def test_an_answer_without_pauses_is_asked_again(self):
        parent = self.propose()
        bad = {"reply": "Hecho", "changes": [], "read": []}
        good = {**bad, "pauses": [answer("P001", "keep")]}
        child = self.send(bad, good, parent=parent, target="all")
        self.assertEqual((self.ask.call_count, child["pause_changes"][0]["id"]), (2, "P001"))

    def test_content_and_pauses_change_together_and_only_content_is_reviewed(self):
        parent = self.propose([item(50, 52)])
        change = {"replaces": [1], "reason": "Se recupera.", "cuts": [item(50, 51)]}
        child = self.talk(parent, answer("P004", "keep"), changes=[change])
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual((child["status"], len(child["changes"]), len(child["pause_changes"])), ("approved", 1, 1))
        self.assertNotIn(str(self.measured["pauses"][0]["cut"]["remove"][1]), self.prompt(1).split("issues vacío.")[0])

    def test_the_editor_adjustments_are_decisions_the_model_cannot_touch(self):
        parent = self.propose([item(3, 5, "Conservado"), item(14, 16, "Movido"), item(50, 52, "Libre")])
        doc = draft_edits.new("d")
        doc = draft_edits.with_keep(doc, "w3-5", True)
        doc = draft_edits.with_range(doc, "w14-16", None, self.end(17))
        doc = draft_edits.with_keep(doc, "p10-11", True)
        changes = [{"replaces": [n], "reason": "x", "cuts": []} for n in (1, 2, 3)]
        reply = {"reply": "Hecho", "changes": changes, "read": [], "pauses": [answer("P001", "remove"), answer("P002", "remove")]}
        child = self.send(reply, reply, reply, APPROVED, parent=parent, target="all", edits=doc)
        rows = self.context()["recortes"]
        self.assertEqual([(r["editable"], r.get("decision_del_editor")) for r in rows],
                         [(False, "conservado"), (False, "ajustado"), (True, None)])
        self.assertEqual(rows[1]["segundos"][1], self.end(17))
        self.assertIn("Contenido que el editor quiso conservar", [p["tipo"] for p in self.context()["protegido"]])
        pause = next(p for p in self.context()["pausas"] if p["id"] == "P001")
        self.assertEqual((pause["editable"], pause["decision_del_editor"]), (False, True))
        self.assertEqual([i["title"] for i in child["result"]["items"]], ["Conservado", "Movido"])
        self.assertEqual(sum("decisión del editor" in text for text in child["rejected"]), 3)
        self.assertEqual((child["edits"], child["status"]), (doc["edits"], "approved"))
        # El montaje guardado incluye los ajustes, y al abrirlo con otros se recalcula sin perder la comprobación.
        self.assertEqual(self.inspect(child).intervals, child["intervals"])
        self.assertTrue(self.piece(self.inspect(child, {}), "w3-5")["enabled"])
        audited = self.prompt(self.ask.call_count - 1)
        self.assertIn("voz004", audited)

    def test_a_question_on_an_adjusted_draft_keeps_the_saved_montage_verifiable(self):
        parent = self.propose([item(50, 52)])
        child = self.talk(parent, text="Porque se repite.", edits={"w50-52": {"keep": True}})
        self.assertEqual(child["document"], parent["document"])
        self.assertEqual(self.inspect(child).intervals, parent["intervals"])
        self.assertFalse(self.piece(self.inspect(child, {"w50-52": {"keep": True}}), "w50-52")["enabled"])

    def test_an_adjusted_draft_from_before_keeps_its_rules_and_its_montage(self):
        edits = {"p10-11": {"t_fin": self.end(24)}, "w14-16": {"keep": True}}
        with patch.object(edit, "_REST", 0):  # Antes un corte no avanzaba en el silencio.
            parent = self.archive.update(self.propose([item(14, 16)]), resolver=podcast.BLOCKS)
        child = self.send(APPROVED, parent=parent, recheck=True, edits=edits)
        self.assertEqual((child["resolver"], child["intervals"][0][1]), (podcast.BLOCKS, self.end(24)))
        self.assertEqual(self.inspect(child).intervals, child["intervals"])
        self.assertRaisesRegex(ValueError, "no coincide", self.inspect, {**child, "resolver": podcast.RESOLVER})

    def test_reviewing_an_adjusted_draft_reads_the_adjusted_montage(self):
        parent = self.propose([item(14, 16), item(50, 52)])
        child = self.send(APPROVED, parent=parent, recheck=True, edits={"w14-16": {"keep": True}})
        self.assertIn("voz015", self.prompt())
        self.assertNotIn("voz051", self.prompt())
        self.assertEqual((child["status"], child["edits"]), ("approved", {"w14-16": {"keep": True}}))
        again = self.send(APPROVED, parent=child, recheck=True)
        self.assertEqual((again["document"], again["edits"]), (child["document"], child["edits"]))


class LaterEditsTests(RequestTests):
    """La persona corta y protege después de recibir el borrador. Lo suyo manda y el borrador se calcula encima."""

    def setUp(self):
        super().setUp()
        self.draft = self.propose([item(3, 6), item(8, 13), item(25, 27)])
        for first, last in ((5, 7), (25, 27), (50, 52)):
            trims.add_cut(self.cuts, self.start(first), self.end(last))
        self.zones = [self.zone(self.start(10), self.end(11))]
        self.now = podcast.basis("d", self.timeline, self.cuts, {})
        self.known = {"bases": frozenset({self.draft["basis"]})}

    def test_the_draft_is_laid_over_the_new_cuts_and_zones(self):
        report = self.inspect(self.draft, basis=self.now)
        self.assertEqual((report.problems[0]["code"], report.affected), ("zone", {2}))
        rows = sorted((c["t_ini"], c["t_fin"], c["origin"]) for c in report.document["cuts"] if c["enabled"])
        self.assertEqual(rows, [(self.start(3), self.start(5), "ai"), (self.start(5), self.end(7), "user"),
                                (self.start(25), self.end(27), "user"), (29.0, 31.45, "ai"),
                                (self.start(50), self.end(52), "user")])
        self.assertTrue(podcast.can_apply(self.draft, report))

    def test_the_saved_montage_is_only_checked_on_its_own_base(self):
        damaged = {**self.draft, "document": {**self.draft["document"], "cuts": []}}
        self.assertIsNotNone(self.inspect(damaged, basis=self.now).document)
        for basis in (None, self.draft["basis"]):
            self.assertRaisesRegex(ValueError, "no coincide", self.inspect, damaged, basis=basis)

    def test_a_review_or_a_correction_starts_from_what_there_is_now(self):
        expected = self.inspect(self.draft, basis=self.now).intervals
        checked = self.send(APPROVED, parent=self.draft, recheck=True, **self.known)
        self.assertEqual((checked["status"], checked["basis"], checked["intervals"]), ("approved", self.now, expected))
        for word in ("voz006", "voz026", "voz051"):
            self.assertNotIn(word, self.prompt())
        asked = self.talk(self.draft, text="Porque se repite.", **self.known)
        self.assertEqual((asked["basis"], asked["intervals"]), (self.now, expected))
        shorter = {"replaces": [2], "reason": "Respeta la zona.", "cuts": [item(8, 9)]}
        fixed = self.talk(self.draft, changes=[shorter], **self.known)
        self.assertEqual((fixed["status"], fixed["rejected"]), ("approved", []))
        self.assertIn([self.end(7), self.end(9) + 0.02], fixed["intervals"])  # Pegado al corte a mano, sin resto.
        for draft in (checked, asked, fixed):
            self.assertEqual(self.inspect(draft, basis=self.now).intervals, draft["intervals"])

    def test_after_a_question_the_next_review_still_reads_the_new_splices(self):
        self.zones = []  # Un conflicto con ella ensancharía el tramo que se revisa.
        splice = f",{self.start(50)},{self.end(52)}]"
        asked = self.talk(self.draft, text="Porque se repite.", **self.known)
        shorter = {"replaces": [1], "reason": "Basta con eso.", "cuts": [item(3, 3)]}
        fixed = self.talk(self.talk(asked, text="Sí."), changes=[shorter])
        self.assertIn(splice, self.prompt(self.ask.call_count - 1))
        self.assertEqual((fixed["status"], "unread" in fixed), ("approved", False))
        partial = self.archive.update(self.draft, status="failed", regions=[[0, 30]], goals=[])
        asked = self.talk(partial, text="Porque se repite.", **self.known)
        checked = self.send(APPROVED, parent=asked, recheck=True)
        self.assertIn(splice, self.prompt())
        self.assertEqual((checked["status"], {"regions", "unread"} & checked.keys()), ("approved", set()))


class MeasuredAudioTests(Episode):
    def test_a_real_measurement_fits_every_step(self):
        import numpy as np
        import soundfile as sf

        rate, root = 16000, Path(self.enterContext(TemporaryDirectory()))
        rng = np.random.default_rng(3)
        audio = rng.normal(0, 1e-4, int(self.total * rate)).astype("float32")
        for a, b in self.times:
            audio[int(a * rate):int(b * rate)] += rng.normal(0, 0.1, int(b * rate) - int(a * rate)).astype("float32")
        sf.write(root / "audio.flac", audio, rate)
        self.measured = pause_analysis.measure(self.master, {"A": root / "audio.flac"})
        names = [p["id"] for p in self.measured["pauses"]]
        self.assertEqual([p["after"] for p in self.measured["pauses"]][:4], list(self.LONG))
        report = self.plan([item(8, 10)], [answer(name, "remove") for name in names])
        self.assertEqual({r["action"] for r in report.pauses}, {"remove"})
        self.assertEqual((report.problems, report.document["pauses"]["kept"]), ([], []))
        words = [w for w in cep.words(self.master) if int(w["word_id"]) not in (8, 9, 10)]
        for a, b in report.intervals:
            self.assertFalse(any(w["t_ini"] < b and a < w["t_fin"] for w in words), (a, b))
        json.dumps({"pauses": self.measured, "document": report.document}, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
