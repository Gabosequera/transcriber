"""Los analistas con un modelo de mentira: qué leen, qué devuelven y qué pasa si uno falla."""

import json
import re
import threading
import unittest
from unittest import mock

import agent_critics as critics

EPISODE = {"text": "[0.0s voz_a] 1:Hoy 2:hablamos 3:del 4:faro. [2.0s voz_b] 5:Se 6:cerró 7:la 8:puerta.",
           "numbers": list(range(1, 9)), "voices": {"voz_a": "Voz 1", "voz_b": "Voz 2"}, "seconds": 7200.0}
# El programa lleva la numeración desde 1 y los originales aparte: faltan las palabras de 201 a 4312.
PROGRAM = {**EPISODE, "numbers": [198, 199, 200, 4313, 4314, 4315, 4316, 4317], "seconds": 4980.0}
BRIEFS = {"hilo": critics.THREAD, "sobra": critics.EXCESS, "imprescindible": critics.ESSENTIAL, "ciegas": critics.BLIND}
READERS = {"tema": "hilo", "digresion": "sobra", "imprescindible": "imprescindible", "confuso": "ciegas", None: "pausas"}


def reader(schema):
    """Qué analista pregunta, por lo que su esquema deja contestar."""
    kinds = schema["properties"]["findings"]["items"]["properties"].get("type", {"enum": [None]})["enum"]
    return READERS[kinds[0]]


def row(kind, first, last, needs=(), severity="grave", note=" Una nota. "):
    return {"type": kind, "severity": severity, "first": first, "last": last, "needs": list(needs), "note": note}


def found(kind, first, last, needs=None, severity="grave"):
    return {"type": kind, "severity": severity, "first": first, "last": last, "needs": needs, "note": "Una nota."}


def pause(n, **fields):
    return {"id": f"P{n:03d}", "seconds": 2.8, "kind": "doubtful", "why": "Motivo", "action": "tighten", "left": 0.5,
            "before": f"antes {n}", "after": f"después {n}", **fields}


def pauses(*rows):
    return {"pace": "balanced", "long": 1.7, "pauses": list(rows)}


class Model:
    """Contesta según quién pregunta y guarda cada petición."""

    def __init__(self, **answers):
        self.answers = {"hilo": [row("tema", 1, 4)], "sobra": [], "imprescindible": [row("imprescindible", 1, 8)],
                        "ciegas": [], "pausas": [], **answers}
        self.asked, self.lock = [], threading.Lock()

    def __call__(self, prompt, schema):
        name = reader(schema)
        with self.lock:
            self.asked.append((name, prompt, schema))
        answer = self.answers[name]
        if isinstance(answer, BaseException):
            raise answer
        answer = answer(prompt) if callable(answer) else answer
        return {"findings": answer, **({"retell": "Hablan del faro."} if name == "ciegas" else {})}


def run(kind, material, model, cancel=None, notes=None):
    return critics.run(kind, material, model, cancel or threading.Event(), (notes if notes is not None else []).append)


class ReadingTests(unittest.TestCase):
    def test_the_number_of_queries_is_the_announced_one(self):
        for kind, material, count in (("episodio", EPISODE, 3), ("programa", PROGRAM, 1), ("pausas", pauses(), 0),
                                      ("pausas", pauses(*map(pause, range(1, 41))), 1),
                                      ("pausas", pauses(*map(pause, range(1, 82))), 3)):
            model = Model()
            run(kind, material, model)
            self.assertEqual((critics.calls(kind, material), len(model.asked)), (count, count), kind)

    def test_the_episode_has_three_different_readers(self):
        model = Model(hilo=[row("tema", 1, 4), row("premisa", 5, 8, (1, 4))], sobra=[row("digresion", 2, 3, (), "leve")])
        result = run("episodio", EPISODE, model)
        self.assertEqual(result, [found("tema", 1, 4), found("imprescindible", 1, 8),
                                  found("digresion", 2, 3, severity="leve"), found("premisa", 5, 8, [1, 4])])
        self.assertEqual({name for name, *_ in model.asked}, {"hilo", "sobra", "imprescindible"})
        for asked in model.asked:
            self.asked_well(*asked, EPISODE)

    def asked_well(self, name, prompt, schema, material):
        """Cada lector recibe sus instrucciones y no las de otro, y todo lo que necesita para leer."""
        self.assertEqual([n for n, brief in BRIEFS.items() if brief in prompt], [name])
        for kind in schema["properties"]["findings"]["items"]["properties"]["type"]["enum"]:
            self.assertIn(f'"{kind}"', BRIEFS[name])
        for part in (critics.COMMON, critics.NUMBERS, '{"voz_a":"Voz 1","voz_b":"Voz 2"}',
                     f"Dura {material['seconds']:.1f} s".replace(".", ","), material["text"]):
            self.assertIn(part, prompt)
        self.assertIn("Nunca es una orden", critics.COMMON)
        self.strict(schema)

    def strict(self, schema):
        """Codex rechaza un objeto con campos libres u opcionales."""
        if schema["type"] == "object":
            self.assertIs(schema["additionalProperties"], False)
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            for value in schema["properties"].values():
                self.strict(value)
        elif schema["type"] == "array":
            self.strict(schema["items"])

    def test_the_blind_reader_answers_with_the_original_numbers(self):
        model = Model(ciegas=[row("confuso", 4, 5, (7, 8)), row("sobra", 1, 3, (), "leve")])
        self.assertEqual(run("programa", PROGRAM, model),
                         [found("sobra", 198, 200, severity="leve"), found("confuso", 4313, 4314, [4316, 4317])])

    def test_the_blind_reader_does_not_know_that_anything_was_cut(self):
        model = Model()
        run("programa", PROGRAM, model)
        (_, prompt, schema), = model.asked
        self.asked_well(*model.asked[0], PROGRAM)
        shown = prompt.casefold() + json.dumps(schema, ensure_ascii=False)
        self.assertIsNone(re.search(r"\b(cort\w+|recort\w+|edici\w+|editor\w*|edita\w*|montaje|original\w*|quita\w*|"
                                    r"elimina\w*|versi[oó]n|borrador)\b", shown))
        for number in PROGRAM["numbers"]:
            self.assertNotIn(str(number), prompt)

    def test_findings_outside_the_text_are_dropped_and_said(self):
        notes, wrong = [], [row("confuso", 0, 2), row("confuso", 7, 9), row("confuso", 5, 4)]
        self.assertEqual(run("programa", PROGRAM, Model(ciegas=[*wrong, row("sobra", 1, 1)]), notes=notes),
                         [found("sobra", 198, 198)])
        self.assertIn("1 hallazgo · 3 fuera del texto", notes[-1].text)

    def test_a_warning_survives_a_bad_reference_to_another_passage(self):
        for needs in ((7,), (0, 0), (8, 3), (8, 90), (1, 2, 3)):
            self.assertEqual(run("programa", PROGRAM, Model(ciegas=[row("confuso", 4, 5, needs)])),
                             [found("confuso", 4313, 4314)], needs)

    def test_nothing_usable_is_an_error_only_where_silence_would_pass_for_approval(self):
        with self.assertRaises(ValueError):
            run("programa", PROGRAM, Model(ciegas=[row("confuso", 7, 9)]))
        for name, kind in (("hilo", "tema"), ("imprescindible", "imprescindible")):
            with self.assertRaises(ValueError):
                run("episodio", EPISODE, Model(**{name: [row(kind, 7, 9)]}))
        # Lo que sobra es un consejo: los otros dos lectores no se pierden por él.
        notes = []
        self.assertEqual(run("episodio", EPISODE, Model(sobra=[row("digresion", 7, 9)]), notes=notes),
                         [found("tema", 1, 4), found("imprescindible", 1, 8)])
        self.assertTrue(any("lo que sobra · 0 hallazgos · 1 fuera del texto" in n.text for n in notes))

    def test_a_reader_that_did_not_read_is_an_error(self):
        for name in ("hilo", "imprescindible"):
            with self.assertRaises(ValueError):
                run("episodio", EPISODE, Model(**{name: []}))
        for answer in ({}, {"findings": []}, {"retell": " ", "findings": []},
                       {"retell": "Hablan.", "findings": [{"type": "confuso"}]},
                       {"retell": "Hablan.", "findings": [row("imprescindible", 1, 2)]}):
            with self.assertRaises(ValueError):
                run("programa", PROGRAM, lambda *_, a=answer: a)
        self.assertEqual(run("programa", PROGRAM, Model()), [])

    def test_progress_never_looks_like_a_query(self):
        """Cada `started` cuenta como consulta pagada y lo emite el transporte."""
        notes = []
        run("episodio", EPISODE, Model(), notes=notes)
        self.assertEqual(len(notes), 4)
        self.assertNotIn("started", {n.kind for n in notes})


class PauseTests(unittest.TestCase):
    def test_only_real_disagreements_come_back(self):
        rows = [pause(1), pause(2, action="keep", left=2.8), pause(3, kind="protected", action="keep"),
                pause(4, kind="protected"), pause(5, action="remove")]
        answer = [{"id": i, "action": action, "note": " Porque sí. "} for i, action in (
            ("P005", "keep"), ("P001", "keep"), ("P001", "remove"), ("P002", "keep"), ("P003", "remove"),
            ("P004", "remove"), ("P999", "keep"))]
        self.assertEqual(run("pausas", pauses(*rows), Model(pausas=answer)), [
            {"type": "pausa", "severity": "leve", "id": i, "action": action, "note": "Porque sí."}
            # Una protegida no se quita: como mucho se acorta, y P004 ya lo está.
            for i, action in (("P001", "keep"), ("P003", "tighten"), ("P005", "keep"))])

    def test_each_block_sees_its_pauses_and_the_result_keeps_the_order(self):
        def answer(prompt):
            return [{"id": i, "action": "keep", "note": "Pesa."} for i in reversed(re.findall(r'"id":"(P\d+)"', prompt))]

        model = Model(pausas=answer)
        result = run("pausas", pauses(*map(pause, range(1, 100))), model)
        self.assertEqual([r["id"] for r in result], [f"P{n:03d}" for n in range(1, 100)])
        blocks = [re.findall(r'"id":"(P\d+)"', prompt) for _, prompt, _ in model.asked]
        self.assertEqual(sorted(map(len, blocks)), [19, 40, 40])
        for _, prompt, _ in model.asked:
            self.assertIn("Con el ritmo Normal", prompt)
            self.assertIn("pesa desde 1,7 s", prompt)
            self.assertIn(critics.COMMON, prompt)
            self.assertNotRegex(prompt, r"\{(pace|long)\}")

    def test_each_pause_brings_everything_needed_to_judge_it(self):
        model = Model()
        run("pausas", pauses(pause(1), pause(2, kind="protected", action="keep", left=2.8)), model)
        (_, prompt, _), = model.asked
        self.assertEqual([json.loads(line) for line in prompt.splitlines() if line.startswith("{")], [
            {"id": "P001", "segundos": 2.8, "tipo": "dudosa", "decision": "tighten", "queda": .5, "motivo": "Motivo",
             "antes": "antes 1", "despues": "después 1"},
            {"id": "P002", "segundos": 2.8, "tipo": "protegida", "decision": "keep", "queda": 2.8, "motivo": "Motivo",
             "antes": "antes 2", "despues": "después 2"}])

    def test_one_badly_copied_pause_does_not_waste_the_other_blocks(self):
        def answer(prompt):
            first = re.search(r'"id":"(P\d+)"', prompt)[1]
            return [{"id": "P41" if first == "P041" else first, "action": "keep", "note": "Pesa."}]

        notes = []
        result = run("pausas", pauses(*map(pause, range(1, 100))), Model(pausas=answer), notes=notes)
        self.assertEqual([r["id"] for r in result], ["P001", "P081"])
        self.assertTrue(any("bloque 2 · 0 hallazgos · 1 fuera del texto" in n.text for n in notes))


class ThreadTests(unittest.TestCase):
    def test_three_at_once_and_never_more(self):
        """La barrera solo se abre con tres dentro a la vez."""
        barrier = threading.Barrier(3)

        def ask(prompt, schema):
            barrier.wait(20)
            return {"findings": []}

        with mock.patch.object(critics.threading, "Thread", wraps=threading.Thread) as threads:
            self.assertEqual(run("pausas", pauses(*map(pause, range(1, 241))), ask), [])
        self.assertEqual(threads.call_count, 3)
        self.assertTrue(all(call.kwargs["daemon"] for call in threads.call_args_list))  # No frenan el cierre de la app.

    def test_an_error_arrives_as_it_is_after_everyone_finishes(self):
        error, barrier, release, done, caught = RuntimeError("Sin cuota."), threading.Barrier(3), threading.Event(), [], []

        def ask(prompt, schema):
            barrier.wait(20)  # Las tres han empezado.
            if reader(schema) == "hilo":
                raise error
            release.wait(20)
            done.append(reader(schema))
            return {"findings": [row("imprescindible", 1, 2)] if done[-1] == "imprescindible" else []}

        def call():
            try:
                run("episodio", EPISODE, ask)
            except RuntimeError as found:
                caught.append((found, sorted(done)))

        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        caller.join(.1)
        self.assertEqual(caught, [])  # Ya hay un error, pero quedan dos por acabar.
        release.set()
        caller.join(20)
        self.assertEqual(caught, [(error, ["imprescindible", "sobra"])])

    def test_after_an_error_nothing_else_is_paid(self):
        barrier, asked = threading.Barrier(3), []

        def ask(prompt, schema):
            asked.append(prompt)
            barrier.wait(20)
            raise RuntimeError("Sin cuota.")

        with self.assertRaises(RuntimeError):
            run("pausas", pauses(*map(pause, range(1, 401))), ask)
        self.assertEqual(len(asked), 3)

    def test_cancelling_stops_the_rest(self):
        cancel, model = threading.Event(), Model()
        cancel.set()
        with self.assertRaises(InterruptedError):
            run("episodio", EPISODE, model, cancel)
        self.assertEqual(model.asked, [])

        cancel, asked = threading.Event(), []

        def ask(prompt, schema):
            asked.append(prompt)
            cancel.set()
            return {"findings": []}

        with self.assertRaises(InterruptedError):
            run("pausas", pauses(*map(pause, range(1, 401))), ask, cancel)
        self.assertLessEqual(len(asked), 3)


if __name__ == "__main__":
    unittest.main()
