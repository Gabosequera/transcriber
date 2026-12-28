"""Las puertas del agente: qué cierra cada fase, qué admite reserva y qué cuenta como cita."""

import copy
import re
import unicodedata
import unittest
from pathlib import Path

import agent_gates as gates

W, NOTICE, REFUSED, FOUND, ODD = "w200-267", "aviso:3fa2c1", "rechazo:b81d07", "hallazgo:7c21e0", "plano:5d10aa"
BASE = {"judgements": {}, "spent": False, "exited": False}


def said(**verdicts):
    return {"judgements": {ref: {"verdict": v} for ref, v in verdicts.items()}}


def pause(**fields):
    return {"ref": "P014", "kind": "doubtful", "action": "keep", "left": 2.8, "covered": False, "answered": True,
            "factory": False, **fields}


def short(ref="short-001", **fields):
    return {"ref": ref, "person": False, "state": "accepted", "seconds": 41.2, "score": 88, "adjusted": False,
            "read": True, "repeats": [], **fields}


# Una fase bien terminada. Cada prueba estropea una sola cosa.
GOOD = {
    "cortes": {**BASE, "mode": "borrador", "status": "warning", "problems": [], "seconds": 4980.0, "minimum": 4200.0,
               "unread": [], "cuts": [W], "issues": [NOTICE], "rejected": [REFUSED],
               "analysis": {"current": True, "findings": [{"ref": FOUND, "severity": "grave"}]},
               **said(**{W: "bien", NOTICE: "rebatido", REFUSED: "rebatido", FOUND: "rebatido"})},
    "pausas": {**BASE, "long": 1.7, "pauses": [pause()], "rejected": [REFUSED],
               "analysis": {"current": True, "findings": [{"ref": FOUND, "met": False}]},
               **said(**{REFUSED: "rebatido", FOUND: "rebatido"})},
    "camaras": {**BASE, "assigned": True, "visible": 0.91, "odd": [ODD], **said(**{ODD: "rebatido"})},
    "shorts": {**BASE, "stale": False, "shortfall": "", "minimum": 1, "limits": [20, 75], "shorts": [short()],
               **said(**{"short-001": "bien"})},
    "exportar": {"files": {"episodio": {"faults": [], "same": True}}},
}
MILD = {"current": True, "findings": [{"ref": "hallazgo:000001", "severity": "leve"}]}
STALE = {"current": False, "findings": [{"ref": "hallazgo:000000", "severity": "grave", "met": False}]}
BROKEN = {"faults": ["Se ven dos cámaras a la vez en 0:12."], "same": True}

# (fase, código, lo que se estropea, referencias, admite reserva, grave)
CASES = [
    ("cortes", "sin_propuesta", {"mode": "nada", "status": "", "cuts": []}, [], False, True),
    ("cortes", "borrador", {"status": "draft"}, [], False, True),
    ("cortes", "problemas", {"problems": [W]}, [W], False, True),
    ("cortes", "minimo", {"seconds": 4199.0}, [], False, True),
    ("cortes", "sin_leer", {"unread": ["812-836", "900-912"]}, ["812-836", "900-912"], False, False),
    ("cortes", "sin_juicio", {"cuts": [W, "cut-9"], "issues": [NOTICE, "aviso:000001"]}, ["cut-9", "aviso:000001"],
     False, False),
    ("cortes", "analisis", {"analysis": None}, [], False, False),
    ("cortes", "analisis", {"analysis": STALE}, [], False, False),
    ("cortes", "juicio_malo", said(**{W: "mal", NOTICE: "rebatido", REFUSED: "rebatido", FOUND: "mal"}), [W, FOUND],
     True, True),
    ("cortes", "juicio_malo", {"analysis": MILD, **said(**{
        W: "bien", NOTICE: "rebatido", REFUSED: "rebatido", "hallazgo:000001": "mal"})}, ["hallazgo:000001"], True, True),
    ("pausas", "sin_respuesta", {"pauses": [pause(answered=False)]}, ["P014"], False, True),
    ("pausas", "larga", {"pauses": [pause(factory=True)]}, ["P014"], False, True),
    ("pausas", "larga", {"pauses": [pause(factory=True, kind="protected")]}, ["P014"], False, True),
    ("pausas", "analisis", {"analysis": STALE}, [], False, False),
    ("pausas", "sin_juicio", {"rejected": [REFUSED, "rechazo:000001"]}, ["rechazo:000001"], False, False),
    ("pausas", "juicio_malo", said(**{REFUSED: "mal", FOUND: "rebatido"}), [REFUSED], True, True),
    ("camaras", "sin_repartir", {"assigned": False, "visible": None, "odd": []}, [], False, True),
    ("camaras", "no_se_ve", {"visible": 0.84}, [], True, True),
    ("camaras", "sin_juicio", {"judgements": {}}, [ODD], False, False),
    ("camaras", "juicio_malo", said(**{ODD: "mal"}), [ODD], True, True),
    ("shorts", "caducado", {"stale": True}, [], False, True),
    ("shorts", "sin_decidir", {"shorts": [short(), short("short-002", state="proposed")]}, ["short-002"], False, True),
    ("shorts", "sin_leer", {"shorts": [short(read=False)]}, ["short-001"], False, False),
    ("shorts", "duracion", {"shorts": [short(seconds=75.1)]}, ["short-001"], False, True),
    ("shorts", "duracion", {"shorts": [short(seconds=19.9)]}, ["short-001"], False, True),
    ("shorts", "repite", {"shorts": [short(repeats=["short-007"])]}, ["short-001"], False, True),
    ("shorts", "nota", {"shorts": [short(score=69)]}, ["short-001"], True, True),
    ("shorts", "nota", {"shorts": [short(score=None)]}, ["short-001"], True, True),
    ("shorts", "pocos", {"minimum": 2}, [], True, True),
    ("shorts", "sin_juicio", {"judgements": {}}, ["short-001"], False, False),
    ("shorts", "juicio_malo", said(**{"short-001": "mal"}), ["short-001"], True, True),
    ("exportar", "archivo", {"files": {"episodio": GOOD["exportar"]["files"]["episodio"], "shorts": None}}, ["shorts"],
     False, True),
    ("exportar", "archivo", {"files": {}}, ["episodio"], False, True),
    ("exportar", "no_coincide", {"files": {"episodio": BROKEN}}, ["episodio"], False, True),
    ("exportar", "otro_contenido", {"files": {"episodio": {"faults": [], "same": False}}}, ["episodio"], False, True),
]


def facts(phase, **changed):
    return {**copy.deepcopy(GOOD[phase]), **changed}


def codes(phase, reserves=(), **changed):
    return [f.code for f in gates.check(phase, facts(phase, **changed), reserves)]


def reserve(*refs, reason="Hay que escuchar si se ríe."):
    return [{"ref": ref, "reason": reason} for ref in refs]


class GateTests(unittest.TestCase):
    def test_a_finished_phase_passes(self):
        for phase in GOOD:
            self.assertEqual(gates.check(phase, facts(phase)), [], phase)

    def test_every_fault_closes_its_gate_alone(self):
        self.assertEqual({code for _, code, *_ in CASES}, set(gates.RULES))
        for phase, code, changed, refs, waivable, grave in CASES:
            with self.subTest(phase=phase, code=code, changed=changed):
                fault, = gates.check(phase, facts(phase, **changed))
                self.assertEqual((fault.code, fault.refs, fault.waivable, fault.grave), (code, refs, waivable, grave))
                self.assertNotRegex(fault.message, r"[{}]")
                self.assertTrue(fault.message.endswith("."))

    def test_limits_themselves_are_fine(self):
        self.assertEqual(codes("cortes", seconds=4200.0), [])
        self.assertEqual(codes("cortes", status="approved"), [])
        self.assertEqual(codes("camaras", visible=0.85), [])
        self.assertEqual(codes("camaras", visible=None), [])
        self.assertEqual(codes("pausas", pauses=[pause(factory=True, left=1.7)]), [])
        self.assertEqual(codes("shorts", shorts=[short(seconds=20, score=70)]), [])
        self.assertEqual(codes("shorts", shorts=[short(seconds=75)]), [])

    def test_applied_cuts_do_not_need_a_live_draft(self):
        self.assertEqual(codes("cortes", mode="aplicado", status=""), [])
        self.assertEqual(codes("cortes", mode="aplicado", status="", seconds=10.0), ["minimo"])

    def test_what_does_not_apply_is_not_asked(self):
        self.assertEqual(codes("cortes", analysis=MILD), [])
        met = {"current": True, "findings": [{"ref": "hallazgo:000001", "met": True}]}
        self.assertEqual(codes("pausas", analysis=met), [])
        self.assertEqual(codes("pausas", pauses=[pause(covered=True, answered=False, factory=True)]), [])
        self.assertEqual(codes("pausas", pauses=[pause(kind="protected", left=1.0, answered=False, factory=True)]), [])
        self.assertEqual(codes("shorts", shorts=[short(score=40, adjusted=True)]), [])
        self.assertEqual(codes("shorts", minimum=9, shortfall="No hay más historias completas."), [])
        gone = [short(repeats=["short-002"]), short("short-002", state="disabled", read=False, seconds=5)]
        self.assertEqual(codes("shorts", shorts=gone), [])

    def test_the_shorts_of_the_person_count_but_are_not_checked(self):
        theirs = short("short-002", person=True, state="proposed", seconds=300, score=None, read=False,
                       repeats=["short-001"])
        self.assertEqual(codes("shorts", minimum=2, shorts=[short(), theirs]), [])
        self.assertEqual(codes("shorts", minimum=2, shorts=[short(), {**theirs, "state": "disabled"}]), ["pocos"])
        # Repetir lo de la persona sí es cosa del agente.
        self.assertEqual(codes("shorts", shorts=[short(repeats=["short-002"]), theirs]), ["repite"])

    def test_shorts_waiting_for_a_decision_are_not_missing(self):
        """Pedir otra búsqueda con doce propuestos sin mirar gastaría consultas para nada."""
        rows = [short(), short("short-002", state="proposed"), short("short-003", state="disabled")]
        self.assertEqual(codes("shorts", minimum=2, shorts=rows), ["sin_decidir"])
        self.assertEqual(codes("shorts", minimum=3, shorts=rows), ["sin_decidir", "pocos"])

    def test_a_verdict_of_the_wrong_kind_is_no_verdict(self):
        wrong = {"judgements": {**GOOD["cortes"]["judgements"], W: {"verdict": "rebatido"}, NOTICE: {"verdict": "bien"}}}
        fault, = gates.check("cortes", facts("cortes", **wrong))
        self.assertEqual((fault.code, fault.refs), ("sin_juicio", [W, NOTICE]))
        self.assertIn("1 corte y 1 aviso", fault.message)

    def test_reserves_wait_for_the_rounds_and_can_be_partial(self):
        bad = said(**{W: "mal", NOTICE: "mal", REFUSED: "rebatido", FOUND: "rebatido"})
        both = reserve(W, NOTICE)
        self.assertEqual(codes("cortes", both, **bad), ["juicio_malo"])
        for late in ({"spent": True}, {"exited": True}):
            self.assertEqual(codes("cortes", both, **bad, **late), [])
            fault, = gates.check("cortes", facts("cortes", **bad, **late), reserve(W))
            self.assertEqual((fault.code, fault.refs), ("juicio_malo", [NOTICE]))
            self.assertIn("1 aviso", fault.message)
            self.assertEqual(codes("cortes", reserve(W, NOTICE, reason="  "), **bad, **late), ["juicio_malo"])

    def test_a_fault_without_references_is_covered_by_its_code(self):
        for phase, code, changed in (("camaras", "no_se_ve", {"visible": 0.5}), ("shorts", "pocos", {"minimum": 5})):
            self.assertEqual(codes(phase, reserve(code), **changed), [code])
            self.assertEqual(codes(phase, reserve(code), **changed, spent=True), [])
            self.assertEqual(codes(phase, reserve("otra"), **changed, spent=True), [code])

    def test_nothing_covers_what_cannot_be_waived(self):
        for phase, code, changed, refs, waivable, _ in CASES:
            if waivable or code == "analisis":
                continue
            with self.subTest(phase=phase, code=code):
                late = {**changed, "spent": True, "exited": True}
                self.assertEqual(codes(phase, reserve(code, *refs), **late), [code])

    def test_an_old_analysis_is_only_waived_after_the_exit(self):
        for phase in ("cortes", "pausas"):
            self.assertEqual(codes(phase, reserve("analisis"), analysis=STALE, spent=True), ["analisis"])
            self.assertEqual(codes(phase, reserve("analisis"), analysis=STALE, exited=True), [])
            fault, = gates.check(phase, facts(phase, analysis=STALE, exited=True))
            self.assertTrue(fault.waivable)

    def test_several_faults_keep_the_order_of_the_table(self):
        self.assertEqual(codes("cortes", status="failed", problems=[W], unread=["1-9"], analysis=None, judgements={}),
                         ["borrador", "problemas", "sin_leer", "analisis", "sin_juicio"])


class QuoteTests(unittest.TestCase):
    words = [{"text": text, "track_id": track, "speaker_id": track} for text, track in (
        ("Yo", "A"), ("no", "A"), ("volví", "A"), ("sí", "B"), ("a", "A"), ("hablar", "A"), ("con", "A"), ("él,", "A"),
        ("claro", "B"), ("nunca.", "A"), ("¿Por", "B"), ("qué?", "B"))]

    def test_what_was_said_counts_without_case_or_punctuation(self):
        for text in ("a hablar con él", "«A HABLAR con él»", "hablar, con él… claro"):
            self.assertTrue(gates.quoted(text, self.words), text)

    def test_another_voice_in_the_middle_does_not_break_a_sentence(self):
        self.assertTrue(gates.quoted("yo no volví a hablar con él nunca", self.words))
        self.assertTrue(gates.quoted("sí claro por qué", self.words))

    def test_two_people_in_one_microphone_are_two_voices(self):
        room = [{**w, "track_id": "sala"} for w in self.words]
        self.assertTrue(gates.quoted("yo no volví a hablar con él nunca", room))
        self.assertTrue(gates.quoted("sí claro por qué", room))

    def test_accents_can_come_as_two_characters(self):
        apart = [{**w, "text": unicodedata.normalize("NFD", w["text"])} for w in self.words]
        for text, words in (("volvi\u0301 a hablar con", self.words), ("volví a hablar con", apart)):
            self.assertTrue(gates.quoted(text, words))

    def test_the_pieces_of_a_word_do_not_count_as_words(self):
        words = [{"text": t, "track_id": "A"} for t in ("en", "www.mi-web.com", "hay", "1.000.000", "euros")]
        for text in ("www.mi-web.com", "1.000.000 euros", "en - www.mi-web.com ... hay"):
            self.assertFalse(gates.quoted(text, words), text)
        self.assertTrue(gates.quoted("en www.mi-web.com hay 1.000.000", words))

    def test_what_nobody_said_is_rejected(self):
        for text in ("", "…", "con él nunca", "yo no quise hablar con él", "yo volví a hablar con él",
                     "él con hablar a", "a hablar con el", "no volví a habla"):
            self.assertFalse(gates.quoted(text, self.words), text)
        self.assertFalse(gates.quoted("a hablar con él", []))


class SkillTests(unittest.TestCase):
    text = (Path(gates.__file__).parent / "skills" / "orquestador" / "SKILL.md").read_text(encoding="utf-8")

    def test_header_and_size(self):
        head, _, body = self.text.partition("\n---\n")
        self.assertRegex(head, r"\A---\nname: orquestador\ndescription: .+\Z")
        self.assertLess(len(body), 17_000)  # Cabe en una página de lectura con lo que la acompaña.

    def test_it_says_that_the_person_rules_and_where_to_read_it(self):
        """Los analistas y quien propone no reciben la petición: solo el que dirige puede hacerla cumplir."""
        rule = next(line for line in self.text.splitlines() if "`peticion`" in line)
        for word in ("manda", "PIDE", "`estado`", "`pedir_propuesta`", "`pedir_shorts`", "antes de aprobar"):
            self.assertIn(word, rule)

    def test_it_only_names_tools_that_exist(self):
        from mcp_catalog import TOOLS
        words = {"numerada", "original", "programa", "episodio", "pausas", "transcripcion", "bien", "mal", "rebatido",
                 "cursor", "siguiente", "de_la_persona", "peticion", "ref"}
        named = set(re.findall(r"`([a-z_]+)`", self.text))
        self.assertEqual(named - words - set(TOOLS), set())


if __name__ == "__main__":
    unittest.main()
