"""Los shorts del episodio cortado: `views/shorts.json` (`editorial-shorts/1`).

Cada short guarda tramos en segundos de Fuente y en orden de reproducción. El documento lleva una copia
fija de los cortes con los que se buscaron, el programa. `resolve` pasa los tramos por ese programa, así
que lo eliminado del episodio no vuelve en un short aunque un tramo cruce un corte. Módulo puro, sin Tk.
"""

from __future__ import annotations

import copy
import math
import re
import time
from pathlib import Path

import editorial_montaje as montaje
from editorial_io import atomic_write_json, digest_json, finite_time, read_json
from editorial_trims import enabled_intervals, identity, kept_segments, merge_intervals, same_identity

SCHEMA = "editorial-shorts/1"
FILE = "shorts.json"
TONES = ("gracioso", "interesante", "picante")
STATES = ("proposed", "accepted", "disabled")
LIMITS = {"min_seconds": 20, "max_seconds": 75, "minimum": 10, "maximum": 15}
MIN_PIECE = 0.2  # s. Lo que un corte deja por debajo de esto no se ve ni se entiende.
MIN_SEGMENT = montaje.MIN_CLIP_SECONDS
ROLE = "Fragmento"
UNRECOVERED = "El episodio cortó"  # Así empieza el aviso de `from_montage`. Con otros cortes deja de ser verdad.
_ID = re.compile(r"short-\d{3,}\Z")


# ---- programa ----
def freeze(cuts, duration):
    """Copia fija del episodio cortado. Acepta los intervalos activos o el documento de recortes."""
    length = round(finite_time(duration, name="Duración"), 3)
    spans = enabled_intervals(cuts) if isinstance(cuts, dict) else cuts or ()
    clean = [[a, b] for a, b in merge_intervals(
        (round(max(0.0, a), 3), round(min(length, b), 3)) for a, b in spans)]
    return {"digest": digest_json([clean, length])[:24], "created_at": _now(), "cuts": clean,
            "seconds": round(length - math.fsum(b - a for a, b in clean), 3)}


def stale(document, cuts):
    """Si el episodio ha cambiado desde que se buscaron los shorts."""
    return freeze(cuts, document["duration"])["digest"] != document["program"]["digest"]


def refresh(document, cuts):
    """El mismo documento sobre los cortes actuales. Los shorts tocados llevan `notice` y ninguno se pierde."""
    doc = copy.deepcopy(document)
    old, new = doc["program"], freeze(cuts, doc["duration"])
    if new["digest"] == old["digest"]:
        return doc
    doc["program"] = new
    for short in doc["shorts"]:
        if short.get("notice", "").startswith(UNRECOVERED):
            short["notice"] = ""
        before, after = (merge_intervals((a, b) for a, b, _ in resolve(short, p)) for p in (old, new))
        if before != after:
            short["notice"] = _changed(before, after, doc["limits"], seconds(short, new)) or short.get("notice", "")
    return doc


def _changed(before, after, limits, length):
    if not after:
        return "El episodio ya no contiene este short. Desactívalo o deshaz el corte."
    shared = math.fsum(max(0.0, min(b, d) - max(a, c)) for a, b in before for c, d in after)
    lost, gained = (math.fsum(b - a for a, b in spans) - shared for spans in (before, after))
    notes = [f"Un corte del episodio le quita {_decimal(lost)} s."] if lost > 0.05 else []
    if gained > 0.05:
        notes.append(f"El episodio recupera {_decimal(gained)} s dentro de este short.")
    if notes and not limits["min_seconds"] <= length <= limits["max_seconds"]:
        notes.append(f"Ahora dura {_decimal(length)} s.")
    return " ".join([*notes, "Escúchalo antes de exportarlo."]) if notes else ""


def _decimal(value):
    return f"{value:.1f}".replace(".", ",")


# ---- tramos ----
def _pieces(short, program):
    """Los tramos que suenan, con todo lo que lleva cada uno."""
    result = []
    for segment in short["segments"]:
        whole = (segment["t_ini"], segment["t_fin"])
        for a, b in kept_segments(program["cuts"], *whole, min_keep=0):
            # Un resto junto a un corte sería un destello. Un tramo entero lo eligió alguien.
            if (a, b) == whole or b - a >= MIN_PIECE:
                result.append(dict(segment, t_ini=a, t_fin=b))
    return result


def resolve(short, program):
    """[(a, b, role)] en orden de reproducción. Un corte del episodio divide el tramo y nunca se recupera."""
    return [(p["t_ini"], p["t_fin"], p["role"]) for p in _pieces(short, program)]


def seconds(short, program):
    """Duración real del short."""
    return round(math.fsum(b - a for a, b, _ in resolve(short, program)), 3)


# ---- documento ----
def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def check_limits(limits=None):
    """Duración y cantidad de los shorts, completadas con los valores de fábrica."""
    values = {**LIMITS, **(limits or {})}
    lo, hi = (finite_time(values[k], name="Duración del short") for k in ("min_seconds", "max_seconds"))
    few, many = values["minimum"], values["maximum"]
    if not 0 < lo <= hi or type(few) is not int or type(many) is not int or not 1 <= few <= many <= 100:
        raise ValueError("Comprueba la cantidad de shorts y sus duraciones.")
    return values


def new_document(fingerprint, duration, cuts=(), *, limits=None):
    return {"schema": SCHEMA, "media": identity(fingerprint), "duration": round(float(duration), 3),
            "revision": 0, "next_id": 1, "updated_at": None, "program": freeze(cuts, duration),
            "limits": check_limits(limits), "vertical": False, "request": {}, "summary": "", "shortfall": "",
            "notice": "", "shorts": []}


def validate(document, *, fingerprint=None, duration=None):
    try:
        return _validated(document, fingerprint, duration)
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("El archivo de shorts no es válido.") from error


def _validated(document, fingerprint, duration):
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ValueError("El archivo de shorts no es válido.")
    doc = copy.deepcopy(document)
    if fingerprint is not None and not same_identity(doc.get("media"), fingerprint):
        raise ValueError("Los shorts pertenecen a otro medio.")
    length = doc["duration"] = round(finite_time(doc["duration"], name="Duración"), 3)
    if duration is not None and abs(length - float(duration)) > 0.5:
        raise ValueError("Los shorts se crearon para un medio de otra duración.")
    program = freeze(doc["program"]["cuts"], length)
    doc["program"] = {**program, "created_at": doc["program"].get("created_at") or program["created_at"]}
    doc["limits"] = check_limits(doc.get("limits"))
    doc["vertical"] = bool(doc.get("vertical", False))
    doc["request"] = dict(doc.get("request") or {})
    for key in ("summary", "shortfall", "notice"):
        doc[key] = str(doc.get(key) or "")
    doc["shorts"] = [_short(short, length) for short in doc["shorts"]]
    ids = [short["short_id"] for short in doc["shorts"]]
    if len(set(ids)) != len(ids):
        raise ValueError("Hay dos shorts con el mismo identificador.")
    doc["revision"] = int(doc.get("revision") or 0)
    doc["next_id"] = max([int(doc.get("next_id") or 1), *(int(i[6:]) + 1 for i in ids)])
    return doc


def _short(short, length):
    if not _ID.fullmatch(short["short_id"]):
        raise ValueError("Un short tiene un identificador inválido.")
    title = " ".join(str(short.get("title") or "").split())[:300] or "Short sin título"
    if short.get("state", "proposed") not in STATES or short.get("tone", TONES[1]) not in TONES:
        raise ValueError(f"«{title}» tiene un estado o un tono desconocido.")
    if not isinstance(short["segments"], list) or not short["segments"]:
        raise ValueError(f"«{title}» no tiene tramos.")
    segments = []
    for segment in short["segments"]:
        a, b = (round(finite_time(segment[k], name=k), 3) for k in ("t_ini", "t_fin"))
        if a < 0 or b > length + 0.001 or b - a < MIN_SEGMENT - 1e-3:
            raise ValueError(f"Un tramo de «{title}» sale del episodio o es demasiado corto.")
        clean = dict(segment, t_ini=a, t_fin=min(b, length), role=str(segment.get("role") or ROLE))
        if clean.get("camera") is None:
            clean.pop("camera", None)
        elif type(clean["camera"]) is not int or clean["camera"] < 0:
            raise ValueError(f"Un tramo de «{title}» usa una cámara inválida.")
        segments.append(clean)
    return {**short, "title": title, "segments": segments,
            **{key: str(short.get(key) or "") for key in ("reason", "hook", "critique", "angle", "notice", "reorder_reason")},
            "tone": short.get("tone", TONES[1]), "state": short.get("state", "proposed"),
            "score": max(0, min(100, round(finite_time(short.get("score") or 0, name="Nota")))),
            "edited": bool(short.get("edited", False))}


def load(path, *, fingerprint=None, duration=None):
    path = Path(path)
    return validate(read_json(path), fingerprint=fingerprint, duration=duration) if path.is_file() else None


def save(path, document):
    """Valida, sube la revisión en el propio documento y escribe de forma atómica."""
    clean = validate(document)
    clean.update(revision=clean["revision"] + 1, updated_at=_now())
    atomic_write_json(path, clean)
    document.clear()
    document.update(clean)
    return Path(path)


def by_id(document, short_id):
    short = next((s for s in document["shorts"] if s["short_id"] == short_id), None)
    if short is None:
        raise ValueError("Ese short ya no existe.")
    return short


def with_short(document, short):
    """El documento con ese short en el lugar del que tiene el mismo identificador."""
    by_id(document, short["short_id"])
    return validate(dict(document, shorts=[short if s["short_id"] == short["short_id"] else s
                                           for s in document["shorts"]]))


def with_state(document, short_id, state):
    """Decidir sobre un short da por visto su aviso, salvo que el episodio ya no lo contenga."""
    short = by_id(document, short_id)
    notice = "" if resolve(short, document["program"]) else short.get("notice", "")
    return with_short(document, dict(short, state=state, notice=notice))


def unread(short):
    """La búsqueda se detuvo antes de que nadie leyera este short. Su cero no es una nota."""
    return not short["score"] and not short["critique"]


def decided(short):
    """Lo que el usuario ya ha tocado. Una búsqueda nueva no lo reemplaza."""
    return short.get("edited") or short.get("state") != "proposed"


# ---- montaje ----
def montage(short, document, fingerprint):
    """El short como `editorial-montaje/1`, seguido desde cero, para editarlo con las herramientas de siempre."""
    doc = montaje.new_document(fingerprint, document["duration"], target_seconds=document["limits"]["max_seconds"])
    doc.update(short_id=short["short_id"], keep_gaps=False)
    for piece in _pieces(short, document["program"]):
        extra = {"camera": piece["camera"]} if "camera" in piece else {}
        doc, _ = montaje.add_clip(doc, piece["t_ini"], piece["t_fin"], origin="ai", state="accepted",
                                  label=piece["role"], role=piece["role"], **extra)
    return doc


def _role(piece, clip, segments):
    if clip.get("role"):
        return clip["role"]
    # Un clip añadido desde Fuente toma el papel del tramo que pisa.
    shared = {i: min(piece["source_fin"], s["t_fin"]) - max(piece["source_ini"], s["t_ini"])
              for i, s in enumerate(segments)}
    best = max(shared, key=shared.get)
    return segments[best]["role"] if shared[best] > 0 else ROLE


def from_montage(short, montage_doc, program):
    """El short con lo ajustado en el timeline. Sin huecos y sin recuperar lo que el episodio cortó."""
    clips = {c["clip_id"]: c for c in montage_doc["clips"]}
    wanted = []
    for piece in montaje.flatten(montage_doc):
        segment = {"t_ini": piece["source_ini"], "t_fin": piece["source_fin"],
                   "role": _role(piece, clips[piece["clip_id"]], short["segments"])}
        if piece.get("camera") is not None:
            segment["camera"] = piece["camera"]
        wanted.append(segment)
    segments = _pieces({"segments": wanted}, program)
    if not segments:
        raise ValueError("El short se queda sin contenido. Recupera un tramo o desactívalo.")

    def shape(rows):
        return [(round(r["t_ini"], 3), round(r["t_fin"], 3), r["role"], r.get("camera")) for r in rows]

    if shape(wanted) == shape(_pieces(short, program)):
        return copy.deepcopy(short)
    lost = math.fsum(s["t_fin"] - s["t_ini"] for s in wanted) - math.fsum(s["t_fin"] - s["t_ini"] for s in segments)
    starts = [s["t_ini"] for s in segments]
    return {**copy.deepcopy(short), "segments": segments, "edited": True,
            "reorder_reason": (short.get("reorder_reason") or "Orden elegido en el timeline.")
            if starts != sorted(starts) else "",
            "notice": f"{UNRECOVERED} {_decimal(lost)} s de lo que has añadido y no se recuperan. "
                      "Cambia el corte del episodio si los quieres." if lost > 0.05 else ""}
