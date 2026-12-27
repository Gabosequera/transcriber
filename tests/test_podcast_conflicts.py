"""Validación de los recortes de Podcast sobre conversaciones sintéticas, sin consultas."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from test_timeline_ai import make_store

import codex_editor as edit
import editorial_trims as trims
import premiere_json as cep


def item(first, last, title):
    return {"title": title, "first": first, "last": last, "reason": "Repetición"}


def episode(*, stretched=False):
    """Voces que se pisan de verdad entre 881 y 907, o una sola palabra mal alineada de 17 s."""
    tracks = {"A": {"words": []}, "B": {"words": []}}
    for i in range(1, 1100):
        if i < 875:
            a, b = i / 2, i / 2 + 0.25
        elif i <= 880:
            a = 503.954 + (i - 875) * 0.03
            b = a + 0.025
        elif i <= 907:
            a = 504.134 + (i - 881) * 0.64
            b = a + 0.7 if i < 907 else 521.441
            if stretched:
                b = 521.2 if i == 881 else a + 0.3
        elif i <= 909:
            a, b = (521.5, 522) if i == 908 else (522.1, 522.901)
        else:
            a, b = i - 380, i - 379.6
        tid = "AB"[i % 2]
        if stretched and 875 <= i <= 909:
            tid = "B" if i <= 881 else "A"
        tracks[tid]["words"].append({
            "t_ini": round(a, 3), "t_fin": round(b, 3), "track_id": tid,
            "word_id": str(i), "text": f"palabra{i}",
        })
    fingerprint = {"size": 12, "hash_muestreado": "h", "inventario_sha256": "i"}
    store = make_store({
        "media": {"path": "ensayo.wav", "duration": 3600, "fingerprint": fingerprint},
        "conversation": {"utterances": []}, "tracks": tracks,
    })
    items = [item(i, i, f"Inicio {i}") for i in range(10, 60, 10)]
    items += [item(875, 881, "Prueba de micro"), item(907, 909, "Segunda toma")]
    items += [item(i, i, f"Cierre {i}") for i in range(960, 1016)]
    return store, trims.new_document(fingerprint, 3600), {"summary": "Pasada completa", "items": items}


class MisalignedWordTests(unittest.TestCase):
    """El caso real. MMS alargó una palabra corta sobre el silencio de su micro."""

    def setUp(self):
        self.store, self.cuts, self.result = episode(stretched=True)
        self.source = cep.words(self.store.master)

    def plan(self, source, target=2700, **rules):
        options = {"editorial_pass": "General", "target_seconds": target}
        return edit.podcast_plan(self.store.master, self.cuts, options, source, [], self.result["items"], **rules)

    def test_one_long_word_neither_joins_other_voices_nor_removes_them(self):
        aligned = [{**w, "t_fin": w.get("aligned_end", w["t_fin"])} for w in self.source]
        before = self.plan(aligned, blocks=True)
        self.assertEqual([p["numbers"] for p in before.notices if p["code"] == "overlap"], [[6, 7]])
        self.assertEqual(before.ranges[6], (503.954, 521.2))
        report = self.plan(self.source)
        self.assertEqual(report.problems, [])
        self.assertEqual(len(report.document["cuts"]), 63)
        # Termina donde empieza la primera palabra que se queda, no 16 s después.
        self.assertEqual(report.ranges[6], (503.874, self.source[881]["t_ini"]))
        removed = {w["text"] for w in self.source if any(
            a <= w["t_ini"] and w["t_fin"] <= b for a, b in report.ranges.values())}
        self.assertFalse(removed & {f"palabra{i}" for i in range(884, 907)})

    def test_misaligned_word_does_not_fake_a_duration_deficit(self):
        kept = 3600 - sum(b - a for a, b in self.plan(self.source).ranges.values())
        self.assertIsNotNone(self.plan(self.source, kept - 0.5).document)

    def test_bound_keeps_indices_normal_words_and_the_master(self):
        rows = [w for t in self.store.master["tracks"].values() for w in t["words"]]
        self.assertEqual([w["word_id"] for w in self.source],
                         [w["word_id"] for w in sorted(rows, key=lambda w: (w["t_ini"], w["t_fin"]))])
        bounded = [w for w in self.source if "aligned_end" in w]
        self.assertEqual([(w["word_id"], w["t_fin"], w["aligned_end"]) for w in bounded], [("881", 505.634, 521.2)])
        self.assertEqual(max(w["t_fin"] - w["t_ini"] for w in rows), 521.2 - 504.134)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.source = cep.words(self.store.master)
        self.options = {"editorial_pass": "General", "target_seconds": 2700}

    def check_plan(self, items, zones=()):
        original = deepcopy(self.cuts)
        report = edit.podcast_plan(self.store.master, self.cuts, self.options, self.source, zones, items)
        self.assertEqual(original, self.cuts)
        self.assertEqual(bool(report.document), not report.blocked)
        return report

    @staticmethod
    def codes(rows):
        return [(p["code"], p["numbers"]) for p in rows]

    def test_overlap_is_a_union_and_never_blocks_the_other_61(self):
        self.result["items"][6] = item(881, 909, "Segunda toma")
        report = self.check_plan(self.result["items"])
        self.assertEqual(report.problems, [])
        self.assertEqual(self.codes(report.notices), [("overlap", [6, 7])])
        self.assertEqual(len(report.document["cuts"]), 62)
        joined = next(c for c in report.document["cuts"] if c["t_ini"] == 503.874)
        self.assertEqual(joined["t_fin"], 522.981)
        self.assertEqual(joined["title"], "Prueba de micro + Segunda toma")
        self.assertEqual(len(cep.podcast(self.store.master, report.document, 2700)["cuts"]), 62)

    def test_a_long_chain_of_voices_only_loses_what_was_pointed_at(self):
        report = self.check_plan([item(890, 895, "Desvío")])
        kept = self.source[888]["t_fin"], self.source[895]["t_ini"]
        self.assertEqual(report.intervals, [[round(t, 3) for t in kept]])

    def test_nested_and_chained_cuts_remove_shared_time_once(self):
        items = [item(10, 100, "Largo"), item(11, 15, "Primero"), item(80, 104, "Segundo"), item(200, 201, "Aparte")]
        report = self.check_plan(items)
        self.assertEqual(self.codes(report.notices), [("overlap", [1, 2, 3])])
        self.assertEqual(report.intervals, [[5.0, 52.33], [100.0, 100.83]])

    def test_an_unusable_cut_is_set_aside_with_its_reason(self):
        trims.add_cut(self.cuts, 5, 6, enabled=False)
        zones = [{"state": "accepted", "label": "Introducción", "ranges": [{"t_ini": 30, "t_fin": 31}]}]
        items = [item(10, 14, "Rechazado antes"), item(60, 63, "Zona"), item(False, 6, "Roto"),
                 item(2000, 2001, "Fuera"), "texto", item(300, 305, "Bueno")]
        report = self.check_plan(items, zones)
        self.assertEqual(self.codes(report.problems), [
            ("fixed", [1]), ("zone", [2]), ("indices", [3]), ("indices", [4]), ("indices", [5])])
        self.assertIn("Introducción", report.problems[1]["note"])
        self.assertEqual((report.problems[1]["start"], report.problems[1]["end"]), report.ranges[2])
        self.assertIsNone(report.problems[2]["start"])
        self.assertEqual([c["title"] for c in report.document["cuts"] if c["enabled"]], ["Bueno"])

    def test_previous_cut_is_subtracted_without_touching_it(self):
        fixed = trims.add_cut(self.cuts, 10, 12, accepted=True)
        report = self.check_plan([item(16, 30, "Alrededor"), item(21, 22, "Dentro")])
        self.assertEqual(self.codes(report.notices), [("overlap", [1, 2]), ("covered", [1, 2])])
        self.assertEqual(report.intervals, [[8.0, 10.0], [12.0, 15.33]])
        self.assertIn(fixed, report.document["cuts"])
        inside = self.check_plan([item(21, 22, "Dentro")])
        self.assertEqual((inside.problems, inside.intervals), ([], []))
        self.assertEqual(inside.document["cuts"], [fixed])

    def test_missing_texts_and_submillisecond_rounding_are_not_editorial_problems(self):
        self.source[9].update(t_ini=5.0004, t_fin=5.2494)
        zones = [{"state": "accepted", "ranges": [{"t_ini": 4, "t_fin": 5.0003}]}]
        report = self.check_plan([{"first": 10, "last": 10, "title": "", "reason": None}], zones)
        self.assertEqual(report.problems, [])
        self.assertEqual({p["code"] for p in report.notices}, {"title", "reason"})
        cut, = report.document["cuts"]
        self.assertEqual((cut["title"], cut["reason"]), ("Recorte 1", "Sin motivo guardado"))
        long = self.check_plan([{**item(10, 10, "T" * 400), "reason": "R" * 7000}]).document["cuts"][0]
        self.assertEqual((len(long["title"]), len(long["reason"])), (300, 6000))

    def test_only_global_limits_stop_the_plan(self):
        self.options["target_seconds"] = 3599
        report = self.check_plan([item(10, 20, "Uno"), item(80, 90, "Dos")])
        self.assertEqual(self.codes(report.problems), [("duration", [])])
        self.assertIsNone(report.document)
        self.assertIn("recuperar 9.5 s", report.problems[0]["note"])
        self.options["target_seconds"] = 0
        self.assertEqual(self.codes(self.check_plan([]).problems), [("target", [])])
        self.assertEqual(self.codes(self.check_plan(None).problems), [("format", [])])

    def test_last_word_beyond_the_document_is_clipped_to_its_end(self):
        self.cuts["duration"] = 3599.8
        self.source[-1].update(t_ini=3599.5, t_fin=3599.95)
        report = self.check_plan([item(len(self.source), len(self.source), "Final")])
        self.assertEqual(report.intervals, [[3599.42, 3599.8]])
        self.source[-1].update(t_ini=3601, t_fin=3602)
        self.assertEqual(self.codes(self.check_plan([item(len(self.source), len(self.source), "Final")]).problems),
                         [("bounds", [1])])


class TwoVoicesTests(unittest.TestCase):
    """Dos micros. Cada palabra es (micro, inicio, final) y su texto es su número."""

    def plan(self, rows, *items, target=5, zones=(), laughs=(), rest=0, **kwargs):
        # Lo que avanza un corte en el silencio tiene su propia prueba.
        self.enterContext(patch.object(edit, "_REST", rest))
        tracks = {tid: {"words": [], "laughter": []} for tid in "AB"}
        for i, (tid, a, b) in enumerate(rows, 1):
            tracks[tid]["words"].append({"t_ini": a, "t_fin": b, "track_id": tid, "word_id": str(i), "text": str(i)})
        tracks["A"]["laughter"] = [{"t_ini": a, "t_fin": b} for a, b in laughs]
        fingerprint = {"size": 1, "hash_muestreado": "h", "inventario_sha256": "i"}
        master = {"media": {"path": "ensayo.wav", "duration": 20, "fingerprint": fingerprint},
                  "conversation": {"utterances": []}, "tracks": tracks}
        self.source = cep.words(master)
        zones = [{"state": "accepted", "ranges": [{"t_ini": a, "t_fin": b}]} for a, b in zones]
        return edit.podcast_plan(master, trims.new_document(fingerprint, 20), {"editorial_pass": "Ritmo",
                                 "target_seconds": target}, self.source, zones, [item(a, b, "x") for a, b in items], **kwargs)

    TALK = (("A", 1, 1.5), ("A", 1.5, 2), ("B", 1.8, 2.4), ("B", 2.5, 3), ("A", 2.8, 3.4), ("A", 3.5, 4))

    def test_an_edge_gives_way_to_the_voice_that_stays(self):
        self.assertEqual(self.plan(self.TALK, (3, 4)).intervals, [[2, 2.8]])
        self.assertEqual(self.plan(self.TALK, (3, 4), blocks=True).intervals, [[1.5, 3.4]])
        report = self.plan((("A", 1, 1.7), ("B", 1.4, 1.8), ("B", 1.9, 3)), (2, 3))
        self.assertEqual((report.problems, report.intervals), ([], [[1.7, 3]]))
        self.assertEqual([(p["code"], p["note"]) for p in report.notices], [
            ("voices", "Se sigue oyendo «2», porque suena a la vez que «1», que se queda.")])
        (kept, _), = edit.projection("Podcast", report.document, self.source)
        self.assertEqual("".join(text for _, text in kept["turns"]), " 1 2")  # Quien revisa lee lo que se oye.

    def test_a_cut_that_would_not_be_heard_is_set_aside_until_someone_decides(self):
        rows = (("A", 1, 1.7), ("B", 1.2, 1.8), ("A", 1.7, 2.2))
        report = self.plan(rows, (2, 2))
        self.assertEqual((report.intervals, [(p["code"], p["note"]) for p in report.problems]), ([], [
            ("voices", "Al quitarlo se perdería «1 3», que suena a la vez y se queda.")]))
        self.assertEqual([(p["t_ini"], p["t_fin"], p["enabled"]) for p in report.pieces], [(1.2, 1.8, False)])
        self.assertEqual(self.plan(rows, (2, 2), edits={"w2-2": {"t_ini": 1.6}}).intervals, [[1.6, 1.8]])
        self.assertEqual(self.plan(rows, (2, 2), edits={"w2-2": {"keep": False}}).intervals, [[1.2, 1.8]])
        self.assertEqual(self.plan(rows, (1, 3)).intervals, [[1, 2.2]])
        # También si queda libre algo, pero menos de la mitad de lo que se pedía quitar.
        for end, codes in ((1.48, ["voices"]), (1.25, [])):
            with self.subTest(end=end):
                report = self.plan((("A", 0.9, end), ("B", 1, 1.6)), (2, 2))
                self.assertEqual([p["code"] for p in report.problems], codes)
                self.assertEqual(report.intervals, [] if codes else [[end, 1.6]])

    def test_moving_one_edge_leaves_the_other_where_it_was(self):
        # En una, la palabra 2 está estirada sobre las que siguen. En la otra, la 1 y la 2 empiezan a la vez.
        stretched = (("A", 1, 1.5), ("A", 1.5, 3.2), ("B", 2.5, 2.7), ("B", 2.7, 3))
        together = (("B", 1, 1.3), ("A", 1, 2), ("A", 2.1, 3))
        for rows, pair, edge, expected in ((stretched, (1, 2), {}, [1, 2.5]), (stretched, (1, 2), {"t_ini": 1.1}, [1.1, 2.5]),
                                           (stretched, (1, 2), {"t_ini": 0.9}, [0.9, 2.5]), (together, (2, 3), {}, [1.3, 3]),
                                           (together, (2, 3), {"t_fin": 2.9}, [1.3, 2.9])):
            with self.subTest(pair=pair, edge=edge):
                report = self.plan(rows, pair, edits={f"w{pair[0]}-{pair[1]}": edge})
                self.assertEqual((report.intervals, report.problems), ([expected], []))

    def test_a_neighbour_counts_on_what_a_moved_edge_really_removes(self):
        rows = (("A", 1, 1.5), ("B", 1.4, 2.2), ("A", 2, 3))
        for edge, start in (({}, 2.2), ({"t_fin": 2.2}, 2), ({"t_fin": 1.6}, 2.2)):
            with self.subTest(edge=edge):
                self.assertEqual(self.plan(rows, (1, 1), (3, 3), edits={"w1-1": edge}).ranges[2], (start, 3))
        self.assertEqual(self.plan(self.TALK, (2, 2), (3, 4), edits={"w2-2": {"t_ini": 1.4}}).ranges[2], (1.8, 2.8))
        self.assertEqual(self.plan(self.TALK, (2, 2), (3, 4), edits={"w2-2": {"t_fin": 1.6}}).ranges[2], (2, 2.8))

    def test_neighbours_leave_no_voice_between_them_and_one_set_aside_is_heard(self):
        both = self.plan(self.TALK, (2, 2), (3, 4))
        self.assertEqual((both.intervals, both.problems, both.notices), ([[1.5, 2.8]], [], [{
            "code": "overlap", "note": "Se superponen y se aplican como un solo recorte.", "numbers": [1, 2],
            "start": 1.5, "end": 2.8}]))
        aside = self.plan(self.TALK, (2, 2), (3, 4), zones=[(2.6, 2.7)])
        self.assertEqual((aside.affected, aside.intervals), ({2}, [[1.5, 1.8]]))
        kept = self.plan(self.TALK, (2, 2), (3, 4), edits={"w2-2": {"keep": True}})
        self.assertEqual(kept.intervals, [[2, 2.8]])

    def test_what_the_user_kept_loses_no_word_to_an_overlapping_cut(self):
        rows = (("A", 1, 1.4), ("A", 1.5, 2.2), ("B", 1.6, 2), ("B", 2.3, 2.7), ("B", 2.8, 3.2))
        keep = {"w1-2": {"keep": True}}
        self.assertEqual(self.plan(rows, (1, 2), (2, 5), edits=keep).intervals, [[2.2, 3.2]])

    def test_a_long_word_that_may_lose_its_end_is_announced(self):
        for end, notes in ((2.3, ["Puede cortar el final de «1». Escucha este empalme."]), (1.75, [])):
            with self.subTest(end=end):
                report = self.plan((("A", 1, end), ("B", 1.7, 2.1), ("B", 2.2, 3)), (2, 3))
                self.assertEqual((report.intervals, report.problems), ([[min(end, 1.8), 3]], []))
                self.assertEqual([p["note"] for p in report.notices], notes)

    def test_an_end_that_the_user_kept_is_not_announced_as_lost(self):
        rows = (("A", 1, 1.4), ("A", 1.5, 2.7), ("A", 2.8, 3.2), ("A", 3.3, 3.7))
        for kept, other, cut, notes in (((1, 2), (2, 4), [[2.7, 3.7]], []),
                                        ((1, 3), (2, 3), [], ["Conservaste este contenido en otro recorte."])):
            with self.subTest(kept=kept):
                report = self.plan(rows, kept, other, edits={f"w{kept[0]}-{kept[1]}": {"keep": True}})
                self.assertEqual((report.intervals, [p["note"] for p in report.notices]), (cut, notes))

    def test_only_a_breath_between_neighbours_goes_with_them(self):
        rows = (("A", 1, 1.4), ("A", 1.5, 2), ("A", 2.6, 3), ("A", 3.1, 3.5), ("A", 4.6, 5), ("A", 5.1, 5.5))

        def join(*items, **kwargs):
            return [list(pair) for pair in trims.merge_intervals(self.plan(rows, *items, **kwargs).intervals)]

        self.assertEqual(join((1, 2), (3, 4)), [[1, 3.5]])
        apart = [[1, 2], [2.6, 3.5]]
        self.assertEqual(join((1, 2), (3, 4), blocks=True), apart)
        self.assertEqual(join((1, 2), (3, 4), laughs=[(2.2, 2.4)]), apart)
        self.assertEqual(join((1, 2), (3, 4), zones=[(2.2, 2.4)]), apart)
        self.assertEqual(join((1, 2), (3, 4), target=20 - 2.1), apart)
        self.assertEqual(join((1, 1), (3, 4)), [[1, 1.4], [2.6, 3.5]])  # La palabra 2 se queda.
        self.assertEqual(join((3, 4), (5, 6)), [[2.6, 3.5], [4.6, 5.5]])  # Más largo que un respiro.

    def test_an_edge_moved_by_the_editor_stays_where_it_was_left(self):
        rows = (("A", 1, 1.4), ("A", 1.5, 2), ("A", 2.6, 3), ("A", 3.1, 3.5))
        for key, move, expected in (("w1-2", {"t_fin": 2.1}, [[1, 2.1], [2.6, 3.5]]),
                                    ("w3-4", {"t_ini": 2.5}, [[1, 2], [2.5, 3.5]]),
                                    ("w1-2", {"t_ini": 0.9}, [[0.9, 2.6], [2.6, 3.5]])):
            with self.subTest(key=key, move=move):
                self.assertEqual(self.plan(rows, (1, 2), (3, 4), edits={key: move}).intervals, expected)

    def test_a_cut_takes_the_tail_of_its_words_and_leaves_the_voices_that_stay(self):
        def cut(before, after, *, rows=(), rest=edit._REST, **kwargs):
            voices = sorted([("A", 1, before), ("A", 2, 2.4), ("A", after, 4), *rows], key=lambda row: row[1])
            return self.plan(voices, (2, 2), rest=rest, **kwargs).intervals

        self.assertEqual(cut(1.4, 3), [[1.92, 2.48]])
        self.assertEqual(cut(1.4, 3, rest=0), [[2, 2.4]])
        self.assertEqual(cut(1.4, 2.5), [[1.92, 2.42]])  # Deja libre la entrada de la palabra que se queda,
        self.assertEqual(cut(1.4, 2.45), [[1.92, 2.4]])
        self.assertEqual(cut(1.55, 3), [[1.95, 2.48]])  # y bastante más después de ella, que aún suena.
        self.assertEqual(cut(1.9, 3), [[2, 2.48]])
        self.assertEqual(cut(1.4, 3, rows=[("B", 2.47, 2.8)]), [[1.92, 2.4]])
        self.assertEqual(cut(1.4, 3, laughs=[(2.7, 2.9)]), [[1.92, 2.45]])
        self.assertEqual(cut(1.4, 3, zones=[(1.5, 1.97), (2.43, 2.9)]), [[1.97, 2.43]])
        self.assertEqual(cut(1.4, 3, edits={"w2-2": {"t_fin": 2.41}}), [[1.92, 2.41]])
        self.assertEqual(cut(1.4, 3, edits={"w2-2": {"t_ini": 1.99}}), [[1.99, 2.48]])
        self.assertEqual(cut(1.4, 3, target=20 - 0.5), [[2, 2.4]])  # Cumple el mínimo de duración.
        self.assertEqual(cut(1.4, 3, blocks=True), [[2, 2.4]])

    def test_words_between_two_milliseconds_do_not_stop_the_cut(self):
        """Otra sincronía las deja con seis decimales, y los bordes del corte se redondean a tres."""
        for start, end in ((1.9996, 2.4004), (2.0004, 2.3996)):
            with self.subTest(start=start):
                self.assertEqual(self.plan([("A", 1, 1.4), ("A", start, end), ("A", 3, 4)], (2, 2), rest=edit._REST).intervals,
                                 [[1.92, 2.48]])


if __name__ == "__main__":
    unittest.main()
