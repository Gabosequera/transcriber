"""La IA simulada contra los motores reales, con el guion del episodio inventado y sin sonido ni procesos."""

import re
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_editorial_shorts import FP
from test_editorial_shorts import episode as plain_episode
from test_timeline_ai import make_store

import agent_critics as critics
import agent_pages as pages
import ai_agents
import claude_local
import codex_editor as edit
import codex_local
import codex_podcast as podcast
import editorial_shorts as shorts
import editorial_trims as trims
import premiere_json as cep
import shorts_director as director
from agent_process import LoginRequired
from codex_drafts import DraftStore
from timeline_ai import voice_key

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import episode_media as media
import fake_ai

STEP = 0.34  # s por palabra.
KINDS = {"aire_muerto": "dead", "principio": "dead", "final": "dead", "con_golpe": "doubtful"}
# Lo que suele hacer Whisper: otra grafía, cifras, palabras parecidas, sin tildes o sin puntos.
MISHEARD = {"cuento,": "cuanto", "bombilla": "bombillas", "pasillo.": "pasillo", "Como": "¿Cómo", "sueños.": "sueños",
            "doscientos": "200", "cruasanes": "croissants", "almacén?": "almacen?", "horno,": "orno"}


def episode(misheard=MISHEARD):
    """(master, verdad, pausas medidas) del guion entero, con una palabra cada 0,34 s."""
    truth = {"frases": [], "pausas": [], "risas": []}
    tracks = {t: {"label": f"Micro {t}", "focus": True, "words": [], "laughter": []} for t in "AB"}
    cursor, silences = 0.0, []
    for topic, line in ((topic, line) for topic, lines in media.SCRIPT.items() for line in lines):
        start = round(cursor + (line.seconds or -line.over or 0.3), 3)
        size = 1.5 if line.text == media.LAUGH else len(line.text.split()) * STEP
        if line.pause:
            silences.append((line.pause, cursor, start))
        if line.text == media.LAUGH:
            tracks[line.voice]["laughter"].append({"t_ini": start, "t_fin": round(start + size, 3)})
        else:
            truth["frases"].append({"voz": line.voice, "texto": line.text, "tema": topic,
                                    "ini": start, "fin": round(start + size, 3)})
            for k, word in enumerate(line.text.split()):
                rows, a = tracks[line.voice]["words"], round(start + k * STEP, 3)
                rows.append({"word_id": f"{line.voice}{len(rows)}", "track_id": line.voice,
                             "speaker_id": f"{line.voice}-MIC", "text": misheard.get(word, word),
                             "t_ini": a, "t_fin": round(a + STEP - 0.04, 3)})
        cursor = round(max(cursor, start + size), 3)
    silences.append(("final", cursor, cursor + media.ENDING))
    total = round(cursor + media.ENDING, 3)
    turns = [{"utterance_id": f"{t}-u", "word_ids": [w["word_id"] for w in track["words"]]} for t, track in tracks.items()]
    master = {"media": {"path": "/medios/episodio.mov", "duration": total, "fingerprint": FP},
              "tracks": tracks, "speakers": {}, "conversation": {"utterances": turns}}
    starts, pauses = [w["t_ini"] for w in cep.words(master)], []
    for kind, a, b in silences:
        truth["pausas"].append({"tipo": kind, "ini": a, "fin": round(b, 3), "por_que": media.WHY[kind]})
        # La medida real deja un margen a cada risa.
        a, b = a + 0.3 * (kind == "tras_risa"), b - 0.3 * (kind == "antes_de_risa")
        middle = (a + b) / 2
        for part, (x, y) in enumerate([(a, middle - 0.1), (middle + 0.1, b)] if kind == "con_golpe" else [(a, b)], 1):
            x, y, after = round(x, 3), round(y, 3), sum(t < middle for t in starts)
            pauses.append({
                "id": f"P{len(pauses) + 1:03d}", "after": after, "before": after + 1, "part": part, "t_ini": x, "t_fin": y,
                "seconds": round(y - x, 3), "kind": KINDS.get(kind, "protected"), "why": "Medida.", "sound": {},
                "suggest": "keep" if kind not in KINDS else "tighten",
                "context": {"left": "voice", "right": "voice", **({"laugh": kind} if "risa" in kind else {})},
                "cut": {"remove": [round(x + 0.2, 3), round(y - 0.15, 3)],
                        "tighten": [round(x + 0.4, 3), round(y - 0.3, 3)]}})
    return master, truth, {"schema": "editorial-pauses/1", "pace": "balanced", "tracks": {}, "brief": [], "pauses": pauses}


class FakeTests(unittest.TestCase):
    LIMITS = {"min_seconds": 12, "max_seconds": 75, "minimum": 3, "maximum": 5}

    def setUp(self):
        self.popen = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Se ha lanzado un proceso")))
        self.master, self.truth, self.measured = episode()
        self.use(self.master)
        self.fake = self.enterContext(fake_ai.install(self.truth))
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.archive, self.cancel, self.updates, self.zones = DraftStore(folder / "podcast"), threading.Event(), [], []

    def tearDown(self):
        self.popen.assert_not_called()
        spoken = r"\d+([.,]\d+)?\s*(s|seg|segundos?|min|minutos?)\b"
        for call in self.fake.calls:  # Los tiempos los calcula la app.
            self.assertNotRegex(str(call["answer"]), spoken)

    def use(self, master):
        self.master, self.store, self.source = master, make_store(master), cep.words(master)
        self.cuts = trims.new_document(FP, master["media"]["duration"])

    @property
    def kinds(self):
        return [c["kind"] for c in self.fake.calls]

    def request(self, parent=None, *, agent="codex", model="codex-simulado", minimum=60, name="General", **fields):
        options = {"editorial_pass": name, "target_seconds": minimum, "pauses": "balanced"}
        options = parent["turn"]["options"] if parent else options
        timeline = [{"layer_id": "autor", "items": self.zones}]
        meta = {"basis": podcast.basis("d", timeline, self.cuts, {}),
                "turn": {"agent": agent, "model": model, "effort": "medium", "feedback": "", "options": options}}
        self.fake.calls.clear()
        draft = podcast.Request(self.archive, meta, parent=parent, pauses=None if parent else self.measured, **fields).run(
            self.store, timeline, self.cuts, [], self.archive.directory.parent, self.cancel, self.updates.append,
            edit.load_guide("Podcast"))
        return self.archive.load(draft["id"])

    def removed(self, draft):
        """Lo que se quita de la conversación, tal como lo oyó Whisper."""
        return [" ".join(w["text"] for w in self.source if a <= w["t_ini"] < b)
                for a, b in sorted(podcast.spoken(draft["document"]))]

    def search(self, master=None, cuts=(), limits=LIMITS, model="claude-opus-5-6", **fields):
        self.fake.calls.clear()

        def ask(prompt, schema):
            return ai_agents.ask("claude", "", prompt, schema, model, "high", self.cancel, progress=self.updates.append)

        master = master or self.master
        return director.Request(master, shorts.freeze(cuts, master["media"]["duration"]), self.zones, limits, **fields).run(
            ask, self.cancel, self.updates.append)

    # ---- Podcast ----
    def test_the_proposal_removes_what_drifts_and_keeps_the_pauses_that_mean_something(self):
        draft = self.request()
        self.assertEqual((draft["status"], self.kinds), ("approved", ["podcast", "continuity"]))
        drift, again = self.removed(draft)
        self.assertRegex(drift, r"^Por cierto, esto no viene a cuanto .* Volvamos al pan\.$")
        self.assertRegex(again, r"^¿Cómo decía antes, .* hasta en sueños$")
        report = podcast.inspect_draft(self.master, [], self.cuts, draft)
        self.assertFalse(report.problems)
        done = {}
        for row, pause in zip(report.pauses, self.measured["pauses"], strict=True):
            truth = next(p for p in self.truth["pausas"] if p["ini"] <= pause["t_ini"] and pause["t_fin"] <= p["fin"])
            done.setdefault(truth["tipo"], set()).add((row["action"], row["by"], row["reason"] == truth["por_que"]))
        self.assertEqual(done, {
            **{kind: {("remove", "ai", True)} for kind in ("principio", "aire_muerto")},
            **{kind: {("tighten", "ai", True)} for kind in ("con_golpe", "final")},
            **{kind: {("keep", "ai", True)}
               for kind in ("tras_pregunta", "antes_de_risa", "tras_risa", "respuesta_con_peso")}})
        # Junto a una risa hay dos pausas. Si la app solo pregunta por una, cada motivo sigue siendo el suyo.
        every = self.measured["pauses"]
        for brief, asked in (("antes_de_risa", "tras_risa"), ("tras_risa", "antes_de_risa")):
            self.measured["pauses"] = [p for p in every if p["context"].get("laugh") != brief]
            why = {p["id"]: p["reason"] for p in self.request()["result"]["pauses"]}
            self.assertEqual({why[p["id"]] for p in every if p["context"].get("laugh") == asked}, {media.WHY[asked]})
        self.measured["pauses"] = every
        draft, call = self.request(), self.fake.calls[0]
        self.assertEqual({k: call[k] for k in ("agent", "model", "effort")},
                         {"agent": "codex", "model": "codex-simulado", "effort": "medium"})
        self.assertEqual((set(call), call["answer"]), (
            {"kind", "agent", "model", "effort", "prompt", "answer", "seconds"}, draft["result"]))
        self.assertTrue({"started", "completed"} <= {u.kind for u in self.updates})

    def test_the_proposal_respects_what_is_decided(self):
        first = next(r for r in self.truth["frases"] if r["tema"] == "digresion")
        self.zones = [{"state": "accepted", "label": "Mía", "item_id": "z",
                       "ranges": [{"t_ini": first["ini"], "t_fin": first["fin"]}]}]
        draft = self.request()
        self.assertEqual([i["title"] for i in draft["result"]["items"]], ["Idea repetida"])
        self.zones = []
        draft = self.request(minimum=self.master["media"]["duration"] - 20)  # Solo cabe una de las dos.
        self.assertEqual((len(draft["result"]["items"]), draft["status"]), (1, "approved"))
        draft = self.request(name="Silencios")
        self.assertEqual((draft["result"]["items"], self.kinds), ([], ["podcast"]))
        self.assertTrue(draft["result"]["pauses"])

    def test_the_conversation_changes_only_what_is_asked(self):
        draft = self.request()
        answered = self.request(draft, feedback="¿Falta contexto?", target="all")
        self.assertEqual((answered["result"]["items"], self.kinds), (draft["result"]["items"], ["podcast_review"]))
        self.assertTrue(answered["reply"])
        back = self.request(draft, feedback="Recupera la digresión, por favor.", target="all")
        self.assertEqual([i["title"] for i in back["result"]["items"]], ["Idea repetida"])
        self.assertEqual(self.kinds, ["podcast_review", "continuity"])
        self.assertIn("Digresión", back["reply"])
        weighty = next(p["id"] for p in self.measured["pauses"] if p["kind"] == "protected")
        calm = self.request(draft, feedback=f"Acorta {weighty}, que se hace larga.", target="all")
        self.assertEqual([(p["id"], p["action"]) for p in calm["pause_changes"]], [(weighty, "tighten")])
        self.assertEqual(self.kinds, ["podcast_review"])
        calm = self.request(draft, feedback="Conserva las pausas dudosas.", target="all")
        self.assertEqual([p["action"] for p in calm["pause_changes"]], ["keep"] * 4)
        back = self.request(draft, feedback="¿Puedes recuperar el recorte 2?", target="all")
        self.assertEqual([i["title"] for i in back["result"]["items"]], ["Digresión sin retorno"])
        # Un montaje demasiado corto se arregla recuperando lo que haga falta, y nada más.
        total = self.master["media"]["duration"]
        self.fake.answer("podcast", lambda prompt: {**self.fake.reply("podcast", prompt), "items": [
            *draft["result"]["items"], {"first": 200, "last": 260, "title": "Almacén", "reason": "Prueba"}]})
        short = self.request(minimum=round(total - 40))
        self.assertEqual((short["status"], short["problems"][0]["code"]), ("invalid", "duration"))
        fixed = self.request(short)
        self.assertEqual((fixed["status"], len(fixed["result"]["items"])), ("pending", 2))
        # Lo que no está en el texto enviado se pide y después se quita.
        for wish in ("Quita también lo de los brazos.", "Quita también lo del cactus."):
            less = self.request(draft, feedback=wish, target="all")
            self.assertEqual((less["status"], self.kinds), ("approved", ["podcast_review", "podcast_review", "continuity"]))
            self.assertTrue(self.fake.calls[0]["answer"]["read"])
            self.assertIn(wish.split()[-1], " ".join(self.removed(less)))
            self.assertEqual(len(less["result"]["items"]), 3)

    def test_the_continuity_check_reads_the_joins(self):
        lines = self.truth["frases"]
        question = next(n for n, r in enumerate(lines) if r["texto"].startswith("¿Es verdad que una noche"))
        for a, b, said in ((question + 1, question + 1, "se queda sin respuesta"),
                           (question - 1, question, "sin lo que la prepara")):
            with self.subTest(said):
                numbers = [i for i, w in enumerate(self.source, 1) if lines[a]["ini"] <= w["t_ini"] < lines[b]["fin"]]
                bad = {"first": numbers[0], "last": numbers[-1], "title": "Almacén", "reason": "Prueba"}
                self.fake.answer("podcast", lambda prompt, bad=bad: {**self.fake.reply("podcast", prompt), "items": [bad]})
                draft = self.request()
                self.assertEqual((draft["status"], len(draft["issues"])), ("warning", 1))
                self.assertIn(said, draft["issues"][0]["note"])
                self.assertAlmostEqual(draft["issues"][0]["start"], lines[a]["ini"], delta=0.5)
                fixed = self.request(draft)  # La petición de fábrica: arregla lo que está mal.
                self.assertEqual((fixed["status"], fixed["result"]["items"]), ("approved", []))
                self.assertEqual(self.kinds, ["podcast_review", "continuity"])

    # ---- analistas ----
    def analyse(self, kind, draft=None):
        """Los hallazgos de un análisis con lo que se le da de verdad: solo su texto, sin saber qué se ha cortado."""
        self.fake.calls.clear()
        report = podcast.inspect_draft(self.master, [], self.cuts, draft) if draft else None
        cuts = report.document["cuts"] if draft else []
        kept = pages.remaining(edit.Material(self.master).index, cuts, self.master["media"]["duration"])
        names = {key: f"Voz {n}" for n, key in enumerate(sorted({voice_key(w) for w in self.source}), 1)}
        rows = [{"id": r["id"], "seconds": r["seconds"], "kind": r["kind"], "why": r["reason"], "action": r["action"],
                 "left": r["left"], "between": (p["after"], p["before"])}
                for r, p in zip(report.pauses, self.measured["pauses"], strict=True) if not r["covered"]] if draft else []
        now = pages.shortened([(c["t_ini"], c["t_fin"]) for c in cuts if c["enabled"]])
        material = pages.material(kind, self.source, kept, voices=names, seconds=100.0, now=now, pace="balanced",
                                  long=1.7, pauses=rows)

        def ask(prompt, schema):
            return ai_agents.ask("claude", "", prompt, schema, "claude-opus-5-6", "high", self.cancel)

        return critics.run(kind, material, ask, self.cancel, self.updates.append)

    def said(self, span):
        return " ".join(w["text"] for w in self.source[span[0] - 1:span[1]])

    def numbers(self, start, end=None):
        """Los números de las frases del guion que van de una a otra, por cómo empiezan."""
        a, b = (next(r for r in self.truth["frases"] if r["texto"].startswith(text)) for text in (start, end or start))
        inside = [i for i, w in enumerate(self.source, 1) if a["ini"] <= w["t_ini"] < b["fin"]]
        return inside[0], inside[-1]

    def seed(self, *, items=None, pauses=None):
        """Una propuesta como la de siempre, con otros recortes o con otras decisiones sobre algunas pausas."""
        def answer(prompt):
            good = self.fake.reply("podcast", prompt)
            cuts = good["items"] if items is None else [
                {"first": a, "last": b, "title": "Prueba", "reason": "Prueba"} for a, b in items]
            return {**good, "items": cuts, "pauses": [
                {**p, "action": (pauses or {}).get(p["id"], p["action"])} for p in good["pauses"]]}

        self.fake.answer("podcast", answer)
        return self.request()

    def test_three_analysts_read_the_whole_episode(self):
        found = self.analyse("episodio")
        self.assertEqual(sorted(self.kinds), ["critic_essential", "critic_excess", "critic_thread"])
        rows = {}
        for f in found:
            rows.setdefault(f["type"], []).append(f)
        self.assertEqual([len(rows[k]) for k in ("tema", "premisa", "digresion", "repeticion", "imprescindible")],
                         [len(media.SCRIPT), 2, 1, 1, 5])
        self.assertRegex(self.said([rows["digresion"][0][k] for k in ("first", "last")]), "^Por cierto.* Volvamos al pan\\.$")
        self.assertRegex(self.said(rows["repeticion"][0]["needs"]), "^Lo importante es el tiempo")
        late = rows["premisa"][-1]
        self.assertEqual(self.said([late["first"], late["last"]]), "Pero solo once.")
        self.assertRegex(self.said(late["needs"]), "Once, según sus cuentas")
        best = [self.said([f["first"], f["last"]]) for f in rows["imprescindible"]]
        for text, start in zip(best, ("Bienvenidos", "¿Es verdad que una noche", "Dime algo", "¿Volverías", "Pero solo once"),
                               strict=True):
            self.assertTrue(text.startswith(start), text)

    def test_the_analysts_have_nothing_against_the_usual_proposal(self):
        draft = self.request()
        for kind in ("programa", "pausas"):
            self.assertEqual(self.analyse(kind, draft), [], kind)
            self.assertEqual(self.kinds, ["critic_blind" if kind == "programa" else "critic_pauses"])
        self.assertIn("Bienvenidos", self.analyse("programa") and self.fake.calls[0]["answer"]["retell"])

    def test_a_blind_reader_notices_what_was_planted(self):
        """Cada defecto con el recorte que lo deja, y lo que tiene que señalar solo con lo que se oye."""
        drift, again = self.numbers("Por cierto", "Nada, que me voy"), self.numbers("Como decía antes", "Es que lo repito")
        question, answer = self.numbers("¿Volverías a trabajar"), self.numbers("No. Nunca.", "Es que me habría")
        music = self.numbers("¿Y trabajabas con música")
        for items, kind, start, quoted in (
                ([drift, again, question], "confuso", "No. Nunca.", "Con eso basta"),
                ([drift, again, answer], "confuso", "¿Volverías a trabajar", "Pues nos quedamos con eso"),
                ([drift, again, music], "confuso", "Con la radio", "Después venía la parte bonita"),
                ([again], "sobra", "Por cierto", "nadie retoma"),
                ([drift], "sobra", "¿Cómo decía antes", "ya lo habían contado")):
            with self.subTest(start):
                rows = self.analyse("programa", self.seed(items=items))
                self.assertEqual([(f["type"], f["severity"]) for f in rows],
                                 [(kind, "leve" if start == "¿Cómo decía antes" else "grave")])
                self.assertTrue(self.said([rows[0]["first"], rows[0]["last"]]).startswith(start))
                self.assertIn(quoted, rows[0]["note"])
                for a, b in items:  # No puede saber qué se quitó.
                    self.assertNotIn(self.said([a, min(b, a + 5)]), self.fake.calls[0]["prompt"] + rows[0]["note"])

    def test_a_line_that_was_only_misheard_is_not_a_hole(self):
        """La respuesta está, aunque la transcripción no se parezca al guion."""
        for track in self.master["tracks"].values():
            for w in track["words"]:
                w["text"] = {"Nunca.": "Punta."}.get(w["text"], w["text"])
        self.use(self.master)
        self.assertEqual(self.analyse("programa", self.request()), [])

    def test_the_pauses_analyst_defends_the_ones_that_mean_something(self):
        kinds = {}
        for pause in self.measured["pauses"]:
            truth = next(p for p in self.truth["pausas"] if p["ini"] <= pause["t_ini"] and pause["t_fin"] <= p["fin"])
            kinds.setdefault(truth["tipo"], []).append(pause["id"])
        weighty, laugh, dead = kinds["respuesta_con_peso"][0], kinds["tras_risa"][0], kinds["aire_muerto"][1]
        # Acortar en vez de quitar un silencio que no hace nada no se discute.
        draft = self.seed(pauses={kinds["principio"][0]: "tighten", weighty: "remove", laugh: "tighten", dead: "keep"})
        found = {f["id"]: f for f in self.analyse("pausas", draft)}
        self.assertEqual({k: f["action"] for k, f in found.items()}, {weighty: "keep", laugh: "keep", dead: "remove"})
        self.assertIn("después de todo aquello?", found[weighty]["note"])
        # De una pausa que no reconoce entre otras frases solo sabe lo que le dicen.
        strange = {"id": "P099", "segundos": 1.8, "tipo": "protegida", "decision": "keep", "queda": 1.8, "motivo": "",
                   "antes": "nada parecido", "despues": "tampoco aquí"}
        first = {**strange, "antes": "", "despues": self.truth["frases"][0]["texto"]}
        for row, action in ((strange, None), ({**strange, "tipo": "aire muerto"}, "tighten"), (first, "tighten")):
            told = self.fake.reply("critic_pauses", "Pausas\n" + edit.compact(row))["findings"]
            self.assertEqual([f["action"] for f in told], [action] if action else [])

    def test_the_answer_of_who_directs_fixes_what_the_analysts_found(self):
        """El orquestador devuelve la pregunta, quita la digresión y repone la pausa con una sola respuesta."""
        question, again = self.numbers("¿Volverías a trabajar"), self.numbers("Como decía antes", "Es que lo repito")
        weighty = next(p["id"] for p in self.measured["pauses"] if p["seconds"] == 2.3)
        draft = self.seed(items=[again, question], pauses={weighty: "remove"})
        drift = next(f for f in self.analyse("programa", draft) if f["type"] == "sobra")
        told, = self.analyse("pausas", draft)
        cut = {"first": drift["first"], "last": drift["last"], "title": "Bombilla", "reason": "Nadie la retoma."}
        fixed = self.request(draft, answer={
            "changes": [{"replaces": [2], "cuts": [], "reason": "La respuesta necesita su pregunta."},
                        {"replaces": [], "cuts": [cut], "reason": cut["reason"]}],
            "pauses": [{"id": told["id"], "action": told["action"], "reason": told["note"]}]})
        self.assertEqual((fixed["status"], self.kinds, fixed["rejected"]), ("approved", ["continuity"], []))
        self.assertEqual([i["title"] for i in fixed["result"]["items"]], ["Bombilla", "Prueba"])
        self.assertEqual((self.analyse("programa", fixed), self.analyse("pausas", fixed)), ([], []))

    def test_the_proposal_reads_what_others_pointed_out(self):
        """Los hallazgos van tras la transcripción y no son palabras del episodio."""
        cut = self.numbers("Eso te iba a preguntar")
        told = [*self.analyse("episodio"), {"type": "aprobado", "severity": "leve", "first": cut[0], "last": cut[1],
                                            "needs": None, "note": "A las 3:30 no aporta 12:nada."}]
        draft = self.request(findings=told)
        self.assertEqual((draft["status"], [i["title"] for i in draft["result"]["items"]]),
                         ("approved", ["Ya aprobado", "Digresión sin retorno", "Idea repetida"]))
        told[-1]["last"] = len(self.source) + 1
        with self.assertRaisesRegex(fake_ai.Unreadable, "no están en el texto"):
            self.request(findings=told)

    # ---- shorts ----
    def test_five_passes_give_the_three_moments(self):
        cuts = self.request()["document"]
        doc = self.search(cuts=cuts, limits=self.LIMITS)
        self.assertEqual(self.kinds, ["shorts_explore", "shorts_blind", "shorts_fix", "shorts_blind", "shorts_choose"])
        self.assertEqual([(s["title"], s["tone"]) for s in doc["shorts"]], [
            ("Una noche encerrado con el pan", "gracioso"), ("El pan barato no es pan", "picante"),
            ("¿Volverías a la noche?", "interesante")])
        said = [" ".join(w["text"] for a, b, _ in shorts.resolve(s, doc["program"])
                         for w in self.source if a <= w["t_ini"] < b) for s in doc["shorts"]]
        for text, (start, inside) in zip(said, (("¿Es verdad", "harina"), ("Dime algo", "esponja"),
                                                ("¿Volverías", "No. Nunca.")), strict=True):
            self.assertTrue(text.startswith(start), text)
            self.assertIn(inside, text)
            self.assertNotIn("bombilla", text)
        for s in doc["shorts"]:
            self.assertTrue(12 <= shorts.seconds(s, doc["program"]) <= 75)
        self.assertEqual((doc["shortfall"], doc["notice"]), ("", ""))
        first = {r["verdict"] for r in self.fake.calls[1]["answer"]["reviews"]}
        self.assertEqual((first, self.fake.calls[2]["answer"]["pieces"][0]["action"]), ({"publicar", "descartar"}, "corregir"))
        self.assertEqual(len(cep.shorts_from(self.master, doc)["clips"]), 3)
        # Buscar otra vez no repite lo decidido.
        kept = shorts.with_state(doc, doc["shorts"][0]["short_id"], "accepted")
        more = self.search(cuts=cuts, limits=self.LIMITS, previous=kept)
        self.assertEqual([s["title"] for s in more["shorts"]].count("Una noche encerrado con el pan"), 1)
        few = self.search(cuts=cuts, limits={**self.LIMITS, "minimum": 5})
        self.assertIn("no da para más", few["shortfall"])

    # ---- cuentas ----
    def test_failures_cancellation_and_accounts_behave_like_the_real_ones(self):
        self.fake.fail("continuity")
        draft = self.request()
        self.assertEqual((draft["status"], draft["note"]), ("failed", "Revisión incompleta · " + fake_ai.BUSY["codex"]))
        self.assertIsNone(self.fake.calls[-1]["answer"])
        self.assertEqual(self.request(draft, recheck=True)["status"], "approved")
        self.assertEqual(self.kinds, ["continuity"])
        self.fake.fail("podcast", "Límite de uso de Codex alcanzado.", times=2)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "Límite de uso"):
                self.request()
        self.fake.fail("shorts_blind", LoginRequired("La sesión de Claude ya no es válida."))
        self.assertIn("se cerró la sesión", self.search()["notice"])
        for reason, text in (("overloaded", fake_ai.BUSY["claude"]), ("model_not_found", fake_ai.NO_MODEL["claude"])):
            self.assertEqual(str(claude_local._failure({}, reason, {})), text)
        with self.assertRaisesRegex(ValueError, "shorts_explore"):
            self.fake.fail("shorts_explorar")

        self.fake.delay = 30
        threading.Timer(0.1, self.cancel.set).start()
        started = time.monotonic()
        with self.assertRaises(InterruptedError):
            self.request()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((self.kinds, self.fake.calls[0]["answer"]), (["podcast"], None))
        self.assertTrue(0.05 < self.fake.calls[0]["seconds"] < 5)
        with self.assertRaisesRegex(LoginRequired, "cancelado"):
            claude_local.login(self.cancel)
        self.cancel.clear()
        self.fake.delay = 0

        choice = director.DEFAULTS
        self.assertEqual(director.check_choice(claude_local.models(), choice), (True, ""))
        del self.fake.models["claude"]["claude-opus-5-6"]
        self.assertIn("no ofrece claude-opus-5-6", director.check_choice(claude_local.models(), choice)[1])
        with self.assertRaisesRegex(ValueError, "no puede usar este modelo"):
            self.search()
        self.fake.models["claude"]["claude-opus-5-6[1m]"] = ["high"]  # El mismo, con el nombre que le da la cuenta.
        self.assertTrue(self.search()["shorts"])
        self.fake.connected = {"codex"}
        with self.assertRaisesRegex(LoginRequired, "Inicia sesión en Claude"):
            claude_local.models()
        self.assertTrue(codex_local.models())
        claude_local.login(self.cancel)
        self.assertTrue(claude_local.models())
        self.fake.connected = False
        with self.assertRaisesRegex(LoginRequired, "Inicia sesión en ChatGPT"):
            self.request()
        self.assertEqual(self.kinds, [])

    def test_it_takes_the_place_of_the_accounts_and_gives_it_back(self):
        for call in (claude_local.binary, claude_local._check_login, codex_local.binary, codex_local._check_login):
            with self.assertRaisesRegex(AssertionError, "no se lanza ningún programa"):
                call()
        self.assertEqual(len(self.fake.launches), 4)  # Queda anotado aunque alguien recoja el error.
        self.assertIn("test_it_takes_the_place", self.fake.launches[0])
        with fake_ai.install() as inner:
            claude_local.models()
            self.assertIs(claude_local.ask.func.__self__, inner)
        self.assertIs(claude_local.ask.func.__self__, self.fake)
        self.fake.remove()
        self.fake.remove()
        for module in (claude_local, codex_local):
            for name in ("ask", "models", "login", "binary", "_check_login"):
                self.assertEqual(getattr(module, name).__module__, module.__name__)

    # ---- peticiones ----
    def test_a_wrong_request_is_noticed(self):
        self.request()
        good, joins = self.fake.calls[0]["prompt"], self.fake.calls[1]["prompt"]
        self.search()
        explore, blind = self.fake.calls[0]["prompt"], self.fake.calls[1]["prompt"]
        for kind, prompt, note in (
            ("podcast", re.sub(r" 40:\S+", "", good), "salta de la palabra 39 a la 41"),
            ("podcast", good[:good.index("Transcripción en orden")], "no trae la transcripción"),
            ("podcast", re.sub(r"^\{.*\}$", "", good, flags=re.M), "pass_instruction"),
            ("podcast", good.replace('"A-MIC":', '"Z":'), "no dice quién es A-MIC"),
            ("podcast", re.sub(r"^\[\d+\.\d+s", "[900.0s", good, count=1, flags=re.M), "retrocede"),
            ("podcast", re.sub(r"(\d+):\w+", r"\1:otra", good), "no se parece"),
            ("continuity", re.sub(r'"end":[\d.]+', '"end":1.5', joins), "no está en el montaje"),
            ("shorts_explore", explore.replace("candidatos distintos", "momentos"), "cuántos candidatos"),
            ("shorts_blind", blind.replace("\nPIEZA ", "\nTexto "), "ninguna pieza"),
            ("shorts_explore", explore.replace('"zonas":[]', '"zonas":[{}]'), "shorts_explore: KeyError"),
        ):
            with self.subTest(note), self.assertRaisesRegex(fake_ai.Unreadable, note):
                self.fake.reply(kind, prompt)
        self.fake.gone = {"digresion"}  # El episodio ya cortado no puede volver a traerla.
        with self.assertRaisesRegex(fake_ai.Unreadable, "ya no tiene: digresion"):
            self.search()
        self.search(cuts=self.request()["document"])
        self.assertEqual(self.fake.unreadable, ["La petición trae algo que el episodio ya no tiene: digresion."])
        self.analyse("programa")
        program = self.fake.calls[0]["prompt"]
        self.analyse("pausas", self.request())
        silences = self.fake.calls[0]["prompt"]
        for kind, prompt, note in (("critic_blind", program.replace("Voces, como", "Gente, como"), "quién habla"),
                                   ("critic_blind", re.sub(r"(?<= )1:\S+", "", program), "desde la palabra 1"),
                                   ("critic_pauses", re.sub(r"^\{.*\}$", "", silences, flags=re.M), "ninguna pausa")):
            with self.subTest(note), self.assertRaisesRegex(fake_ai.Unreadable, note):
                self.fake.reply(kind, prompt)
        other = edit.array(edit.obj(type={"type": "string", "enum": ["otro"]}))  # Un analista que no conoce.
        for shape, note in ((edit.obj(plan=edit.TEXT), "plan"), (edit.obj(findings=other), "findings")):
            with self.subTest(note), self.assertRaisesRegex(fake_ai.Unreadable, f"estos campos: {note}"):
                ai_agents.ask("claude", "", "Hola", shape, "claude-opus-5-6", "high", self.cancel)
        # Una respuesta inventada por la prueba tampoco puede saltarse el esquema.
        self.fake.answer("podcast", lambda prompt: {"summary": "Sin lista"})
        with self.assertRaisesRegex(fake_ai.Unreadable, "campos"):
            self.request()

    def test_without_the_script_the_answers_are_simple_and_valid(self):
        self.fake.remove()
        self.fake = self.enterContext(fake_ai.install())
        draft = self.request()
        self.assertEqual((draft["status"], len(draft["result"]["items"])), ("approved", 1))
        self.assertTrue({"keep", "tighten"} >= {p["action"] for p in draft["result"]["pauses"]})
        self.assertEqual({f["type"] for f in self.analyse("episodio")}, {"tema", "imprescindible"})
        self.assertEqual(self.analyse("programa", draft), [])
        self.assertEqual(self.analyse("pausas", draft), [])
        doc = self.search()
        self.assertGreaterEqual(len(doc["shorts"]), 3)
        # Sin puntuación ni pausas, con otras voces.
        self.use(plain_episode(1200))
        self.measured = None
        self.assertEqual(self.request()["status"], "approved")
        self.assertNotIn("pauses", self.fake.calls[0]["answer"])
        self.assertEqual(len(self.search()["shorts"]), 5)

        # Los otros dos encargos de la ventana de IA.
        zones = [{"item_id": f"z{i}", "label": "", "comment": "¿Funciona?", "state": "proposed",
                  "ranges": [{"t_ini": a, "t_fin": a + 9}]} for i, a in enumerate((30, 200))]
        timeline = [{"layer_id": "autor", "items": zones}]
        limits = {"min_clip_seconds": 20, "max_clip_seconds": 60, "minimum_clips": 3}
        for mode, options, kinds in (("Zonas", {}, ["zones"]), ("Shorts", limits, ["shorts_lane", "shorts_lane_review"])):
            self.fake.calls.clear()
            doc, summary, count = edit.interpret(
                self.store, timeline, self.cuts, mode, options, [], "", self.archive.directory.parent,
                "codex-simulado", "low", self.cancel, self.updates.append)
            self.assertEqual((self.kinds, count, len(doc["items"])), (kinds, count, count))
            self.assertTrue(summary and count >= 2)


if __name__ == "__main__":
    unittest.main()
