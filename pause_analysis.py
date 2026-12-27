"""Pausas con intención: la app mide el silencio, la IA decide qué hacer y la app valida.

Una pausa es un tramo en el que no suena NINGÚN micro frente a su propio ruido de fondo. Los tiempos
de las palabras solo dicen dónde mirar: el final de la voz, los golpes y las risas que nadie anotó se
miden en el audio. Todo corte cae dentro de ese silencio comprobado, así que no puede tocar un sonido.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import premiere_json as cep
from editorial_io import atomic_write_json, digest_json, finite_time, read_json
from timeline_ai import laughter, voice_key

SCHEMA = "editorial-pauses/1"
RULES = 1  # Reglas de la medición. Al cambiarlas, las mediciones guardadas se repiten.


class Pace(NamedTuple):
    notice: float  # s. Por debajo, la pausa ni se enseña.
    short: float  # s. Por debajo es una pausa natural.
    long: float  # s. Desde aquí pesa, si no cumple una función.
    least: float  # s. Lo mínimo que se deja sin que suene a corte.
    low: float  # s. Al acortar se deja entre `low` y `high`...
    high: float
    scale: float  # ...según las veces que se quiera el hueco típico de alrededor.


# Entre frases se respira de 0,3 a 0,6 s y desde 1 s un silencio en conversación ya se nota.
PACES = {
    "calm": Pace(1.2, 1.5, 2.4, 0.45, 0.70, 1.30, 1.6),
    "balanced": Pace(0.9, 1.1, 1.7, 0.35, 0.50, 0.90, 1.2),
    "lively": Pace(0.7, 0.8, 1.2, 0.28, 0.35, 0.60, 0.9),
}
ACTIONS = ("remove", "tighten", "keep")
MIN_CUT = 0.2  # s. Menos no se nota y añade un empalme.
AFTER_VOICE = 0.6  # Parte de lo que se deja que va tras la voz: su cola pide más sitio que el ataque siguiente.

# ---- sonido ----
FRAME = 0.010  # s. Un golpe de 15 ms no se diluye en el silencio que lo rodea.
BLOCK, AROUND = 50, 30  # El piso se estima cada 0,5 s con los 15 s de antes y los 15 s de después.
MUTE = -90.0  # dBFS. Silencio digital.
STEADY = 6.0  # dB. Un ruido de fondo varía menos que esto. La música y la voz, más.
JOIN = 0.3  # s. Sonidos más juntos son el mismo: la oclusión de una consonante no es una pausa.
LAUGH_PAD = 0.25  # s. El detector de risa no marca bien los bordes.
TAIL = 1.0  # s. Lo que suena pegado a la voz es su cola o su respiración. Si dura más, es otra cosa.
UNKNOWN = 0.25  # s. Un sonido sin transcribir más largo que un golpe puede ser una reacción.

# ---- contexto ----
NEAR_LAUGH = 1.5  # s
WEIGHTY = 4  # Palabras de una pregunta de verdad. «¿No?» y «¿sabes?» son muletillas.
BRIEF_REPLY = 4  # Palabras
MOVED = 1.5  # Desviaciones típicas de intensidad o activación en una respuesta con emoción.
CLOSED = (".", "!", "?", "…")
TYPICAL = 0.45  # s. Hueco entre frases si alrededor no hay datos.


class Sound:
    """Pico de un micro cada 10 ms, con el ruido de fondo de cada momento y lo que sobresale de él."""

    def __init__(self, levels, hop, spoken=()):
        self.levels, self.hop = levels, hop
        inside = np.zeros(len(levels) + 1, dtype=np.int32)
        for a, b in spoken:
            inside[min(len(levels), int(a / hop))] += 1
            inside[min(len(levels), int(b / hop))] -= 1
        voice = levels[np.cumsum(inside[:-1]) > 0]
        voice = float(np.percentile(voice, 90)) if len(voice) >= 100 else -20.0
        audible = min(-50.0, max(-70.0, voice - 45))  # Lo que no se oye junto a esa voz no protege nada.
        self.floor, spread = _floor(levels, voice)
        self.threshold = np.maximum(self.floor + np.clip(spread + 6, 8, 15), audible)
        # Una voz lejana apenas sobresale en cada ventana, pero lo hace de forma sostenida.
        murmur = np.maximum(self.floor + np.clip(spread + 2, 6, 12), audible - 6)
        smooth = np.convolve(np.pad(levels, (5, 4), mode="edge"), np.full(10, 0.1), "valid")
        n = len(levels)
        active = (levels > np.repeat(self.threshold, BLOCK)[:n]) | (smooth > np.repeat(murmur, BLOCK)[:n])
        edges = np.flatnonzero(np.diff(np.concatenate(([False], active, [False]))))
        self.runs = [(a * hop, b * hop) for a, b in edges.reshape(-1, 2).tolist()]

    def between(self, a, b):
        """Pico, piso y umbral de un tramo."""
        first = min(len(self.levels) - 1, max(0, int(a / self.hop + 1e-6)))
        last = max(first + 1, math.ceil(b / self.hop - 1e-6))
        blocks = slice(first // BLOCK, (min(last, len(self.levels)) - 1) // BLOCK + 1)
        return {"peak_dbfs": round(float(self.levels[first:last].max()), 1),
                "floor_dbfs": round(float(self.floor[blocks].min()), 1),
                "threshold_dbfs": round(float(self.threshold[blocks].min()), 1)}


def _rank(rows, q):
    """Cuantil de cada fila sin contar los infinitos. Una fila sin valores da infinito."""
    rows = np.sort(rows, axis=1)
    count = np.isfinite(rows).sum(axis=1)
    return rows[np.arange(len(rows)), (q * np.maximum(count - 1, 0)).astype(int)], count


def _floor(levels, voice):
    """Ruido de fondo y variación normal de cada medio segundo.

    El piso puede cambiar de golpe, por ejemplo al encender un ventilador. Por eso se mira a cada lado
    por separado y vale el más alto que explique lo que se oye en ese momento. Un micro apagado no
    tiene piso: ni baja el de los ratos en que funciona ni deja pasar un sonido suelto como ruido."""
    n = math.ceil(len(levels) / BLOCK)
    grid = np.pad(levels, (0, n * BLOCK - len(levels)), mode="edge").reshape(n, BLOCK)
    grid = np.where(grid > MUTE, grid, np.inf)
    (low, count), (high, _) = _rank(grid, 0.2), _rank(grid, 0.95)
    low, high = (np.where(count >= BLOCK * 0.2, x, MUTE) for x in (low, high))
    size, i = min(AROUND, n), np.arange(n)
    lows, spreads = sliding_window_view(low, size), sliding_window_view(high - low, size)
    base = np.percentile(lows, 20, axis=1)
    noise, _ = _rank(np.where(lows <= base[:, None] + 4, spreads, np.inf), 0.1)  # Los ratos más limpios.
    left, right = np.maximum(i - size + 1, 0), np.minimum(i, n - size)
    louder = np.where(base[left] >= base[right], left, right)
    softer = left + right - louder
    fits = base[louder] <= low + 3
    floor = np.where(fits, base[louder], np.minimum(base[softer], low))
    spread = np.where(fits, noise[louder], noise[softer])
    works = floor > MUTE + 1
    if works.any():  # Lo que suena casi como la voz o varía mucho, como la música, no es fondo por mucho que dure.
        usual = np.median(floor[works])
        limit = np.where(spread > STEADY, usual + 8, max(usual, voice - 20))
        floor = np.where(works, np.minimum(floor, limit), floor)
    around = sliding_window_view(np.pad(np.where(works, floor, np.inf), 2, mode="edge"), 5).min(axis=1)
    return np.where(works, around, MUTE), spread


def listen(path, spoken=(), *, cancel=None, progress=None):
    """Mide un micro leyendo el archivo por bloques de 30 s. `spoken` son los ratos de su voz."""
    import soundfile as sf

    rows, read = [], 0
    try:
        with sf.SoundFile(str(path)) as source:
            step = max(1, round(source.samplerate * FRAME))
            for block in source.blocks(step * 3000, dtype="float32", always_2d=True):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("análisis de pausas cancelado")
                read += len(block)
                if len(block) % step:
                    block = np.pad(block, ((0, -len(block) % step), (0, 0)), mode="edge")
                frames = block.reshape(-1, step, block.shape[1])
                # De pico a pico: un desplazamiento de continua no parece sonido.
                rows.append((frames.max(axis=1) - frames.min(axis=1)).max(axis=1) / 2)
                if progress:
                    progress(min(1.0, read / max(1, source.frames)))
            hop = step / source.samplerate
    except sf.LibsndfileError as error:
        raise ValueError(f"No se puede leer el audio de «{Path(path).parent.name}». "
                         "Vuelve a preparar las pistas.") from error
    peaks = np.concatenate(rows) if rows else np.zeros(1, dtype=np.float32)
    return Sound(np.maximum(20 * np.log10(np.maximum(peaks, 1e-6)), MUTE), hop, spoken)


# ---- medición ----
def fingerprint(master):
    """Huella de lo dicho y de las risas. Renombrar una voz no la cambia."""
    from editorial_master import excluded_words

    tracks = {tid: [[[w["t_ini"], w["t_fin"], voice_key(w), w["text"]] for w in t["words"]],
                    [[e["t_ini"], e["t_fin"]] for e in t.get("laughter") or []]]
              for tid, t in master["tracks"].items()}
    return digest_json([RULES, master["media"]["duration"], tracks, sorted(excluded_words(master))])


def _spoken(track):
    return [(w["t_ini"], min(w["t_fin"], w["t_ini"] + cep.MAX_WORD_SECONDS)) for w in track["words"]]


def measure(master, audio, *, pace="balanced", cancel=None, progress=None, log=None):
    """Mide y clasifica todas las pausas. `audio` es {track_id: ruta} con el original de cada micro."""
    import medios

    _pace(pace)
    paths = {tid: Path(path) for tid, path in audio.items() if path}
    for tid, track in master["tracks"].items():
        if tid not in paths or not paths[tid].is_file():
            raise ValueError(f"Falta el audio del micro «{track.get('label') or tid}». Vuelve a preparar las pistas.")
    sounds = {}
    for i, (tid, path) in enumerate(sorted(paths.items())):
        if log:
            log(f"Midiendo el silencio del micro {tid}…")
        sounds[tid] = listen(path, _spoken(master["tracks"].get(tid, {"words": []})), cancel=cancel,
                             progress=progress and (lambda f, i=i: progress(0.95 * (i + f) / len(paths))))
    rows = _silences(master, sounds, cancel)
    tracks = {tid: {"floor_dbfs": round(float(np.median(s.floor)), 1),
                    "threshold_dbfs": round(float(np.median(s.threshold)), 1),
                    "audio": {"path": str(paths[tid]),
                              "digest": medios._hash_muestreado(paths[tid], paths[tid].stat().st_size)}}
              for tid, s in sounds.items()}
    analysis = _classify({"schema": SCHEMA, "speech": fingerprint(master),
                          "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "tracks": tracks}, rows, pace)
    if log:
        s = analysis["stats"]
        log(f"Pausas: {s['dead']} de aire muerto, {s['doubtful']} dudosas y {s['protected']} protegidas.")
    if progress:
        progress(1.0)
    return analysis


def _stretches(master, sounds, duration):
    """[(inicio, fin, izquierda, derecha)]: donde no suena nada, con lo que hay a cada lado.

    Cada lado es (tipo, segundos sin transcribir): voz, risa, sonido o el borde del episodio."""
    items = [(a, b, "voice") for t in master["tracks"].values() for a, b in _spoken(t)]
    items += [(max(0.0, a - LAUGH_PAD), b + LAUGH_PAD, "laugh") for a, b in laughter(master)]
    items += [(a, b, "sound") for s in sounds for a, b in s.runs]
    blocks = []  # [inicio, fin, primera voz o risa, última voz o risa]
    for a, b, kind in sorted(items):
        if not blocks or a > blocks[-1][1] + JOIN:
            blocks.append([a, b, None, None])
        block = blocks[-1]
        block[1] = max(block[1], b)
        if kind != "sound":
            block[2] = block[2] or (a, kind)
            block[3] = max(block[3] or (b, kind), (b, kind))

    def side(known, edge, whole):
        extra = abs(edge - known[0]) if known else whole
        return (known[1], 0.0) if known and extra <= TAIL else ("sound", extra)

    result, cursor, left = [], 0.0, ("edge", 0.0)
    for a, b, first, last in blocks:
        result.append((cursor, a, left, side(first, a, b - a)))
        cursor, left = b, side(last, b, b - a)
    return [r for r in [*result, (cursor, duration, left, ("edge", 0.0))] if r[1] > r[0]]


def _silences(master, sounds, cancel=None):
    """Pausas medidas, con su contexto y sin nada que dependa del ritmo elegido."""
    words = cep.words(master)
    if not words:
        return []
    duration = finite_time(master["media"]["duration"], name="Duración")
    starts, laughs = [w["t_ini"] for w in words], laughter(master)
    rhythm, rows, parts = _Rhythm(words), [], {}
    shortest = min(p.notice for p in PACES.values())
    for a, b, left, right in _stretches(master, sounds.values(), duration):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("análisis de pausas cancelado")
        a, b = math.ceil(a * 1000 - 1e-6) / 1000, math.floor(min(b, duration) * 1000 + 1e-6) / 1000
        if b - a < shortest:
            continue
        after = bisect_right(starts, a)
        parts[after] = parts.get(after, 0) + 1
        rows.append({
            "id": f"P{len(rows) + 1:03d}", "after": after, "before": after + 1, "part": parts[after],
            "t_ini": a, "t_fin": b, "seconds": round(b - a, 3),
            "context": {**_talk(words, after, laughs), **rhythm.around(a, b, after),
                        "after_laugh": any(a - NEAR_LAUGH <= y <= a for _, y in laughs),
                        "before_laugh": any(b <= x <= b + NEAR_LAUGH for x, _ in laughs),
                        "left": left[0], "right": right[0], "unknown": round(max(left[1], right[1]), 2)},
            "sound": {tid: s.between(a, b) for tid, s in sounds.items()},
        })
    return rows


class _Rhythm:
    """Hueco típico entre frases y velocidad de habla en el medio minuto de alrededor."""

    def __init__(self, words):
        self.starts = np.array([w["t_ini"] for w in words])
        self.ends = np.maximum.accumulate([w["t_fin"] for w in words])
        self.gaps = self.starts[1:] - self.ends[:-1]
        usual = self._phrases(self.gaps)
        self.usual = float(np.median(usual)) if len(usual) >= 3 else TYPICAL

    @staticmethod
    def _phrases(gaps):
        return gaps[(gaps >= 0.12) & (gaps <= 2.5)]

    def around(self, a, b, after):
        i, j = np.searchsorted(self.starts, (a - 30, b + 30))
        spans = [(i, after), (after, j)]  # Sin contar la propia pausa.
        gaps = np.concatenate([self.gaps[x:max(x, y - 1)] for x, y in spans])
        phrases = self._phrases(gaps)
        talking = sum(self.ends[y - 1] - self.starts[x] for x, y in spans if y > x) - gaps[gaps >= 0.12].sum()
        return {"typical_gap": round(float(np.median(phrases)) if len(phrases) >= 3 else self.usual, 3),
                "words_per_second": round(float((j - i) / max(talking, 0.5)), 2)}


def _ends(word, marks):
    return word["text"].rstrip(" \"'»”’)").endswith(marks)


def _talk(words, after, laughs):
    """Quién habla a cada lado y qué hace ahí la pausa. No guarda texto, solo lo que se deduce de él."""
    recent = words[max(0, after - 12):after]
    last = max(recent, key=lambda w: w["t_fin"], default=None)
    following = words[after] if after < len(words) else None
    asked = 0
    for voice in {voice_key(w) for w in recent}:
        own = [w for w in recent if voice_key(w) == voice]
        if last["t_fin"] - own[-1]["t_fin"] <= 2.0 and _ends(own[-1], "?"):
            size = 1
            while size < len(own) and "¿" not in own[-size]["text"] and not _ends(own[-size - 1], CLOSED):
                size += 1
            asked = max(asked, size)
    reply = []
    for w in words[after:after + BRIEF_REPLY + 1]:
        if voice_key(w) != voice_key(following) or reply and w["t_ini"] - reply[-1]["t_fin"] > 1.2:
            break
        reply.append(w)
    brief = 0 < len(reply) <= BRIEF_REPLY
    moved = brief and (
        any("!" in w["text"] or max(w.get("arousal_z") or 0, w.get("intensity_z") or 0) >= MOVED for w in reply)
        or any(reply[0]["t_ini"] <= x <= reply[-1]["t_fin"] + 2 for x, _ in laughs))
    previous_voice, next_voice = (w and voice_key(w) for w in (last, following))
    return {"previous_voice": previous_voice, "next_voice": next_voice,
            "same_voice": previous_voice is not None and previous_voice == next_voice,
            "after_question": asked > 0, "question_words": asked,
            "after_sentence": last is not None and _ends(last, CLOSED),
            "brief_reply": brief, "moved_reply": moved}


# ---- clasificación ----
def _pace(name):
    if name not in PACES:
        raise ValueError(f"Ritmo desconocido: {name}. Elige {', '.join(PACES)}.")
    return PACES[name]


def _clip(value, low, high):
    return min(high, max(low, value))


def _say(seconds):
    return f"{seconds:.1f}".replace(".", ",") + " s"


def _kind(row, pace):
    """(tipo, motivo, sugerencia, función) de una pausa. La función pide dejar algo más al acortar."""
    c, seconds = row["context"], row["seconds"]
    local = _clip(c["typical_gap"] / TYPICAL, 0.85, 1.4)  # Donde se habla despacio, una pausa pesa menos.
    long, unknown = pace.long * local, c["unknown"] >= UNKNOWN
    if c["previous_voice"] is None or c["next_voice"] is None:
        where = "antes de la primera palabra" if row["after"] == 0 else "después de la última palabra"
        why = f"{_say(seconds)} de aire {where}"
        if unknown:
            return "doubtful", why + ", junto a un sonido sin transcribir.", "tighten", False
        return "dead", why + ".", "tighten" if c["after_laugh"] else "remove", False
    if seconds < pace.short * local:
        return "protected", "Pausa breve, natural para el ritmo de alrededor.", "keep", False
    for applies, limit, protects, why in (
        (c["before_laugh"], 2.0, "Prepara la risa que viene después.", "Va justo antes de una risa"),
        (c["after_laugh"], 2.0, "Deja respirar una risa.", "Sigue a una risa"),
        (c["question_words"] >= WEIGHTY and not c["same_voice"], 2.5, "Es el momento de pensar tras una pregunta.",
         "Sigue a una pregunta"),
        (c["moved_reply"] and not c["same_voice"], 2.0, "Da peso a una respuesta corta y emotiva.",
         "Va antes de una respuesta corta y emotiva"),
        (unknown, 1.0, "Hay al lado un sonido sin transcribir que puede ser una reacción.",
         "Hay al lado un sonido sin transcribir"),
    ):
        if applies:
            if seconds < long * limit:
                return "protected", protects, "keep", True
            return "doubtful", f"{why}, aunque {_say(seconds)} es mucho para este ritmo.", "tighten", True
    if seconds < long:
        why = f"Algo larga para el ritmo de alrededor ({_say(seconds)}), pero puede tener intención."
        return "doubtful", why, "tighten", False
    around = f", cuando alrededor se deja {_say(c['typical_gap'])}"
    if c["after_question"]:
        why = f"Silencio de {_say(seconds)} tras una pregunta{around}."
        return "doubtful", why, "tighten", c["question_words"] >= WEIGHTY
    if c["same_voice"] and not c["after_sentence"]:
        return "dead", f"Silencio de {_say(seconds)} a mitad de una idea de la misma voz{around}.", "remove", False
    if c["same_voice"]:
        return "dead", f"Silencio de {_say(seconds)} entre dos frases de la misma voz{around}.", "tighten", False
    if c["brief_reply"] or not c["after_sentence"]:
        why = "antes de una respuesta corta" if c["brief_reply"] else "al cambiar de voz con la frase sin cerrar"
        return "doubtful", f"Silencio de {_say(seconds)} {why}{around}.", "tighten", False
    why = f"Silencio de {_say(seconds)} al cambiar de voz, con la frase ya terminada{around}."
    return "dead", why, "tighten", False


def _cut(row, left):
    """Lo que se quita para dejar `left` segundos, repartidos entre la cola de la voz y la entrada."""
    a, b = row["t_ini"], row["t_fin"]
    edges = row["context"]["left"] == "edge", row["context"]["right"] == "edge"
    start = a if edges[0] else a + left * (2 if edges[1] else AFTER_VOICE)  # El final del episodio pide más aire.
    end = b if edges[1] else b - left * (1 if edges[0] else 1 - AFTER_VOICE)
    start, end = math.ceil(start * 1000 - 1e-6) / 1000, math.floor(end * 1000 + 1e-6) / 1000
    return [start, end] if end - start >= MIN_CUT - 1e-9 else None


def _judge(row, pace):
    kind, why, suggest, meaningful = _kind(row, pace)
    c = row["context"]
    natural = _clip(c["typical_gap"] * pace.scale * _clip(2.8 / max(c["words_per_second"], 0.1), 0.85, 1.25),
                    pace.low, pace.high) * (1.5 if meaningful else 1)
    cut = {"remove": _cut(row, pace.least), "tighten": _cut(row, natural)}
    if suggest != "keep" and not cut[suggest]:
        suggest = "keep"
    if kind != "protected" and c["unknown"] and c["unknown"] < UNKNOWN:
        why = why.removesuffix(".") + ". Hay al lado un golpe breve que no se toca."
    return {**row, "kind": kind, "why": why, "suggest": suggest, "cut": cut}


def _classify(base, rows, pace):
    listed = {name: [_judge(r, p) for r in rows if r["seconds"] >= p.notice] for name, p in PACES.items()}
    pauses = listed[pace]
    kinds = ("dead", "doubtful", "protected")
    gain = {name: round(math.fsum(b - a for p in items if (cut := resolve(p, p["suggest"])) for a, b in [cut]), 3)
            for name, items in listed.items()}
    return {**base, "pace": pace, "pauses": pauses,
            "brief": [r for r in rows if r["seconds"] < PACES[pace].notice],  # Para otro ritmo sin volver a medir.
            "stats": {**{k: sum(p["kind"] == k for p in pauses) for k in kinds},
                      "seconds": {k: round(math.fsum(p["seconds"] for p in pauses if p["kind"] == k), 3)
                                  for k in kinds},
                      "gain": gain}}


def retime(analysis, pace):
    """La misma medición con otro ritmo, sin volver a leer el audio. Cada pausa conserva su id."""
    _pace(pace)
    rows = [{k: v for k, v in p.items() if k not in {"kind", "why", "suggest", "cut"}}
            for p in [*analysis["pauses"], *analysis["brief"]]]
    return _classify(analysis, sorted(rows, key=lambda r: r["t_ini"]), pace)


# ---- decisiones ----
def key(pause):
    """Identidad entre mediciones: las palabras vecinas. Un sonido en medio deja más de una pausa por hueco."""
    part = pause.get("part", 1)
    return f"p{pause['after']}-{pause['before']}" + (f"-{part}" if part > 1 else "")


def resolve(pause, action):
    """Lo que se quita en Fuente, o None. Nada sale nunca del silencio comprobado."""
    cut = pause["cut"].get(action)
    if not cut or not pause["t_ini"] <= cut[0] < cut[1] <= pause["t_fin"]:
        return None
    return list(cut)


def decide(analysis, answers, *, log=None):
    """La decisión de cada pausa. La app aplica lo que la IA pide solo si cabe, y avisa en `log` de lo demás.

    Si no cabe, la pausa se queda y su motivo es lo que la salva, no el que dio la IA para cortarla.
    """
    log = log or (lambda message: None)
    pauses = {p["id"]: p for p in analysis["pauses"]}
    said = {}
    for answer in answers or []:
        name = answer.get("id") if isinstance(answer, dict) else None
        if not isinstance(name, str) or name not in pauses:
            log(f"La respuesta señala una pausa que no existe ({name}). Se ignora.")
        elif name in said:
            log(f"La pausa {name} tiene dos respuestas. Vale la primera.")
        elif answer.get("action") not in ACTIONS:
            log(f"La pausa {name} no tiene una acción válida. Se ignora.")
        else:
            said[name] = answer
    result = {}
    for name, pause in pauses.items():
        if name not in said:
            result[name] = {"action": pause["suggest"] if pause["kind"] == "dead" else "keep",
                            "reason": pause["why"], "by": "app"}
            continue
        action = said[name]["action"]
        reason = said[name].get("reason")
        reason = reason.strip() if isinstance(reason, str) and reason.strip() else pause["why"]
        if action == "remove" and pause["kind"] == "protected":
            log(f"La pausa {name} está protegida. Se acorta en lugar de quitarse.")
            action = "tighten"
        if action != "keep" and not resolve(pause, action):
            log(f"La pausa {name} no deja margen para cortarla sin tocar la voz. Se conserva.")
            action = "keep"
            reason = pause["why"] if pause["kind"] == "protected" else "Ya dura casi lo mismo que quedaría al acortarla."
        result[name] = {"action": action, "reason": reason, "by": "ai"}
    return result


# ---- archivo ----
def save(path, analysis):
    return atomic_write_json(path, analysis, indent=None)


def load(path, master):
    """La medición guardada, o None si ha cambiado lo dicho, las risas o el audio de algún micro."""
    import medios

    path = Path(path)
    try:
        analysis = read_json(path)
        if analysis["schema"] != SCHEMA or analysis["speech"] != fingerprint(master):
            return None
        if not master["tracks"].keys() <= analysis["tracks"].keys():
            return None
        for tid, track in analysis["tracks"].items():
            audio = path.parent.parent / "tracks" / tid / "audio.flac"  # Un proyecto copiado mira su propio audio.
            audio = audio if audio.is_file() else Path(track["audio"]["path"])
            if medios._hash_muestreado(audio, audio.stat().st_size) != track["audio"]["digest"]:
                return None
        _pace(analysis["pace"])
        return analysis
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
