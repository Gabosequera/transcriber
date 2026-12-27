"""Las cinco pasadas con un episodio y respuestas inventadas. Nunca se consulta a una IA."""

import re
import unittest
from collections import Counter
from threading import Event

from test_editorial_shorts import FP, episode

import editorial_shorts as shorts
import premiere_json as cep
import shorts_director as director
from agent_process import LoginRequired

LIMITS = {"min_seconds": 20, "max_seconds": 75, "minimum": 3, "maximum": 5}


def idea(*segments, **fields):
    segments = [{"first": a, "last": b, "role": "Historia"} for a, b in segments]
    return {"title": "TITULO", "angle": "ANGULO", "hook": "no es literal", "tone": "gracioso", "why": "MOTIVO",
            "reorder_reason": "", "segments": segments, **fields}


def review(pid, **fields):
    return {"id": pid, "retell": "Se entiende", "understood": True, "hooks": True, "lively": True, "closes": True,
            "distorts": False, "missing": "", "critique": "Funciona", "verdict": "publicar", "score": 85, **fields}


class Agent:
    """Responde a cada pasada con una función y guarda lo que recibió."""

    def __init__(self, ideas, **answers):
        self.ideas, self.answers, self.log = ideas, answers, []
        self.weak = {}

    def __call__(self, prompt, schema):
        kind = {id(director.EXPLORE): "explore", id(director.CRITIC): "critic", id(director.FIX): "fix",
                id(director.SELECT): "select"}[id(schema)]
        self.log.append((kind, prompt))
        if kind in self.answers:
            return self.answers[kind](prompt)
        return getattr(self, kind)(prompt)

    def prompts(self, kind=None):
        return [p for k, p in self.log if kind in (None, k)]

    def explore(self, _):
        return {"candidates": self.ideas, "notes": ""}

    def critic(self, prompt):
        rows = []
        for pid, text in re.findall(r"^PIEZA (\d+) · \d+ s\n(.*?)(?=\n\nPIEZA|\Z)", prompt, re.S | re.M):
            flaw = next((flaw for word, flaw in self.weak.items() if re.search(rf"\b{word}\b", text)), {})
            rows.append(review(pid, **flaw))
        return {"reviews": rows}

    def fix(self, prompt):
        rows = [dict(idea(), id=pid, action="descartar", note="No da para más")
                for pid in dict.fromkeys(re.findall(r'"id":"(C\d+)"', prompt))]
        return {"pieces": rows}

    def select(self, prompt):
        ids = re.findall(r"^PIEZA (C\d+)", prompt, re.M)
        return {"chosen": [{"id": pid, "score": 95 - i, "reason": ""} for i, pid in enumerate(ids)],
                "discarded": [], "summary": "Buena mezcla.", "shortfall": ""}


class DirectorTests(unittest.TestCase):
    def setUp(self):
        self.master = episode(1200)  # Diez minutos.
        self.cancel, self.updates, self.saved = Event(), [], []

    def run_with(self, agent, *, cuts=(), limits=LIMITS, **fields):
        request = director.Request(self.master, shorts.freeze(cuts, self.master["media"]["duration"]), fields.pop("zones", []), limits,
                                   fields.pop("instruction", ""), None, **fields)
        return request.run(agent, self.cancel, self.updates.append, checkpoint=self.saved.append)

    def ideas(self, count, length=60):
        return [idea((1 + i * 100, i * 100 + length)) for i in range(count)]

    def test_five_passes_end_in_a_document_ready_for_the_timeline(self):
        doc = self.run_with(Agent(self.ideas(6)), instruction="Que sean divertidos")
        self.assertEqual(shorts.validate(doc, fingerprint=FP, duration=600), doc)
        self.assertEqual([s["short_id"] for s in doc["shorts"]], [f"short-{i:03d}" for i in range(1, 6)])
        self.assertEqual([s["score"] for s in doc["shorts"]], [95, 94, 93, 92, 91])
        self.assertEqual(doc["request"], {**director.DEFAULTS, "instruction": "Que sean divertidos"})
        self.assertEqual((doc["shortfall"], doc["notice"], doc["limits"]), ("", "", {**shorts.LIMITS, **LIMITS}))
        first = doc["shorts"][0]
        self.assertEqual(first["segments"], [{"t_ini": 0, "t_fin": 29.95, "role": "Historia"}])
        self.assertEqual((first["tone"], first["critique"], first["reason"], first["state"]),
                         ("gracioso", "Funciona", "MOTIVO", "proposed"))
        self.assertTrue(first["hook"].startswith("voz0 voz1"), "El gancho debe ser literal.")
        plan = cep.shorts_from(self.master, doc)
        self.assertEqual(len(plan["clips"]), 5)
        self.assertEqual({u.kind for u in self.updates}, {"context", "proposal", "draft", "review", "validation", "approved"})

    def test_critics_read_only_the_text_of_each_piece(self):
        agent = Agent(self.ideas(3))
        self.run_with(agent, instruction="INSTRUCCION")
        prompt, = agent.prompts("critic")
        self.assertNotRegex(prompt, "TITULO|ANGULO|MOTIVO|INSTRUCCION|Micro A|A-1|C01")
        self.assertRegex(prompt, r"PIEZA 1 · 30 s\n\[0 s · Voz 1\] voz0 voz1 ")
        self.assertNotRegex(prompt, r"\bvoz(60|99|1199)\b")

    def test_nothing_removed_reaches_the_ai_and_words_are_renumbered(self):
        zones = [
            {"state": "accepted", "label": "Buena parte", "ranges": [{"t_ini": 100, "t_fin": 120}]},
            {"state": "proposed", "label": "Sobra", "comment": "voz50 voz51 voz52", "ranges": [{"t_ini": 20, "t_fin": 30}]},
            {"state": "proposed", "label": "Recuerda lo de voz50 voz51 voz52", "ranges": [{"t_ini": 25, "t_fin": 40}]},
        ]
        ideas = [idea((1, 60)), idea((101, 160)), idea((261, 280), (201, 250)), idea((301, 360), title="Voz")]
        agent = Agent(ideas, fix=lambda p: {"pieces": [dict(idea((290, 350)), id="C04", action="corregir", note="")]})
        agent.weak = {"voz350": {"verdict": "corregir", "understood": False}}
        doc = self.run_with(agent, cuts=[(20, 30), (300.45, 300.95)], zones=zones)
        self.assertEqual({k for k, _ in agent.log}, {"explore", "critic", "fix", "select"})
        gone = {f"voz{i}" for i in range(40, 60)} | {"voz601"}
        for kind, prompt in agent.log:
            self.assertFalse(gone & set(re.findall(r"voz\d+", prompt)), kind)
        prompt = agent.prompts("explore")[0]
        self.assertIn("40:voz39", prompt)
        self.assertIn("41:voz60", prompt)
        self.assertIn("Buena parte", prompt)
        self.assertNotIn("Sobra", prompt)
        self.assertEqual(len(re.findall(r"\| \n?\[?[\d.]* ?[^\]]*\]? ?41:voz60", prompt)), 1)
        # El tramo guardado cruza el corte en Fuente y el programa lo divide.
        crossing = next(s for s in doc["shorts"] if s["segments"][0]["t_ini"] == 0)
        self.assertEqual(shorts.resolve(crossing, doc["program"]), [(0, 20, "Historia"), (30, 39.95, "Historia")])

    def test_a_trimmed_pause_is_not_announced_as_a_jump(self):
        script = director.Script(self.master, shorts.freeze([(3.92, 3.98), (20, 30)], 600))
        self.assertEqual(script.joins, {41})

    def test_bad_ideas_are_set_aside_or_fixed_and_then_read_again(self):
        self.master = episode(1600, laughs=[(129.8, 131.2)])
        zones = [{"state": "disabled", "label": "No", "ranges": [{"t_ini": 200, "t_fin": 210}]},
                 {"state": "accepted", "label": "Sí", "ranges": [{"t_ini": 440, "t_fin": 500}]}]
        ideas = [
            idea((1, 60)),
            idea((2, 60)),  # Casi la misma.
            idea((101, 110)),  # Demasiado corta.
            idea((201, 260)),  # Termina en medio de una risa.
            idea((390, 440)),  # Entra en la zona prohibida.
            idea((9000, 9050)),  # No existe.
            idea((601, 660)),  # Nadie la entiende.
            idea((701, 760)),  # No tiene arreglo.
            idea((901, 930), (951, 980)),  # Vacía la zona protegida por dentro.
        ]
        fixes = {"C03": idea((101, 150)), "C05": idea((341, 395)), "C07": idea((590, 660)), "C09": idea((901, 980))}

        def fix(prompt):
            rows = next(line for line in prompt.splitlines() if line.startswith('[{"id":"C03"'))
            for reason in ("dura 5 s y debe durar entre 20 y 75 s", "entra en una zona prohibida",
                           "quita palabras de dentro de una zona protegida", "no se entienden sin conocer el episodio"):
                self.assertIn(reason, rows)
            self.assertEqual(re.findall(r'"id":"(C\d+)"', rows), list(fixes))
            return {"pieces": [dict(item, id=pid, action="corregir", note="") for pid, item in fixes.items()]}

        agent = Agent(ideas, fix=fix)
        agent.weak = {"voz595": {}, "voz620": {"understood": False, "verdict": "corregir", "score": 50},
                      "voz730": {"verdict": "descartar", "lively": False, "score": 20}}
        doc = self.run_with(agent, zones=zones, limits={**LIMITS, "minimum": 7, "maximum": 9})
        self.assertEqual([k for k, _ in agent.log], ["explore", "critic", "fix", "critic", "select"])
        spans = {s["segments"][0]["t_ini"]: s["segments"][-1]["t_fin"] for s in doc["shorts"]}
        self.assertEqual(sorted(spans), [0, 49.95, 99.95, 169.95, 294.45, 449.95])
        self.assertEqual(spans[99.95], 131.45, "La risa se conserva entera, con lo que se dice sobre ella.")
        self.assertLessEqual(spans[169.95], 200, "El respiro no entra en la zona prohibida.")
        self.assertIn("Se pedían al menos 7 y hay 6. De 9 ideas se apartaron 3: ", doc["shortfall"])
        for reason in ("repiten otro momento (1)", "no se pueden montar con los límites pedidos (1)", "no enganchan lo suficiente (1)"):
            self.assertIn(reason, doc["shortfall"])

    def test_fewer_than_the_minimum_is_explained_and_never_filled(self):
        agent = Agent(self.ideas(8))
        agent.weak = {f"voz{i}": {"understood": False, "verdict": "corregir", "score": 40} for i in range(200, 800, 100)}
        doc = self.run_with(agent, limits={**LIMITS, "minimum": 5})
        self.assertEqual(len(doc["shorts"]), 2)
        self.assertRegex(doc["shortfall"], r"Se pedían al menos 5 y hay 2.*no se entienden sin conocer el episodio \(6\)")
        agent.weak = {"voz\\d+": {"verdict": "descartar", "hooks": False, "score": 5}}
        doc = self.run_with(agent)
        self.assertEqual(doc["shorts"], [])
        self.assertIn("no enganchan lo suficiente (8)", doc["shortfall"])

    def test_two_shorts_never_share_words(self):
        doc = self.run_with(Agent([idea((1, 60)), idea((41, 120)), idea((121, 180))]))
        self.assertEqual([s["segments"][0]["t_ini"] for s in doc["shorts"]], [0, 59.95])
        one, two = (shorts.resolve(s, doc["program"])[0] for s in doc["shorts"])
        self.assertLessEqual(one[1], two[0])

    def test_a_moved_hook_keeps_its_order_and_reason(self):
        doc = self.run_with(Agent([idea((61, 80), (1, 40), reorder_reason=""), idea((201, 250))]))
        first = doc["shorts"][0]
        self.assertEqual([s["t_ini"] for s in first["segments"]], [29.95, 0])
        self.assertTrue(first["reorder_reason"])
        self.assertTrue(first["hook"].startswith("voz60"))
        self.assertEqual(doc["shorts"][1]["reorder_reason"], "")

    def test_an_unusable_answer_is_asked_again_with_the_reason(self):
        replies = iter([{"candidates": "nada"}, {"candidates": [idea((5000, 6000))], "notes": ""},
                        {"candidates": self.ideas(3), "notes": ""}])
        with self.assertRaisesRegex(ValueError, "no devolvió momentos"):
            self.run_with(Agent([], explore=lambda _: next(replies)))
        agent = Agent([], explore=lambda _: next(replies, None) or {"candidates": self.ideas(3), "notes": ""})
        self.assertEqual(len(self.run_with(agent)["shorts"]), 3)
        half = Agent(self.ideas(3), critic=lambda _: {"reviews": [review("1")]})
        doc = self.run_with(half)
        self.assertEqual(len(half.prompts("critic")), 2)
        self.assertIn("se esperaba una respuesta por cada pieza", half.prompts("critic")[1])
        self.assertEqual(doc["shorts"], [])
        self.assertIn("sin leer a ciegas", doc["notice"])

    def test_a_late_failure_returns_the_best_so_far_and_can_continue(self):
        def broken(_):
            raise ValueError("Límite de uso de Claude alcanzado.")

        # Una búsqueda que la IA dejó a medias se distingue de una completa.
        def expired(_):
            raise LoginRequired("Inicia sesión.")

        for answers, halted in (({}, False), ({"critic": broken}, True), ({"select": broken}, True),
                                ({"select": expired}, True), ({"critic": lambda _: {"reviews": []}}, False)):
            request = director.Request(self.master, shorts.freeze([], 600), limits=LIMITS)
            request.run(Agent(self.ideas(4), **answers), self.cancel, self.updates.append)
            self.assertEqual(request.halted, halted, answers)
            self.assertEqual(request.signed_out, expired in answers.values())
        # Sin crítica no hay nada aprobado. Se entrega lo encontrado, avisando pieza a pieza.
        doc = self.run_with(Agent(self.ideas(4), critic=broken))
        self.assertEqual(len(doc["shorts"]), 4)
        self.assertTrue(all("a ciegas" in s["notice"] for s in doc["shorts"]))
        self.assertIn("Límite de uso", doc["notice"])
        # Con piezas aprobadas, solo esas.
        agent = Agent(self.ideas(4), fix=broken)
        agent.weak = {"voz0": {"verdict": "corregir", "closes": False}}
        doc = self.run_with(agent)
        self.assertEqual([s["segments"][0]["t_ini"] for s in doc["shorts"]], [49.95, 99.95, 149.95])
        self.assertIn("se detuvo", doc["notice"])
        doc = self.run_with(Agent(self.ideas(4), select=broken))
        self.assertEqual((len(doc["shorts"]), doc["shorts"][0]["score"]), (4, 85))
        self.assertIn("nota de la lectura a ciegas", doc["notice"])
        with self.assertRaisesRegex(ValueError, "Límite de uso"):
            self.run_with(Agent([], explore=broken))

    def test_resume_does_not_pay_twice(self):
        def broken(_):
            raise ValueError("Sin conexión")

        self.run_with(Agent(self.ideas(4), select=broken))
        state = self.saved[-1]
        self.assertEqual((state["schema"], state["stage"], state["calls"]), (director.RUN, "review", 2))
        agent = Agent(self.ideas(4))
        doc = self.run_with(agent, resume=state)
        self.assertEqual([k for k, _ in agent.log], ["select"])
        self.assertEqual((len(doc["shorts"]), doc["notice"], self.saved[-1]["calls"]), (4, "", 3))
        # Con otro episodio las respuestas guardadas no sirven.
        agent = Agent(self.ideas(4))
        self.run_with(agent, resume=state, cuts=[(20, 30)])
        self.assertEqual([k for k, _ in agent.log], ["explore", "critic", "select"])
        self.assertEqual(len(self.run_with(Agent(self.ideas(4)), resume={"schema": "otro"})["shorts"]), 4)

    def test_cancel_between_calls_keeps_what_was_answered(self):
        agent = Agent(self.ideas(4))
        explore = agent.explore
        agent.answers["explore"] = lambda p: (self.cancel.set(), explore(p))[1]
        with self.assertRaises(InterruptedError):
            self.run_with(agent)
        self.assertEqual((len(agent.log), self.saved[-1]["stage"]), (1, "explore"))
        with self.assertRaises(InterruptedError):
            self.run_with(agent, resume=self.saved[-1])
        self.assertEqual(len(agent.log), 1)

        def interrupted(_):
            raise InterruptedError("Cancelado")

        self.cancel.clear()
        with self.assertRaises(InterruptedError):
            self.run_with(Agent(self.ideas(4), select=interrupted))

    def test_user_decisions_survive_a_new_search(self):
        doc = self.run_with(Agent(self.ideas(5)))
        doc = shorts.with_state(doc, "short-001", "accepted")
        doc = shorts.with_state(doc, "short-002", "disabled")
        agent = Agent(self.ideas(5) + [idea((50, 100))])
        again = self.run_with(agent, previous=doc)
        self.assertEqual(again["shorts"][:2], doc["shorts"][:2])
        self.assertEqual([s["short_id"] for s in again["shorts"][2:]], ["short-006", "short-007", "short-008"])
        self.assertEqual({s["segments"][0]["t_ini"] for s in again["shorts"][2:]}, {99.95, 149.95, 199.95})
        self.assertIn('"ya_decididos":[[1,60],[101,160]]', agent.prompts("explore")[0])
        with self.assertRaisesRegex(ValueError, "Sube el máximo"):
            self.run_with(agent, previous=doc, limits={**LIMITS, "minimum": 1, "maximum": 1})

    def test_long_episodes_are_explored_in_overlapping_parts_within_the_call_limit(self):
        self.master = episode(24_000)
        starts = Counter()

        def explore(prompt):
            numbers = [int(n) for n in re.findall(r"(\d+):voz", prompt)]
            starts[numbers[0], numbers[-1]] += 1
            return {"candidates": [idea((n, n + 59)) for n in range(numbers[0], numbers[0] + 2000, 100)], "notes": ""}

        def fix(prompt):
            rows = re.findall(r'"id":"(C\d+)".*?"first":(\d+)', prompt)
            return {"pieces": [dict(idea((int(n) + 5, int(n) + 65)), id=pid, action="corregir", note="") for pid, n in rows]}

        agent = Agent([], explore=explore, fix=fix)
        agent.weak = {r"voz\d*00": {"verdict": "corregir", "closes": False, "score": 60}}
        request = director.Request(self.master, shorts.freeze([], 12_000))
        doc = request.run(agent, self.cancel, self.updates.append)
        self.assertEqual(list(starts), [(1, 8667), (7668, 16334), (15335, 24000)])
        self.assertEqual(Counter(k for k, _ in agent.log), {"explore": 3, "critic": 9, "fix": 3, "select": 1})
        self.assertLessEqual(len(agent.log), director.MAX_CALLS)
        self.assertEqual(len(doc["shorts"]), 15)

    def test_an_episode_without_words_is_explained(self):
        with self.assertRaisesRegex(ValueError, "no tiene palabras"):
            self.run_with(Agent([]), cuts=[(0, 600)])

    def test_borders_respect_other_voices(self):
        self.master["tracks"]["B"]["words"].append(
            {"word_id": "B-x", "track_id": "B", "speaker_id": "B-1", "text": "ajá", "t_ini": 49.8, "t_fin": 50.2})
        script = director.Script(self.master, shorts.freeze([], 600))
        first = next(w["n"] for w in script.words if w["text"] == "voz100")
        a, _ = script.span(first, first + 50)
        self.assertLessEqual(a, 49.5, "La entrada parte la voz del otro micro.")
        self.master["tracks"]["A"]["laughter"] = [{"t_ini": 40, "t_fin": 50.2}]
        script = director.Script(self.master, shorts.freeze([], 600))
        with self.assertRaisesRegex(ValueError, "La entrada parte una risa"):
            script.span(first, first + 50)

    def test_borders_wait_until_the_microphone_is_quiet(self):
        # voz40…voz47 las dice B de 20 a 24 s. Whisper no escribió lo que dice antes ni lo que dice después.
        for track in self.master["tracks"].values():
            track["words"] = [w for w in track["words"] if not (17 <= w["t_ini"] < 20 or 24 <= w["t_ini"] < 27)]
        first = 35

        def edges(*runs, **fields):
            return director.Script(self.master, shorts.freeze(fields.pop("cuts", []), 600), runs={"B": runs}, **fields).edges(
                first, first + 7)

        self.assertEqual(director.Script(self.master, shorts.freeze([], 600)).words[first - 1]["text"], "voz40")
        self.assertEqual(edges(), (19.9, 24.15, False))
        self.assertEqual(edges((19.4, 23.9), (24, 24.9)), (19.3, 25.15, False))
        self.assertEqual(edges((19.4, 25.4), cuts=[(25, 26)]), (19.3, 25, True), "Un corte del episodio manda.")
        zones = [{"state": "disabled", "ranges": [{"t_ini": 24.5, "t_fin": 26}]}]
        self.assertEqual(edges((23, 25.4), zones=zones), (19.9, 24.5, True))
        self.assertEqual(edges((10, 40)), (19.9, 24.15, True), "Un ruido que no acaba no alarga el short.")
        # Entre dos palabras seguidas no falta ninguna.
        self.assertEqual(director.Script(self.master, shorts.freeze([], 600), runs={"A": [(0, 40)]}).edges(3, 5), (0.95, 2.45, False))
        doc = self.run_with(Agent([idea((35, 94))]), runs={"B": [(10, 40)]})
        self.assertIn("la transcripción no recoge", doc["shorts"][0]["notice"])

    def test_the_laugh_after_the_last_word_belongs_to_the_piece(self):
        self.master = episode(1200, laughs=[(50.3, 52)])
        for track in self.master["tracks"].values():
            track["words"] = [w for w in track["words"] if not 50 <= w["t_ini"] < 53]
        script = director.Script(self.master, shorts.freeze([], 600))
        self.assertEqual(script.span(41, 100), (19.95, 52.25))
        self.assertRegex(script.numbered([(1, 200)]), r"100:voz99 \[risa\]")
        zones = [{"state": "disabled", "ranges": [{"t_ini": 51, "t_fin": 60}]}]
        self.assertEqual(director.Script(self.master, shorts.freeze([], 600), zones).span(41, 100), (19.95, 50.1))


class ChoiceTests(unittest.TestCase):
    def test_says_what_the_account_lacks_without_replacing_it(self):
        choice = director.DEFAULTS
        self.assertEqual(choice, {"agent": "claude", "model": "claude-opus-5-6", "effort": "high"})
        self.assertEqual(director.check_choice({"claude-opus-5-6": ["medium", "high"]}, choice), (True, ""))
        for catalog, message in (({}, "Conecta"), ({"claude-otro-1": ["high"]}, "no ofrece claude-opus-5-6.*claude-otro-1"),
                                 ({"claude-opus-5-6": ["medium", "low"]}, "«high».*medium o low")):
            ok, note = director.check_choice(catalog, choice)
            self.assertFalse(ok)
            self.assertRegex(note, message)
        self.assertEqual(choice, {"agent": "claude", "model": "claude-opus-5-6", "effort": "high"})

    def test_finds_the_same_model_under_its_extended_name(self):
        catalog = {"claude-opus-5-5": ["high"], "claude-opus-5-6[1m]": ["medium", "high"]}
        self.assertTrue(director.check_choice(catalog, director.DEFAULTS)[0])
        self.assertEqual(director.resolve_choice(catalog, director.DEFAULTS)["model"], "claude-opus-5-6[1m]")
        self.assertEqual(director.resolve_choice({}, director.DEFAULTS), director.DEFAULTS)


if __name__ == "__main__":
    unittest.main()
