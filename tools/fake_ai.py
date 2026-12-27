"""Una IA simulada para ensayar la app entera sin cuentas, sin red y sin lanzar ningún programa.

    with fake_ai.install(truth) as fake:       # truth: el verdad.json de tools/episode_media.py, su ruta o nada
        …                                      # la app conecta, propone, corrige, revisa y busca shorts
        fake.calls[-1]["kind"]                 # lo que se pidió, con su petición y su respuesta
        fake.fail("continuity")                # la próxima revisión falla como fallaría la real
        fake.answer("podcast", función)        # la próxima propuesta es función(petición). times=None, todas
        fake.delay = 2                         # segundos por consulta. Se puede cancelar a mitad
        del fake.models["claude"]["claude-opus-5-6"]
        fake.connected = False                 # o {"codex"}, para dejar fuera solo a Claude
        fake.gone = {"digresion"}              # temas ya cortados: si vuelven en una petición de shorts, no se entiende
        fake.launches, fake.unreadable         # intentos de lanzar un programa y peticiones que no se entendieron

Responde como un modelo: solo sabe lo que lee en la petición. Con `truth` reconoce los temas del episodio inventado
aunque Whisper se equivoque en algunas palabras: quita la digresión y la repetición, conserva las pausas con intención
y propone la anécdota, la opinión y la respuesta corta. Esta última llega sin su pregunta, para que la crítica a
ciegas tenga algo que corregir. Los analistas señalan lo que oirían en lo que se les da: el tema que sobra, la
respuesta que llega sin su pregunta y la pausa con intención que alguien quitó. Si a una petición le falta algo o se
contradice, lanza `Unreadable`. Las ventanas de la app recogen cualquier error y lo enseñan como un fallo de la
cuenta, así que al terminar hay que mirar `fake.unreadable`.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import time
import traceback
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from functools import partial
from itertools import combinations, combinations_with_replacement, groupby, pairwise
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_agents
import claude_local
from agent_process import LoginRequired, Update

MODELS = {  # Primero el razonamiento de fábrica, como los catálogos reales.
    "claude": {"claude-opus-5-6": ["medium", "low", "high"], "claude-haiku-5-5": ["medium", "low"]},
    "codex": {"codex-simulado": ["medium", "low", "high"]},
}
# Los mismos mensajes que dan los transportes reales.
SIGNED_OUT = {"claude": "Inicia sesión en Claude para usar tu cuenta desde Transcriptor.",
              "codex": "Inicia sesión en ChatGPT para usar Codex desde Transcriptor."}
BUSY = {"claude": "Claude está saturado ahora mismo. Espera un momento y vuelve a intentarlo.",
        "codex": "Codex no completó el turno. Comprueba conexión, modelo y sesión de ChatGPT."}
NO_MODEL = {**BUSY, "claude": "Tu cuenta de Claude no puede usar este modelo. Elige otro."}
NO_CATALOG = {"claude": "Claude no devolvió sus modelos. " + claude_local.OUTDATED,
              "codex": "La cuenta no tiene modelos de Codex disponibles."}
TOO_LONG = "La conversación es demasiado larga para un turno. Divide el episodio o reduce el historial."
PROMPT_LIMIT = {"claude": claude_local.PROMPT_LIMIT, "codex": 550_000}  # Bytes.

# ---- lo que sabe del episodio inventado ----
CUTS = {
    "digresion": ("Digresión sin retorno", "Se va a un asunto que nadie retoma. Sin él, la charla sigue donde estaba."),
    "repeticion": ("Idea repetida", "Vuelve a contar lo que ya se explicó antes. La primera vez se conserva entera."),
}
# Las demás pausas del guion tienen intención y se conservan.
SILENCES = {"aire_muerto": "remove", "principio": "remove", "final": "tighten", "con_golpe": "tighten"}
BY_LAUGH = {"antes_de_risa", "tras_risa"}
LAUGH_EDGE = 0.3  # s. La app deja ese margen a las risas, así que la pausa de al lado llega más corta que en el guion.
SHORTS = {  # tono, nota, título, ángulo, por qué alguien se queda, función
    "anecdota": ("gracioso", 92, "Una noche encerrado con el pan", "Se queda encerrado y lo encuentran entre cruasanes.",
                 "La escena empeora a cada frase y termina en una risa.", "Historia"),
    "opinion": ("picante", 88, "El pan barato no es pan", "El pan de supermercado es una esponja que nos venden como pan.",
                "Es una postura clara y cualquiera tiene la suya.", "Opinión"),
    "respuesta_corta": ("interesante", 84, "¿Volverías a la noche?", "Después de todo lo vivido, la respuesta es no.",
                        "La pregunta importa y la respuesta no se adorna.", "Respuesta"),
}
# Quien empieza así responde a algo que no se oye.
ORPHANS = {"no", "sí", "claro", "y", "pero", "porque", "pues", "eso", "entonces", "bueno", "ya"}


class Unreadable(AssertionError):
    """La petición no se entiende, o la respuesta simulada no cumple lo que pide."""


# ---- leer una petición ----
_CLOCK = r"\[[\d.]+s? [^\]\n]+\]"
_START = re.compile(rf"^(?:— Tramo desde la palabra \d|(?:(?:\[P\d+ [^\]\n]+\]|\[risa\])+ *\n)*{_CLOCK} \d+:\S)", re.M)
_TOKEN = re.compile(r"""
    (?<!\S)(?P<n>\d+):(?P<text>\S+)
  | \[(?P<pause>P\d+)\ (?P<long>[\d,]+)\ s\ ·\ (?P<about>[^\]\n]+)\]
  | ^\[(?P<clock>[\d.]+)s?\ (?P<voice>[^\]\n]+)\]
  | ^(?P<gap>—\ Tramo|…)
""", re.M | re.X)
_PIECE = re.compile(r"^PIEZA (\S+) · \d+ s([^\n]*)\n(.*?)(?=^PIEZA \S+ · \d+ s|\Z)", re.M | re.S)
_ASIDE = re.compile(r'^\{"hallazgos":.*$', re.M)  # Lo que señalaron otros lectores va detrás de la transcripción.
_AGAIN = re.compile(r"\n\nTu respuesta anterior no se puede usar|\n\nYa respondiste a esta petición|\nEl borrador \{")


class Word(NamedTuple):
    n: int
    text: str
    at: float  # s. Estimado: el reloj solo aparece de vez en cuando.


class Text:
    """La transcripción numerada: palabras, pausas y frases. Los tramos se dan por posición, no por número."""

    def __init__(self, prompt, voices):
        prompt = _ASIDE.sub("", prompt)
        start = _START.search(prompt)
        if not start:
            raise Unreadable("La petición no trae la transcripción numerada.")
        said, clock, spoken, fresh = [], [], set(), True
        self.pauses = []  # (id, lo que se sabe de ella, posición de la palabra que la sigue, segundos)
        for token in _TOKEN.finditer(prompt, start.start()):
            if token["n"]:
                n, last = int(token["n"]), said[-1][0] if said else 0
                if n <= last or not fresh and n != last + 1:
                    raise Unreadable(f"La transcripción salta de la palabra {last} a la {n}.")
                said.append((n, token["text"]))
                fresh = False
            elif token["pause"]:
                self.pauses.append((token["pause"], token["about"], len(said), float(token["long"].replace(",", "."))))
            elif token["gap"]:
                fresh = True
            else:
                clock.append((len(said), float(token["clock"])))
                spoken.add(token["voice"])
        if [t for _, t in clock] != sorted(t for _, t in clock):
            raise Unreadable("El reloj de la transcripción retrocede.")
        if strangers := spoken - set(voices):
            raise Unreadable(f"La petición no dice quién es {', '.join(sorted(strangers))}.")
        self.words = []
        for (i, a), (j, b) in pairwise([*clock, (len(said), clock[-1][1] + 60)]):
            step = min(0.5, (b - a) / max(1, j - i))  # Lo que sobra es la pausa que hay antes del siguiente reloj.
            self.words += [Word(*said[k], a + step * (k - i)) for k in range(i, j)]
        self.ends, begin = [], 0
        for k, w in enumerate(self.words):
            if (w.text.rstrip("\"'»”’)").endswith((".", "?", "!", "…")) or k - begin >= 24
                    or k + 1 == len(self.words) or self.words[k + 1].n != w.n + 1):
                self.ends.append(k)
                begin = k + 1

    def seconds(self, i, j):
        return self.words[j].at + 0.4 - self.words[i].at

    def say(self, i, j):
        return " ".join(w.text for w in self.words[i:j + 1])

    def quote(self, i, j):
        """Las primeras palabras de un pasaje, para citarlo."""
        return f"«{self.say(i, min(j, i + 7)).rstrip(' .,;:')}»"

    def whole(self, i, j):
        """Un pasaje continuo, sin saltos en la numeración."""
        return self.words[j].n - self.words[i].n == j - i

    def opening(self, k):
        """El principio de frase más cercano hacia atrás que no responde a algo que no se oye."""
        starts = [0, *(e + 1 for e in self.ends if e < k)]
        return next((i for i in reversed(starts) if not orphan(self.words[i].text)), 0)

    def fit(self, i, j, low, high, banned=()):
        """Recorta o amplía por frases hasta durar lo pedido, contando con el reloj. None si no hay manera."""
        while self.seconds(i, j) > high - 1:
            j = max((e for e in self.ends if i <= e < j), default=None)
            if j is None:
                return None
        while self.seconds(i, j) < low + 1:
            later = next((e for e in self.ends if e > j), j)
            for a, b in ((i, later), (self.opening(i - 1) if i else i, j)):
                if ((a, b) != (i, j) and self.whole(a, b) and self.seconds(a, b) <= high - 0.5
                        and not any(w.n in banned for w in self.words[a:b + 1])):
                    i, j = a, b
                    break
            else:
                return None
        return None if any(w.n in banned for w in self.words[i:j + 1]) else (i, j)


def orphan(word):
    return word.casefold().strip("¿¡«\"'(.,;:!?…»)") in ORPHANS


def plain(text):
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if c.isalnum())


def _json(prompt):
    """Los datos en JSON de una petición. Cada uno ocupa su propia línea."""
    for line in prompt.splitlines():
        if line.startswith(("{", "[")):
            try:
                yield json.loads(line)
            except ValueError:
                pass  # Una línea de la transcripción.


def _data(prompt, field):
    for value in _json(prompt):
        if isinstance(value, dict) and field in value:
            return value
    raise Unreadable(f"La petición no trae «{field}» entre sus datos.")


def _pieces(prompt):
    rows = _PIECE.findall(prompt)
    if not rows:
        raise Unreadable("La petición no trae ninguna pieza.")
    return rows


class Memory:
    """El guion inventado. Reconoce sus frases en un texto por el orden de las palabras, no por la hora."""

    def __init__(self, truth):
        self.lines, self.gone = truth["frases"], set()
        self.words = [(plain(w), i, k) for i, row in enumerate(self.lines) for k, w in enumerate(row["texto"].split())]
        self.sizes = Counter(i for _, i, _ in self.words)
        self.silences = [  # Cada pausa, entre la frase que termina antes y la que empieza después.
            (max((i for i, r in enumerate(self.lines) if r["fin"] <= p["ini"] + 0.01), default=None),
             min((i for i, r in enumerate(self.lines) if r["ini"] >= p["fin"] - 0.01), default=None), p)
            for p in truth["pausas"]]

    def topic(self, line):
        return self.lines[line]["tema"]

    def hear(self, texts):
        """{frase: (primera, última)} por posición en `texts`, con las frases que se oyen en su mayor parte."""
        said, hits = [plain(t) for t in texts], {}
        for a, b, size in SequenceMatcher(None, [w for w, _, _ in self.words], said, autojunk=False).get_matching_blocks():
            for k in range(size):
                _, line, place = self.words[a + k]
                hits.setdefault(line, []).append((place, b + k))
        matched, found = {k for rows in hits.values() for _, k in rows}, {}
        for line, rows in hits.items():
            size, (first, i), (last, j) = self.sizes[line], rows[0], rows[-1]
            if 2 * len(rows) <= size or j - i > 2 * size + 6:
                continue
            # Una palabra mal oída en el borde sigue siendo de la frase.
            while first and i and i - 1 not in matched:
                first, i = first - 1, i - 1
            while last < size - 1 and j + 1 < len(said) and j + 1 not in matched:
                last, j = last + 1, j + 1
            found[line] = i, j
        return found

    def topics(self, found):
        spans = {}
        for line, (i, j) in sorted(found.items()):
            a, b = spans.get(self.topic(line), (i, j))
            spans[self.topic(line)] = min(a, i), max(b, j)
        return spans

    def around(self, found, k):
        """(última frase antes, primera después) de una posición, o None si cae dentro de una frase."""
        if any(i < k <= j for i, j in found.values()):
            return None
        return (max((line for line, (_, j) in found.items() if j < k), default=None),
                min((line for line, (i, _) in found.items() if i >= k), default=None))

    def missing(self, last, first, room=0):
        """La frase que falta entre dos que se oyen seguidas, o None si la unión se entiende.

        `last` es None al principio y `first`, al final. `room` son las palabras que hay en medio sin reconocer: con
        bastantes, la frase está ahí y lo que falla es la transcripción."""
        begin, end = -1 if last is None else last, len(self.lines) if first is None else first
        if end <= begin + 1:
            return None
        lost = None
        if last is not None and self.lines[last]["texto"].endswith("?"):
            lost = last + 1
        elif first is not None and self.lines[first - 1]["texto"].endswith("?"):
            lost = first - 1
        elif None not in (last, first):
            lost = next((n for n in range(last + 1, first)
                         if self.topic(n) == self.topic(first) != self.topic(last)), None)
        return None if lost is None or 2 * room >= self.sizes[lost] else lost

    def broken(self, before, after):
        """Qué se pierde al unir dos textos, o vacío."""
        if not self.lines:
            return "La pregunta se queda sin respuesta. Recupera lo que sigue." if before[-1].endswith("?") else ""
        ending, opening = self.hear(before), self.hear(after)
        last, first = max(ending, default=None), min(opening, default=None)
        lost = None if None in (last, first) else self.missing(
            last, first, len(before) - 1 - ending[last][1] + opening[first][0])
        if lost is None:
            return ""
        if self.lines[last]["texto"].endswith("?"):
            return f"La pregunta «{self.lines[last]['texto']}» se queda sin respuesta. Recupera la que le dieron."
        return (f"«{self.lines[first]['texto']}» llega sin lo que la prepara. "
                f"Falta «{self.lines[lost]['texto']}»")


# ---- Podcast ----
def _podcast(prompt, memory):
    data = _data(prompt, "pass_instruction")
    text, options = Text(prompt, data["voices"]), data["options"]
    if not options.get("region") and text.words[0].n != 1:
        raise Unreadable("La transcripción no empieza en la primera palabra.")
    found = memory.hear(w.text for w in text.words)
    if memory.lines and not found and not options.get("region"):
        raise Unreadable("La transcripción no se parece al episodio.")
    spans = memory.topics(found)
    wanted = [*_approved(prompt, text, options), *((*spans[name], *CUTS[name]) for name in CUTS if name in spans)]
    if not memory.lines and len(text.ends) > 2:
        k = len(text.ends) // 2
        wanted += [(text.ends[k - 1] + 1, text.ends[k], "Frase prescindible", "Lo de alrededor se entiende igual.")]
    if options.get("editorial_pass") == "Silencios":
        wanted = []
    busy = [(c["start"], c["end"]) for c in data["cuts"] if c["fixed"]]
    busy += [(r["t_ini"], r["t_fin"]) for z in data["zones"] if z["state"] == "accepted" for r in z["ranges"]]
    room = data["duration"] - data["seconds_already_removed"] - (options.get("target_seconds") or 0)
    items, gone = [], []
    for i, j, title, reason in wanted:
        a, b = text.words[i].at, text.words[j].at + 0.4
        if (b - a < room and not any(min(b, y) - max(a, x) > 0.5 for x, y in busy)
                and not any(i <= y and x <= j for x, y in gone)):
            room -= b - a
            gone.append((i, j))
            items.append({"first": text.words[i].n, "last": text.words[j].n, "title": title, "reason": reason})
    summary = ("Quito lo que se aparta del hilo o se repite y conservo las historias enteras." if items
               else "No veo contenido que sobre. Lo que hay se sostiene.")
    answer = {"summary": summary, "items": items}
    return {**answer, "pauses": _pauses(text, memory, found, gone)} if "pauses" in data else answer


def _approved(prompt, text, options):
    """Lo que otra versión ya quitaba con acierto, entre lo que señalaron otros lectores."""
    place, rows = {w.n: k for k, w in enumerate(text.words)}, []
    for told in (v["hallazgos"] for v in _json(prompt) if isinstance(v, dict) and "hallazgos" in v):
        for f in (f for f in told if f["type"] != "pausa"):
            i, j = place.get(f["first"]), place.get(f["last"])
            if None in (i, j) and not options.get("region"):
                raise Unreadable("Un hallazgo señala palabras que no están en el texto.")
            if f["type"] == "aprobado" and None not in (i, j):
                rows.append((i, j, "Ya aprobado", f["note"]))
    return rows


def _pauses(text, memory, found, gone):
    """Decide las pausas del guion por su intención y las demás por lo que dice de ellas la petición."""
    rows = []
    for k, group in groupby(text.pauses, key=lambda p: p[2]):
        if any(i < k <= j for i, j in gone):
            continue
        group, around = list(group), memory.around(found, k)
        known = [p for a, b, p in memory.silences if around and (a == around[0] or b == around[1])]
        for (name, about, *_), pause in zip(group, _match([p[3] for p in group], known), strict=True):
            if pause:
                action, reason = SILENCES.get(pause["tipo"], "keep"), pause["por_que"]
            elif about.startswith("aire muerto"):
                action, reason = "tighten", "Nadie habla ni reacciona y la conversación se enfría."
            elif about.startswith("dudosa"):
                action, reason = (("keep", "Deja pensar antes de contestar.") if k and text.words[k - 1].text.endswith("?")
                                  else ("tighten", "No cumple una función clara, pero conviene dejar una respiración."))
            else:
                continue  # Ya está bien resuelta.
            if action == "remove" and about.startswith("protegida"):
                action = "tighten"
            rows.append({"id": name, "action": action, "reason": reason})
    return rows


def _match(lengths, known):
    """Qué pausa del guion es cada una de las que hay entre dos frases, en su orden y por lo que duran.

    Con una risa en medio hay dos, y puede faltar una. Con un golpe en medio, una del guion llega partida."""
    if not known:
        return [None] * len(lengths)
    sizes = [p["fin"] - p["ini"] - LAUGH_EDGE * (p["tipo"] in BY_LAUGH) for p in known]
    ways = (combinations if len(lengths) <= len(known) else combinations_with_replacement)(range(len(known)), len(lengths))
    return [known[k] for k in min(ways, key=lambda way: sum(abs(x - sizes[k]) for x, k in zip(lengths, way)))]


_VERBS = (("keep", r"\b(conserv|recuper|dej|mant[eé]n|devuelv|restaur|no quit)"), ("tighten", r"\b(acort|reduc|abrevi)"),
          ("remove", r"\b(quit|elimin|borr|cort|sobra)"))
_FILLER = {"recupe", "conser", "elimin", "recort", "quita", "tambie", "favor", "sobre", "donde", "cuando", "porque"}


def _stems(text):
    """Las palabras con contenido, sin su terminación."""
    return {plain(w)[:6] for w in text.split() if len(plain(w)) > 4} - _FILLER


def _podcast_review(prompt, memory):
    """Contesta una pregunta, decide pausas, quita lo que se nombra o devuelve lo que sobraba quitar."""
    data = _data(prompt, "peticion")
    text, wish = Text(prompt, data["voces"]), data["peticion"].strip()
    answer = {"reply": "", "changes": [], "read": [], **({"pauses": []} if "pausas" in data else {})}
    if wish.endswith("?") and not re.match(r"¿?(me )?(pued|podr)", wish, re.I):
        return {**answer, "reply": "Lo he releído y se entiende tal como está. Si quieres otra cosa, dime qué cambio."}
    verb = next((name for name, form in _VERBS if re.search(form, wish, re.I)), "")
    named = set(re.findall(r"\bP\d{3,}\b", wish.upper()))
    if "pausas" in data and (named or re.search(r"\b(pausas?|silencios?|ritmo|aire)\b", wish, re.I)):
        for p in data["pausas"]:
            if p["editable"] and (p["id"] in named if named else p["tipo"] == "dudosa"):
                action = "tighten" if not verb or verb == "remove" and p["tipo"] == "protegida" else verb
                answer["pauses"].append({"id": p["id"], "action": action, "reason": "Lo pide quien dirige el episodio."})
        return {**answer, "reply": "He revisado esas pausas como pedías. Lo que se dice sigue igual."}
    numbers = {int(n) for n in re.findall(r"(?:#|recorte )(\d+)", wish)}
    numbers |= {r["n"] for r in data["recortes"] if "w{}-{}".format(*r["palabras"]) in wish}
    if verb == "remove" and not numbers:
        return {**answer, **_cut_more(text, data["recortes"], _stems(wish), last="Es la última consulta" in prompt)}
    back = _give_back(text, data, _stems(wish) if verb == "keep" else set(), numbers)
    if not back:
        return {**answer, "reply": "No veo qué cambiar con lo que me das. Dime qué recorte te molesta."}
    return {**answer, "reply": "Recupero " + ", ".join(f"«{r['titulo']}»" for r in back) + ". Lo demás sigue igual.",
            "changes": [{"replaces": [r["n"]], "cuts": [], "reason": "Quitarlo creaba más problemas que beneficios."}
                        for r in back]}


def _cut_more(text, cuts, topic, *, last):
    """Quita la frase que más se parece a lo pedido. Si no la ve entera, pide leer lo que falta."""
    gone = {n for r in cuts if None not in r["palabras"] for n in range(r["palabras"][0], r["palabras"][1] + 1)}
    phrases = [p for p in zip([0, *(e + 1 for e in text.ends)], text.ends) if text.words[p[0]].n not in gone]
    i, j = max(phrases, key=lambda p: len(topic & _stems(text.say(*p))), default=(0, 0))
    found = topic & _stems(text.say(i, j))
    holes = [{"first": a + 1, "last": b - 1} for a, b in pairwise([0, *(w.n for w in text.words)]) if b > a + 1]
    if holes and not last and (not found or any(h["last"] + 1 == text.words[i].n for h in holes)):
        return {"read": holes, "reply": "Necesito leer más para encontrarlo."}
    if not found:
        return {"reply": "No encuentro eso en lo que puedo leer. Señálame el pasaje."}
    cut = {"first": text.words[i].n, "last": text.words[j].n, "title": "Lo que pediste quitar",
           "reason": "La charla se sigue igual sin esa frase."}
    return {"changes": [{"replaces": [], "cuts": [cut], "reason": cut["reason"]}],
            "reply": f"Quito «{text.say(i, min(j, i + 7))}…». Lo de alrededor se une bien."}


def _give_back(text, data, topic, numbers):
    """Los recortes que hay que deshacer: los nombrados, los que dan problemas y los que acortan de más."""
    rows = [r for r in data["recortes"] if r["editable"]]

    def shared(row):
        a, b = row["palabras"]
        inside = [w.text for w in text.words if None not in (a, b) and a <= w.n <= b]
        return len(topic & _stems(" ".join([row["titulo"] or "", row["motivo"] or "", *inside])))

    def touches(row, problem):
        (a, b), (x, y) = row["segundos"] or (None, None), problem["segundos"]
        return row["n"] in problem["recortes"] or None not in (a, x) and a <= y + 0.05 and x <= b + 0.05

    best = max(map(shared, rows), default=0)
    back = [r for r in rows if r["n"] in numbers or not numbers and best and shared(r) == best]
    back = back or [r for r in rows if any(touches(r, p) for p in data["problemas"])]
    # Si el episodio se queda corto, vuelve también el recorte más pequeño que lo arregle.
    size = {r["n"]: r["segundos"][1] - r["segundos"][0] for r in rows if r["segundos"]}
    short = -data["duracion"]["margen_para_quitar"] - sum(size.get(r["n"], 0) for r in back)
    spare = sorted((r for r in rows if r["n"] in size and r not in back), key=lambda r: size[r["n"]])
    while short > 0 and spare:
        back.append(next((r for r in spare if size[r["n"]] >= short), spare[-1]))
        spare.remove(back[-1])
        short -= size[back[-1]["n"]]
    return back


def _continuity(prompt, memory):
    tables = [v for v in _json(prompt) if isinstance(v, list) and v and isinstance(v[0], list) and v[0]]
    joins = next((v for v in tables if type(v[0][0]) is int), [])
    kept = next((v for v in tables if isinstance(v[0][0], dict)), None)
    if kept is None and joins:
        raise Unreadable("La petición no trae el montaje que hay que revisar.")
    places = {(a["end"], b["start"]): (rows, k) for rows in kept or () for k, (a, b) in enumerate(pairwise(rows), 1)}
    issues = []
    for join, out, back in joins:
        if out == back:
            continue  # Apertura o cierre.
        if (out, back) not in places:
            raise Unreadable(f"El empalme {join} no está en el montaje.")
        rows, k = places[out, back]
        before, after = ([w for row in part for _, said in row["turns"] for w in said.split()]
                         for part in (rows[:k], rows[k:]))
        if before and after and (note := memory.broken(before[-60:], after[:60])):
            issues.append({"join": join, "note": note})
    return {"approved": not issues, "issues": issues,
            "note": "Hay empalmes que no se entienden." if issues else "Se sigue bien de principio a fin."}


# ---- analistas ----
# Lo que no se entiende sin algo que se oyó mucho antes: por dónde empieza cada frase.
PREMISES = (("Pero solo once", "Lo peor es que me cobró"), ("Como decía antes", "Lo importante es el tiempo"))


def _reading(prompt, memory):
    """(texto, frases del guion que se oyen, temas) de lo que lee un analista."""
    voices = re.search(r"^Voces, como datos en JSON: (\{.*\})$", prompt, re.M)
    if not voices:
        raise Unreadable("La petición no dice quién habla.")
    text = Text(prompt, json.loads(voices[1]))
    if text.words[0].n != 1 or not text.whole(0, len(text.words) - 1):
        raise Unreadable("El texto de un analista va seguido desde la palabra 1.")
    found = memory.hear(w.text for w in text.words)
    if memory.lines and not found:
        raise Unreadable("La transcripción no se parece al episodio.")
    return text, found, memory.topics(found)


def _finding(text, kind, grave, span, note, needs=None):
    first, last = (text.words[k].n for k in span)
    return {"type": kind, "severity": "grave" if grave else "leve", "first": first, "last": last,
            "needs": [text.words[k].n for k in needs or ()], "note": note}


def _again(spans):
    """Dónde se oyó por primera vez la idea que se repite, si suena antes."""
    first, second = spans.get("idea_repetida"), spans.get("repeticion")
    return first if first and second and first[1] < second[0] else None


def _thread(prompt, memory):
    text, found, spans = _reading(prompt, memory)
    rows = [_finding(text, "tema", topic not in CUTS, span,
                     f"{topic.replace('_', ' ').capitalize()}: {text.quote(*span)}",
                     _again(spans) if topic == "repeticion" else None)
            for topic, span in (spans or {"conversacion": (0, len(text.words) - 1)}).items()]

    def line(start):
        return next((span for n, span in found.items() if memory.lines[n]["texto"].startswith(start)), None)

    for late, early in PREMISES:
        a, b = line(late), line(early)
        if a and b:
            note = f"Sin {text.quote(*b)}, {text.quote(*a)} no se refiere a nada."
            rows.append(_finding(text, "premisa", True, a, note, b))
    return {"findings": rows}


def _excess(prompt, memory):
    text, _, spans = _reading(prompt, memory)
    return {"findings": [_finding(text, name, name == "digresion", spans[name], CUTS[name][1],
                                  _again(spans) if name == "repeticion" else None) for name in CUTS if name in spans]}


def _essential(prompt, memory):
    text, _, spans = _reading(prompt, memory)
    last = (text.ends[-2] + 1 if len(text.ends) > 1 else 0, text.ends[-1])
    best = [(True, spans[t], f"{SHORTS[t][3]} Necesita empezar en {text.quote(*spans[t])}.") for t in SHORTS if t in spans]
    return {"findings": [_finding(text, "imprescindible", *row) for row in (
        (False, (0, text.ends[0]), "Es la apertura: dice de qué se va a hablar."), *best,
        (False, last, "Es el cierre: suena a despedida."))]}


def _blind_reading(prompt, memory):
    """Lo que nota quien no sabe que falte nada: una respuesta sin pregunta, un salto o algo que nadie retoma."""
    text, found, spans = _reading(prompt, memory)
    rows = []
    for last, first in pairwise([None, *sorted(found), None]):
        begin = 0 if last is None else found[last][1] + 1
        end = len(text.words) if first is None else found[first][0]
        if memory.missing(last, first, max(0, end - begin)) is None:
            continue
        before = last is not None and text.quote(*found[last])
        if before and memory.lines[last]["texto"].endswith("?"):
            after = f" Lo siguiente que suena es {text.quote(*found[first])}." if first is not None else ""
            rows.append(_finding(text, "confuso", True, found[last], f"Preguntan {before} y nadie contesta.{after}"))
        else:
            rows.append(_finding(text, "confuso", True, found[first], f"{text.quote(*found[first])}: no sé a qué viene."
                                 + (f" Justo antes sonaba {before}." if before else "")))
    if "digresion" in spans:
        rows.append(_finding(text, "sobra", True, spans["digresion"],
                             f"Desde {text.quote(*spans['digresion'])} hablan de algo que nadie retoma."))
    if first := _again(spans):
        rows.append(_finding(text, "sobra", False, spans["repeticion"], "Esto ya lo habían contado.", first))
    parts = list(spans.values())[:8] or [(0, text.ends[0])]
    return {"retell": " ".join(f"Alguien dice {text.quote(*span)}." for span in parts), "findings": rows}


def _pause_reading(prompt, memory):
    """Discute las pausas con el mismo criterio con el que `_pauses` las propone."""
    asked, rows = [v for v in _json(prompt) if isinstance(v, dict) and "decision" in v], []
    if not asked:
        raise Unreadable("La petición no trae ninguna pausa.")
    for (before, after), group in groupby(asked, key=lambda p: (p["antes"].split(), p["despues"].split())):
        group, around = list(group), memory.around(memory.hear([*before, *after]), len(before))
        # Con algo dicho al lado, no reconocerlo no es estar al principio ni al final.
        known = [p for a, b, p in memory.silences if around and (a == around[0] and (a is not None or not before)
                                                                 or b == around[1] and (b is not None or not after))]
        for row, pause in zip(group, _match([p["segundos"] for p in group], known), strict=True):
            now, asks = row["decision"], bool(before) and before[-1].endswith("?")
            if pause:
                wanted = SILENCES.get(pause["tipo"], "keep")
            elif row["tipo"] == "protegida":
                continue
            else:
                wanted = "keep" if asks and row["tipo"] == "dudosa" else "tighten"
            if (now == "keep") == (wanted == "keep"):
                continue  # Quitar o acortar un silencio que no hace nada es cuestión de gusto.
            wanted = "tighten" if wanted == "remove" and row["tipo"] == "protegida" else wanted
            note = "Hace algo y sin él se pierde." if wanted == "keep" else "Nadie hace nada con ese silencio."
            place = f"detrás de «{' '.join(before[-6:])}»" if before else f"antes de «{' '.join(after[:6])}»"
            rows.append({"id": row["id"], "action": wanted, "note": f"{note} Va {place}."})
    return {"findings": rows}


# ---- shorts ----
def _ideas(text, memory, low, high, quota, banned, *, rough=False):
    """[(tema, primera, última)]. Con `rough`, la respuesta corta llega sin su pregunta."""
    found = memory.hear(w.text for w in text.words)
    spans, ideas, banned = memory.topics(found), [], set(banned)
    others = sorted(spans.keys() - SHORTS.keys(), key=lambda t: spans[t][0] - spans[t][1])
    wanted = [(t, *spans[t]) for t in [*(t for t in SHORTS if t in spans), *others]]
    if not memory.lines:
        starts = [text.opening(len(text.words) * k // quota) for k in range(quota)]
        wanted = [("", i, next(e for e in text.ends if e >= i)) for i in dict.fromkeys(starts)]
    for topic, i, j in wanted[:quota]:
        if rough and topic == "respuesta_corta":
            i = next((e + 1 for e in text.ends if i <= e < j), i)
            place = None if any(w.n in banned for w in text.words[i:j + 1]) else (i, j)
        else:
            place = text.fit(i, j, low, high, banned)
        if place:
            ideas.append((topic, *place))
            banned |= {w.n for w in text.words[place[0]:place[1] + 1]}
    return ideas


def _described(text, topic, i, j):
    hook = text.say(i, min(j, i + 7))
    title = hook.rstrip(" .,;:")
    plain_idea = "interesante", 0, title, f"Lo que cuenta desde «{title}»", "Se entiende sin conocer el episodio.", "Desarrollo"
    tone, _, title, angle, why, role = SHORTS.get(topic, plain_idea)
    return {"title": title, "angle": angle, "hook": hook, "tone": tone, "why": why, "reorder_reason": "",
            "segments": [{"first": text.words[i].n, "last": text.words[j].n, "role": role}]}


def _taken(data):
    """Los números de palabra que no se pueden usar."""
    ranges = [*data["ya_decididos"], *(r for z in data["zonas"] if z["use"] == "prohibida" for r in z["ranges"])]
    return {n for a, b in ranges for n in range(a, b + 1)}


def _explore(prompt, memory):
    data, quota = _data(prompt, "segundos_por_pieza"), re.search(r"unos (\d+) candidatos", prompt)
    text = Text(prompt, data["voces"])
    if back := memory.gone & memory.topics(memory.hear(w.text for w in text.words)).keys():
        raise Unreadable(f"La petición trae algo que el episodio ya no tiene: {', '.join(sorted(back))}.")
    if not quota or "Recibes la parte" not in prompt and text.words[0].n != 1:
        raise Unreadable("La petición no dice cuántos candidatos quiere o no trae el episodio desde el principio.")
    ideas = _ideas(text, memory, *data["segundos_por_pieza"], int(quota[1]), _taken(data), rough=True)
    return {"candidates": [_described(text, *idea) for idea in ideas],
            "notes": "Hay historias con remate y alguna postura clara."}


def _blind(prompt, memory):
    reviews = []
    for name, _, said in _pieces(prompt):
        words = re.sub(r"\[[^\]]*\]| / ", " ", said).split()
        known = {memory.topic(line) for line in memory.hear(words)} & SHORTS.keys()
        row = {"id": name, "retell": f"Alguien cuenta esto: «{' '.join(words[:12])}…»", "understood": True,
               "hooks": True, "lively": True, "closes": True, "distorts": False, "missing": "",
               "critique": "Se entiende sola y termina bien.", "verdict": "publicar",
               "score": max((SHORTS[t][1] for t in known), default=80)}
        if memory.lines and not known:
            row.update(lively=False, verdict="descartar", score=40, critique="Es correcta, pero no me quedaría a verla.")
        elif orphan(words[0]):
            row.update(understood=False, verdict="corregir", score=45, critique="Hay una buena respuesta y no sé a qué.",
                       missing=f"Falta la pregunta a la que responde «{' '.join(words[:3])}»")
        elif words[-1].endswith("?"):
            row.update(closes=False, verdict="corregir", score=50, critique="Se queda a medias.",
                       missing="Falta la respuesta a la última pregunta.")
        reviews.append(row)
    return {"reviews": reviews}


def _fix(prompt, memory):
    data = _data(prompt, "segundos_por_pieza")
    text, (low, high) = Text(prompt, data["voces"]), data["segundos_por_pieza"]
    rows = next((v for v in _json(prompt) if isinstance(v, list) and v and "no_cumple" in v[0]), None)
    if rows is None:
        raise Unreadable("La petición no trae las piezas que hay que corregir.")
    place, pieces = {w.n: k for k, w in enumerate(text.words)}, []
    for row in rows:
        ends = [place.get(s[side]) for s in row["segments"] for side in ("first", "last")]
        if None in ends:
            raise Unreadable(f"La pieza {row['id']} usa palabras que no están en el texto.")
        i, j = min(ends), max(ends)
        if orphan(text.words[i].text):
            i = text.opening(i)
        if text.words[j].text.endswith("?"):
            j = next((e for e in text.ends if e > j), j)
        dull = row["a_ciegas"] and any("enganchan" in why for why in row["a_ciegas"]["falla"])
        span = None if dull or not text.whole(i, j) else text.fit(i, j, low, high, _taken(data))
        fixed = _described(text, "", *(span or (i, j)))
        fixed.update({k: row[k] for k in ("title", "angle", "tone")}, why="Ahora se entiende sin conocer el episodio.")
        if span:
            fixed["segments"][0]["role"] = row["segments"][0]["role"]
        else:
            fixed["segments"] = row["segments"]
        note = "Empieza donde se entiende y dura lo pedido." if span else "No da para una pieza que se sostenga."
        pieces.append({"id": row["id"], "action": "corregir" if span else "descartar", "note": note, **fixed})
    return {"pieces": pieces}


def _choose(prompt, memory):
    limits = re.search(r"Elige entre (\d+) y (\d+)", prompt)
    if not limits:
        raise Unreadable("La petición no dice cuántas piezas quiere.")
    few, many = map(int, limits.groups())
    chosen, discarded, clashes = [], [], set()
    for name, head, body in sorted(_pieces(prompt), key=lambda p: -int(re.search(r"nota (\d+)", p[1])[1])):
        idea = re.search(r"^Idea: (.+)", body, re.M)
        if name in clashes or len(chosen) == many:
            discarded.append({"id": name, "cause": "repetida" if name in clashes else "más floja",
                              "reason": "Hay otra mejor."})
            continue
        chosen.append({"id": name, "score": int(re.search(r"nota (\d+)", head)[1]),
                       "reason": idea[1] if idea else "Se sostiene sola."})
        if shared := re.search(r"^Comparte palabras con (.+?)\. Elige", body, re.M):
            clashes |= set(shared[1].split(", "))
    shortfall = "El resto del episodio no da para más piezas que se sostengan solas." if len(chosen) < few else ""
    return {"chosen": chosen, "discarded": discarded, "shortfall": shortfall,
            "summary": "Van primero las que enganchan desde la primera frase."}


# ---- carriles de la ventana de IA ----
def _zones(prompt, memory):
    data = _data(prompt, "pass_instruction")
    text, items = Text(prompt, data["voices"]), []
    for zone in data["zones"]:
        a, b = zone["ranges"][0]["t_ini"], zone["ranges"][0]["t_fin"]
        inside = [w for w in text.words if a <= w.at <= b] or [min(text.words, key=lambda w: abs(w.at - a))]
        items.append({"zone_id": zone["item_id"], "first": inside[0].n, "last": inside[-1].n,
                      "title": zone.get("label") or "Zona",
                      "reason": "Este pasaje se entiende solo y aporta algo que no está en otra parte."})
    return {"summary": "He leído cada zona y propongo qué hacer con ella.", "items": items}


def _lane(prompt, memory):
    data = _data(prompt, "pass_instruction")
    text, options = Text(prompt, data["voices"]), data["options"]
    taken = [r for z in data["zones"] if z["state"] == "disabled" for r in z["ranges"]]
    taken += [r for item in data["lane"] if item["fixed"] for r in item["ranges"]]
    banned = {w.n for w in text.words for r in taken if r["t_ini"] - 1 <= w.at <= r["t_fin"] + 1}
    low, high, count = (options[k] for k in ("min_clip_seconds", "max_clip_seconds", "minimum_clips"))
    ideas = _ideas(text, memory, low, high, count, banned)
    rows = [_described(text, *idea) for idea in ideas]
    return {"summary": "Propongo los momentos que se entienden solos.",
            "items": [{"reason": r["why"], **{k: r[k] for k in ("title", "reorder_reason", "segments")}} for r in rows]}


ANSWERS = {
    "podcast": _podcast, "podcast_review": _podcast_review, "continuity": _continuity,
    "shorts_explore": _explore, "shorts_blind": _blind, "shorts_fix": _fix, "shorts_choose": _choose,
    "critic_thread": _thread, "critic_excess": _excess, "critic_essential": _essential,
    "critic_blind": _blind_reading, "critic_pauses": _pause_reading,
    "zones": _zones, "shorts_lane": _lane,
    "shorts_lane_review": lambda prompt, memory: {"approved": True, "note": "Cada pieza se entiende sola."},
}
# El campo que solo pide cada encargo.
FIELDS = {"candidates": "shorts_explore", "reviews": "shorts_blind", "pieces": "shorts_fix", "chosen": "shorts_choose",
          "changes": "podcast_review", "issues": "continuity", "approved": "shorts_lane_review"}
# Lo primero que puede señalar cada analista.
CRITICS = {"tema": "critic_thread", "digresion": "critic_excess", "imprescindible": "critic_essential",
           "confuso": "critic_blind"}


def kind_of(schema):
    """Qué se pide, según los campos de la respuesta. Nunca según el orden de las consultas."""
    fields = schema["properties"]
    if "findings" in fields:
        row = fields["findings"]["items"]["properties"]
        kind = "critic_pauses" if "id" in row else CRITICS.get(row["type"]["enum"][0])
    elif "items" in fields:
        item = fields["items"]["items"]["properties"]
        return "zones" if "zone_id" in item else "shorts_lane" if "segments" in item else "podcast"
    else:
        kind = next((kind for field, kind in FIELDS.items() if field in fields), None)
    if not kind:
        raise Unreadable(f"No sé responder a una consulta con estos campos: {', '.join(fields)}.")
    return kind


_TYPES = {"string": str, "boolean": bool, "integer": int, "array": list, "object": dict}


def _check(value, schema, where="la respuesta"):
    """Las cuentas reales no dejan pasar una respuesta que no cumple el esquema."""
    if type(value) is not _TYPES[schema["type"]] or value not in schema.get("enum", [value]):
        raise Unreadable(f"La simulación no cumple el esquema en {where}: {value!r}")
    if schema["type"] == "array":
        for row in value:
            _check(row, schema["items"], where)
    elif schema["type"] == "object":
        if value.keys() != schema["properties"].keys():
            raise Unreadable(f"La simulación no tiene los campos de {where}: {', '.join(schema['properties'])}")
        for key, row in value.items():
            _check(row, schema["properties"][key], key)


# ---- la puerta ----
class Fake:
    def __init__(self, truth=None, *, delay=0.0, models=None, connected=True, gone=()):
        if isinstance(truth, (str, Path)):
            truth = json.loads(Path(truth).read_text(encoding="utf-8"))
        self.memory = Memory(truth or {"frases": [], "pausas": []})
        self.delay, self.connected, self.gone = delay, connected, gone
        self.models = copy.deepcopy(MODELS if models is None else models)
        self.calls, self.launches, self.unreadable = [], [], []
        self._failures, self._answers, self._saved = {}, {}, []

    @property
    def gone(self):
        return self.memory.gone

    @gone.setter
    def gone(self, topics):
        self.memory.gone = set(topics)

    def install(self):
        for agent, module in ai_agents.TRANSPORTS.items():
            for name, function in {"ask": partial(self._ask, agent), "models": partial(self._models, agent),
                                   "login": partial(self._login, agent), "binary": self._closed,
                                   "_check_login": self._closed}.items():
                if hasattr(module, name):
                    self._saved.append((module, name, getattr(module, name)))
                    setattr(module, name, function)
        return self

    def remove(self):
        while self._saved:
            setattr(*self._saved.pop())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.remove()

    def fail(self, kind, error=None, times=1):
        """Las próximas `times` consultas de ese tipo fallan con `error`, un texto o una excepción."""
        error = ValueError(error) if isinstance(error, str) else error
        self._failures.setdefault(self._kind(kind), []).extend([error] * times)

    def answer(self, kind, function, times=1):
        """Las próximas `times` respuestas son `function(petición)`. Con `times=None`, todas."""
        self._answers[self._kind(kind)] = [function, times]

    def reply(self, kind, prompt):
        """Lo que respondería la simulación. Sirve para cambiar solo una parte desde `answer`."""
        try:
            return ANSWERS[self._kind(kind)](_AGAIN.split(prompt)[0], self.memory)
        except (LookupError, TypeError, AttributeError) as error:  # Falta un dato que la petición siempre trae.
            raise Unreadable(f"No se entiende la petición de {kind}: {error!r}") from error

    @staticmethod
    def _kind(kind):
        if kind not in ANSWERS:
            raise ValueError(f"No hay consultas de tipo «{kind}». Hay: {', '.join(ANSWERS)}.")
        return kind

    def _closed(self, *_, **__):
        self.launches.append("".join(traceback.format_stack(limit=6)[:-1]))
        raise Unreadable("Con la IA simulada no se lanza ningún programa de las cuentas.")

    def _account(self, agent):
        if not (self.connected if isinstance(self.connected, bool) else agent in self.connected):
            raise LoginRequired(SIGNED_OUT[agent])

    def _models(self, agent):
        self._account(agent)
        if not self.models.get(agent):
            raise ValueError(NO_CATALOG[agent])
        return copy.deepcopy(self.models[agent])

    def _login(self, agent, cancel):
        if cancel.wait(self.delay):
            raise LoginRequired("Inicio de sesión cancelado.")
        self.connected = True if isinstance(self.connected, bool) else {*self.connected, agent}

    def _ask(self, *args, **kwargs):
        try:
            return self._turn(*args, **kwargs)
        except Unreadable as error:
            self.unreadable.append(str(error))
            raise

    def _turn(self, agent, folder, prompt, schema, model, effort, cancel, *, progress=None):
        def emit(kind, text):
            if progress and not cancel.is_set():
                progress(Update(kind, text))

        if cancel.is_set():
            raise InterruptedError("Cancelado")
        if len(prompt.encode()) > PROMPT_LIMIT[agent]:
            raise ValueError(TOO_LONG)
        self._account(agent)
        started, kind = time.monotonic(), kind_of(schema)
        call = {"kind": kind, "agent": agent, "model": model, "effort": effort, "prompt": prompt,
                "answer": None, "seconds": 0.0}
        self.calls.append(call)  # Sin respuesta si falla o se cancela.
        try:
            catalog = self.models.get(agent, {})
            if effort not in catalog.get(claude_local.variant(catalog, model) if agent == "claude" else model, ()):
                raise ValueError(NO_MODEL[agent])
            emit("started", f"Turno iniciado en {ai_agents.NAMES[agent]}")
            if cancel.wait(self.delay):
                raise InterruptedError("Cancelado")
            if self._failures.get(kind):
                raise self._failures[kind].pop(0) or ValueError(BUSY[agent])
            function, times = self._answers.get(kind, (None, None))
            if function and times:
                self._answers[kind][1] -= 1
            answer = function(prompt) if function and times != 0 else self.reply(kind, prompt)
            _check(answer, schema)
            if cancel.is_set():
                raise InterruptedError("Cancelado")
        finally:
            call["seconds"] = round(time.monotonic() - started, 3)
        call["answer"] = copy.deepcopy(answer)
        emit("completed", "Respuesta recibida")
        return answer


def install(truth=None, **options):
    """Pone la IA simulada en lugar de las cuentas hasta `remove()`. Admite delay, models, connected y gone."""
    return Fake(truth, **options).install()
