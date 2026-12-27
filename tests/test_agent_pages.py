"""Las líneas, las referencias y las páginas que lee un agente."""

import random
import unittest
from types import SimpleNamespace

import agent_pages as pages
import premiere_json as cep


def words(*turns, step=0.5):
    """Palabras seguidas: («A», 30) son treinta de Ana."""
    rows, n = [], 0
    for voice, count in turns:
        for _ in range(count):
            n += 1
            rows.append({"word_id": f"i{n}", "text": f" p{n} ", "t_ini": round(n * step, 3), "t_fin": round(n * step + 0.4, 3),
                         "track_id": voice, "speaker_id": voice})
    return rows


def cut(a, b, enabled=True, **fields):
    return {"t_ini": a, "t_fin": b, "enabled": enabled, **fields}


class Case(unittest.TestCase):
    def setUp(self):
        self.words = words(("A", 30), ("B", 10), ("A", 20))
        self.index = cep.WordIndex(self.words)

    def program(self, *cuts):
        return pages.Program(self.words, self.index, cuts, 32.0)


class LineTests(Case):
    def test_every_word_once_by_voice_and_25_at_most(self):
        rows = pages.lines(self.words, voices={"A": "Ana"})
        self.assertEqual([(r.first, r.last) for r in rows], [(1, 25), (26, 30), (31, 40), (41, 60)])
        self.assertEqual(rows[1].text, "26 · 00:13 · Ana: p26 p27 p28 p29 p30")
        self.assertIn(" · B: ", rows[2].text)
        numbered = pages.lines(self.words, numbered=True)
        self.assertEqual([int(part.partition(":")[0]) for r in numbered for part in r.text.partition(": ")[2].split()],
                         list(range(1, 61)))

    def test_a_cut_only_changes_the_lines_it_touches(self):
        whole = {r.key: r for r in pages.lines(self.words)}
        rows = pages.lines(self.words, self.program(cut(4.9, 6.9)).kept, {14: "‖w10-13‖"})
        self.assertEqual([r.first for r in rows if r.key not in whole], [1])
        self.assertIn("p9 ‖w10-13‖ p14", rows[0].text)
        # Lo que va tras la última palabra se ve en la última línea.
        rows = pages.lines(self.words, None, {61: "‖w1-2‖"})
        self.assertTrue(rows[-1].text.endswith("p60 ‖w1-2‖"))

    def test_a_line_without_words_disappears(self):
        rows = pages.lines(self.words, [not 31 <= n <= 40 for n in range(1, 61)])
        self.assertEqual([(r.first, r.last) for r in rows], [(1, 25), (26, 30), (41, 60)])


class PageTests(Case):
    def test_pages_join_into_the_whole_whatever_the_size(self):
        rows, chance = pages.lines(self.words), random.Random(4)
        for _ in range(50):
            limit, cursor, seen = chance.randint(1, 900), None, []
            while True:
                page, cursor = pages.paginate(rows, limit, cursor)
                self.assertTrue(page)
                self.assertTrue(len(page) == 1 or sum(r.size for r in page) <= limit)
                seen += page
                if cursor is None:
                    break
            self.assertEqual(seen, rows)

    def test_what_is_read_between_two_pages_does_not_move_the_cursor(self):
        rows, read = pages.lines(self.words), set()

        def unread(row):
            return row.key not in read

        page, cursor = pages.paginate(rows, 1, shown=unread)
        read.update(row.key for row in page)
        page, cursor = pages.paginate(rows, 1, cursor, shown=unread)
        self.assertEqual((page[0].first, cursor), (26, "31"))
        # Con otros cortes, la palabra del cursor sigue en su sitio aunque su línea empiece antes o después.
        rows = pages.lines(self.words, [n not in range(29, 33) for n in range(1, 61)])
        self.assertEqual(pages.paginate(rows, 1, "31")[0][0].first, 33)

    def test_rows_have_a_most_and_a_lost_cursor_is_said(self):
        rows = [pages.Row(f"P{n:03d}", {"ref": n}, {}) for n in range(90)]
        page, cursor = pages.paginate(rows, 10**6, most=40)
        self.assertEqual((len(page), cursor), (40, "P040"))
        self.assertEqual(len(pages.paginate(rows, 10**6, "P080", most=40)[0]), 10)
        for bad in ("P999", "7"):
            with self.assertRaisesRegex(ValueError, "cursor"):
                pages.paginate(rows, 100, bad)
        self.assertEqual(pages.paginate([], 100), ([], None))


class ProgramTests(Case):
    def test_names_come_from_what_is_removed(self):
        program = self.program(cut(4.9, 6.9), cut(20.42, 20.48), cut(10, 12, enabled=False))
        self.assertEqual(program.name(4.9, 6.9, "k"), ("w10-13", 10, 13))
        self.assertEqual(program.name(20.42, 20.48, "k"), ("k", 41, 40))
        self.assertEqual(program.seconds, 29.94)
        self.assertEqual(program.numbers, [n for n in range(1, 61) if not 10 <= n <= 13])

    def test_content_is_what_is_said_and_not_the_seconds(self):
        one = self.program(cut(4.9, 6.9))
        self.assertEqual(one.content, self.program(cut(4.95, 6.95)).content)
        self.assertNotEqual(one.content, self.program(cut(4.9, 7.45)).content)
        # Acortar una pausa no cambia lo que se dice.
        self.assertEqual(one.content, self.program(cut(4.9, 6.9), cut(15.41, 15.49, pause={"id": "P001"})).content)

    def test_a_judgement_depends_on_twelve_words_each_side(self):
        one = self.program(cut(9.9, 11.9))
        base = one.base(20, 23)
        self.assertEqual(self.program(cut(9.9, 11.9), cut(2.9, 3.4)).base(20, 23), base, "Lejos, sigue valiendo.")
        self.assertNotEqual(self.program(cut(9.9, 11.9), cut(8.9, 9.4)).base(20, 23), base, "Al lado, ya no.")
        self.assertNotEqual(one.base(20, 24), base)

    def test_places(self):
        program = self.program(cut(4.9, 6.9))
        self.assertEqual(program.inside(5, 6.6), (10, 13))
        self.assertEqual(program.inside(5.41, 5.49), (10, 11))
        self.assertEqual(program.around(4.9, 6.9), (9, 14))
        self.assertEqual(program.around(0, 40), (1, 60))
        self.assertEqual(program.marks([("w10-13", 13)], [(14, "[P001 2,0 s]")]), {14: "[P001 2,0 s] ‖w10-13‖"})


class ReferenceTests(Case):
    def test_references_are_stable_and_speak_of_what_they_point_at(self):
        self.assertEqual(pages.ref("corte", 200, 267), "w200-267")
        one = pages.ref("aviso", "Falta la pregunta.", (199, 268))
        self.assertRegex(one, r"^aviso:[0-9a-f]{6}$")
        self.assertEqual(one, pages.ref("aviso", "Falta la pregunta.", (199, 268)))
        self.assertNotEqual(one, pages.ref("aviso", "Falta la pregunta.", (199, 269)))
        self.assertEqual(pages.inside(pages.ACTIONS, "acortar"), "tighten")
        self.assertEqual((pages.clock(63.9), pages.clock(7265), pages.length(2.84)), ("01:03", "2:01:05", "2,8"))

    def test_brief(self):
        self.assertEqual(pages.brief(self.words, 3, 5), "p3 p4 p5")
        text = pages.brief(self.words, 1, 60, 2)
        self.assertEqual(text, "p1 p2 … p59 p60")


class CameraTests(Case):
    def test_how_much_of_who_speaks_is_seen(self):
        shots = [SimpleNamespace(t_ini=0, t_fin=10, camera=0), SimpleNamespace(t_ini=10, t_fin=20, camera=1)]
        activity = {"A": [(0, 15)], "B": [(15, 20)], "C": [(0, 20)]}
        self.assertEqual(pages.visible(activity, shots, [["A"], ["B"]], []), 0.75)
        self.assertEqual(pages.visible(activity, shots, [["A"], ["B"]], [(10, 15)]), 1.0, "Lo cortado no cuenta.")
        self.assertIsNone(pages.visible(activity, [], [["A"], ["B"]], []))
        self.assertIsNone(pages.visible({}, shots, [["A"], ["B"]], []))


class MaterialTests(Case):
    def test_the_blind_reader_never_sees_where_the_cuts_are(self):
        program = self.program(cut(4.9, 6.9))
        found = pages.material("programa", self.words, program.kept, voices={"A": "Ana", "B": "Bruno", "C": "Nadie"},
                               seconds=program.seconds, now=pages.shortened(program.spans))
        self.assertEqual(found["numbers"][8:11], [9, 14, 15])
        self.assertIn("9:p9 10:p14 11:p15", found["text"])
        self.assertEqual(found["voices"], {"A": "Ana", "B": "Bruno"})
        clocks = [float(t) for t in __import__("re").findall(r"\[([\d.]+)s", found["text"])]
        self.assertEqual(clocks, sorted(clocks))
        self.assertNotIn("‖", found["text"])

    def test_pauses_bring_what_surrounds_them(self):
        program = self.program(cut(4.9, 6.9))
        row, = pages.material("pausas", self.words, program.kept, pace="balanced", long=1.7, pauses=[
            {"id": "P001", "seconds": 2.0, "between": (9, 14)}])["pauses"]
        self.assertTrue(row["before"].endswith("p8 p9") and row["after"].startswith("p14 p15"))
        self.assertNotIn("between", row)

    def test_the_clock_of_the_program(self):
        now = pages.shortened([(10, 20), (30, 35)])
        self.assertEqual([now(t) for t in (5, 10, 15, 20, 25, 32, 40)], [5, 10, 10, 10, 15, 20, 25])

    def test_shorts_with_the_same_material(self):
        self.assertEqual(pages.repeated([[(0, 10)], [(9.6, 20)], [(30, 40), (0, 1)]]), [[2], [], [0]])


if __name__ == "__main__":
    unittest.main()
