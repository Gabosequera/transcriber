"""El episodio como lo lee un agente: líneas numeradas, referencias que no cambian de sitio y páginas.

Puro: recibe lo que hay y devuelve texto y números. Las palabras se cuentan desde 1 en el orden de
`premiere_json.words`, y una referencia sale de lo que señala, nunca de su posición en una lista. Es también el único
sitio donde se pasa de los valores que guarda la app a los que ve el agente.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left, bisect_right
from typing import NamedTuple

import premiere_json as cep
from editorial_trims import kept_segments, merge_intervals
from timeline_ai import voice_key

WORDS = 25  # Por línea, como mucho.
AROUND = 12  # Palabras que se conservan a cada lado de un corte: lo que se enseña y de lo que depende un juicio.

ACTIONS = {"remove": "quitar", "tighten": "acortar", "keep": "conservar"}
KINDS = {"dead": "muerta", "doubtful": "dudosa", "protected": "protegida"}
PACES = {"calm": "tranquilo", "balanced": "normal", "lively": "agil", "none": "sin_tocar"}
STATES = {"proposed": "propuesto", "accepted": "aceptado", "disabled": "descartado"}


def inside(table, value):
    """El valor que guarda la app para el que usa el agente."""
    return next(key for key, shown in table.items() if shown == value)


def digest(*parts, size=12):
    text = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:size]


def ref(kind, *parts):
    """`w200-267` para un corte. Lo demás, `aviso:3fa2c1`: la huella de lo que dice y de dónde lo dice."""
    return "w{}-{}".format(*parts) if kind == "corte" else f"{kind}:{digest(*parts, size=6)}"


def clock(t):
    minutes, seconds = divmod(int(t), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def length(value):
    return f"{value:.1f}".replace(".", ",")


# ---- lo que queda ----
def remaining(index, cuts, total):
    """[bool] por palabra de `index`: si se sigue oyendo. Es la regla con la que se lee la continuidad.

    Acortar una pausa no toca lo que se dice, salvo que alguien la haya estirado sobre una palabra."""
    spans = merge_intervals((c["t_ini"], c["t_fin"]) for c in cuts if c["enabled"]
                            and (not c.get("pause") or index.inside(c["t_ini"], c["t_fin"])))
    said = {w["word_id"] for rows in cep.heard(index, kept_segments(spans, 0.0, total, min_keep=0)) for w in rows}
    return [w["word_id"] in said for w in index.rows]


def removed(index, kept, a, b):
    """(primera, última) palabra que se va con el corte [a, b], o None si no se lleva ninguna entera."""
    low = bisect_left(index.starts, a - cep.MAX_WORD_SECONDS)
    gone = [n for n, w in enumerate(index.rows[low:bisect_left(index.starts, b)], low + 1)
            if not kept[n - 1] and a <= w["t_ini"] + min(w["t_fin"] - w["t_ini"], cep.VOICED) / 2 <= b]
    return (gone[0], gone[-1]) if gone else None


def beside(numbers, first, last, count):
    """Las `count` palabras que quedan antes de `first` y después de `last`. `numbers` son las que quedan."""
    i, j = bisect_left(numbers, first), bisect_right(numbers, last)
    return numbers[max(0, i - count):i], numbers[j:j + count]


def said(words, numbers):
    return " ".join(words[n - 1]["text"].strip() for n in numbers)


def brief(words, first, last, count=AROUND):
    """Un pasaje entero, o cómo empieza y cómo acaba si es largo."""
    if last - first < 2 * count:
        return said(words, range(first, last + 1))
    return said(words, range(first, first + count)) + " … " + said(words, range(last - count + 1, last + 1))


class Program:
    """Lo que queda del episodio con unos cortes y cómo se nombra cada sitio. Con otros cortes se hace otro.

    `cuts` son filas con `t_ini`, `t_fin`, `enabled` y, si acortan una pausa, `pause`."""

    def __init__(self, words, index, cuts, duration):
        self.words, self.index, self.duration = words, index, duration
        self.spans = merge_intervals((c["t_ini"], c["t_fin"]) for c in cuts if c["enabled"])
        self.seconds = round(duration - sum(b - a for a, b in self.spans), 3)
        self.kept = remaining(index, cuts, duration)
        self.numbers = [n for n, stays in enumerate(self.kept, 1) if stays]
        self.content = digest([words[n - 1]["word_id"] for n in self.numbers])

    def name(self, a, b, key):
        """(referencia, primera, última) del corte [a, b]. Sin palabras enteras lleva su `key` y un tramo vacío."""
        if gone := removed(self.index, self.kept, a, b):
            return ref("corte", *gone), *gone
        n = bisect_left(self.index.starts, a) + 1
        return key, n, n - 1

    def sides(self, first, last, count=AROUND):
        return beside(self.numbers, first, last, count)

    def base(self, first, last):
        """De qué depende un juicio: los límites del corte y lo que se oye a cada lado."""
        return digest(first, last, [self.words[n - 1]["word_id"] for side in self.sides(first, last) for n in side])

    def inside(self, a, b):
        """Las palabras que empiezan entre `a` y `b` o, si no hay ninguna, la anterior y la siguiente."""
        i, j = bisect_left(self.index.starts, a), bisect_left(self.index.starts, b)
        return (i + 1, j) if j > i else (max(1, i), min(len(self.words), i + 1))

    def around(self, a, b):
        """La última palabra que empieza antes de `a` y la primera que empieza desde `b`."""
        return max(1, bisect_left(self.index.starts, a)), min(len(self.words), bisect_left(self.index.starts, b) + 1)

    def marks(self, cuts, pauses):
        """{palabra que queda: lo que hay justo antes}. `cuts` son (referencia, última) y `pauses`, (palabra, texto)."""
        result = {}
        for n, text in sorted([*((last + 1, f"‖{name}‖") for name, last in cuts), *pauses]):
            i = bisect_left(self.numbers, n)
            result.setdefault(self.numbers[i] if i < len(self.numbers) else len(self.words) + 1, []).append(text)
        return {n: " ".join(texts) for n, texts in result.items()}


# ---- líneas y páginas ----
class Line(NamedTuple):
    key: str  # Huella de sus palabras y su voz. No cambia si se corta en otro sitio.
    first: int
    last: int
    text: str

    @property
    def mark(self):
        return str(self.first)

    @property
    def size(self):
        return len(self.text) + 1


class Row(NamedTuple):
    mark: str  # Por dónde sigue la página siguiente si esta fila es la primera que no cabe.
    data: dict | None  # Lo que va en `datos`.
    quoted: dict  # Lo que va en `ajeno`.

    @property
    def size(self):
        return sum(len(json.dumps(part, ensure_ascii=False)) for part in (self.data, self.quoted) if part) + 1


def lines(words, kept=None, marks=None, *, voices=None, numbered=False):
    """[Line] por turno de voz. Se parten sobre el texto entero, así que un corte solo cambia las líneas que toca.

    `kept` dice qué palabras quedan y `marks`, {número: texto} que va justo antes de esa palabra."""
    marks, voices, result, group, voice, size = marks or {}, voices or {}, [], [], None, 0

    def close():
        if not group:
            return
        parts = []
        for n in group:
            if n in marks:
                parts.append(marks[n])
            text = words[n - 1]["text"].strip()
            parts.append(f"{n}:{text}" if numbered else text)
        first = words[group[0] - 1]
        result.append(Line(digest(voice, [words[n - 1]["text"].strip() for n in group]), group[0], group[-1],
                           f"{group[0]} · {clock(first['t_ini'])} · {voices.get(voice, voice)}: {' '.join(parts)}"))

    for n, word in enumerate(words, 1):
        who = voice_key(word)
        if who != voice or size == WORDS:
            close()
            group, voice, size = [], who, 0
        size += 1
        if kept is None or kept[n - 1]:
            group.append(n)
    close()
    if result and (end := marks.get(len(words) + 1)):
        result[-1] = result[-1]._replace(text=f"{result[-1].text} {end}")
    return result


def paginate(rows, limit, cursor=None, *, shown=None, most=None):
    """(filas que caben, cursor de la siguiente página o None). Siempre va al menos una.

    `rows` son todas, también las que `shown` esconde: así lo leído o juzgado entre dos páginas no mueve el cursor."""
    start, page, size = _start(rows, cursor), [], 0
    for row in rows[start:]:
        if shown and not shown(row):
            continue
        size += row.size
        if page and (size > limit or len(page) == most):
            return page, row.mark
        page.append(row)
    return page, None


def _start(rows, cursor):
    if cursor is None:
        return 0
    found = next((i for i, row in enumerate(rows) if row.mark == cursor), None)
    if found is None and cursor.isdigit():  # Cambiaron los cortes, pero la palabra sigue en su sitio.
        found = next((i for i, row in enumerate(rows) if isinstance(row, Line) and row.last >= int(cursor)), None)
    if found is None:
        raise ValueError("Ese cursor ya no vale. Lee otra vez desde el principio.")
    return found


# ---- cámaras ----
def _shared(one, other):
    """Lo que tienen en común dos listas de tramos ordenadas y sin solaparse."""
    result, j = [], 0
    for a, b in one:
        while j < len(other) and other[j][1] <= a:
            j += 1
        k = j
        while k < len(other) and other[k][0] < b:
            result.append((max(a, other[k][0]), min(b, other[k][1])))
            k += 1
    return result


def visible(activity, shots, cameras, cuts):
    """Parte del tiempo en que se ve a quien habla, de 0 a 1. None si no hay planos o nadie a quien ver.

    No cuentan las voces que la persona dejó fuera de todas las cámaras."""
    if not shots:
        return None
    kept = kept_segments(merge_intervals(cuts), 0.0, shots[-1].t_fin, min_keep=0)
    talked = seen = 0.0
    for voice in sorted({v for camera in cameras for v in camera}):
        runs = _shared(merge_intervals(activity.get(voice, ())), kept)
        there = merge_intervals((s.t_ini, s.t_fin) for s in shots
                                if s.camera < len(cameras) and voice in cameras[s.camera])
        talked += sum(b - a for a, b in runs)
        seen += sum(b - a for a, b in _shared(runs, there))
    return seen / talked if talked else None


# ---- lo que leen los analistas ----
def material(kind, words, kept=None, *, voices=None, seconds=0.0, now=None, pace="", long=0.0, pauses=()):
    """Lo que recibe `agent_critics.run`.

    En `programa` las palabras y el reloj, que da `now`, empiezan de cero: con los originales se verían los cortes.
    En `pausas`, cada fila trae las dos palabras que la rodean en `between`."""
    numbers = [n for n in range(1, len(words) + 1) if kept is None or kept[n - 1]]
    if kind == "pausas":
        rows = []
        for pause in pauses:
            left, right = beside(numbers, pause["between"][0] + 1, pause["between"][1] - 1, 20)
            rows.append({**{k: v for k, v in pause.items() if k != "between"},
                         "before": said(words, left), "after": said(words, right)})
        return {"pace": pace, "long": long, "pauses": rows}
    now, text, voice = now or (lambda t: t), [], None
    for i, n in enumerate(numbers, 1):
        word = words[n - 1]
        # El reloj en cada cambio de voz y cada ocho palabras permite estimar las duraciones.
        if voice_key(word) != voice or (i - 1) % 8 == 0:
            voice = voice_key(word)
            text.append(f"\n[{round(now(word['t_ini']), 1)}s {voice}]")
        text.append(f"{i}:{word['text'].strip()}")
    used = {voice_key(words[n - 1]) for n in numbers}
    return {"text": " ".join(text).strip(), "numbers": numbers, "seconds": seconds,
            "voices": {key: name for key, name in (voices or {}).items() if key in used}}


def shortened(cuts):
    """`now` de `material`: de segundos de Fuente a segundos del programa."""
    spans = merge_intervals(cuts)
    starts, gone = [a for a, _ in spans], [0.0]
    for a, b in spans:
        gone.append(gone[-1] + b - a)

    def now(t):
        i = bisect_right(starts, t)
        return t - gone[i] + (max(0.0, spans[i - 1][1] - t) if i else 0.0)

    return now


def repeated(spans):
    """[los otros que usan el mismo material] de cada uno. Medio segundo en común es el margen de un borde."""
    result = [[] for _ in spans]
    for i, one in enumerate(spans):
        for j, other in enumerate(spans[:i]):
            if sum(b - a for a, b in _shared(merge_intervals(one), merge_intervals(other))) > 0.5:
                result[i].append(j)
                result[j].append(i)
    return result
