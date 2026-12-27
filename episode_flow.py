"""El flujo «Preparar episodio», sin Tk: qué falta, con qué se hizo cada paso y cómo se guarda.

`AI/flujo.json` cuenta hasta dónde se llegó. Cada paso terminado lleva la huella de lo que usó, así que al
repetir el flujo solo se rehace lo que cambió. Las huellas no contienen rutas ni la posición de las pistas:
un proyecto copiado o un micro ajustado a mano no obligan a transcribir otra vez. El flujo es del proyecto y los
resultados son de cada sesión, así que además de la huella se mira si el resultado está en la que se ve.
"""

from __future__ import annotations

import copy
import time
import uuid
from pathlib import Path
from typing import NamedTuple

from editorial_io import atomic_write_json, digest_json, read_json

SCHEMA = "episode-flow/1"
FILE = "flujo.json"
STEPS = {
    "import": "Importar", "sync": "Sincronizar", "voices": "Voces", "transcript": "Transcribir",
    "pauses": "Pausas", "proposal": "Cortes", "cameras": "Cámaras", "review": "Revisar",
}
STATES = ("pending", "running", "waiting", "done", "skipped", "failed", "cancelled")
SETTLED = ("done", "skipped")
STOPPED = ("waiting", "failed", "cancelled")  # Lo que puede parar el flujo, siempre con un mensaje en `error`.
PACES = {"calm": "Tranquilo", "balanced": "Normal", "lively": "Ágil", "none": "Sin tocar pausas"}
ABSENT = "No está en la versión abierta"
SUMMARY = ("operation", "sync", "outsiders", "ignored", "program", "cameras", "voices", "skipped", "reused",
           "speech_moved", "gone")
_VOICES = ("extract_", "focus")  # Lo que prepara el pipeline antes de escribir la primera palabra.


class Fact(NamedTuple):
    """Lo que hay ahora en el proyecto para un paso."""

    key: str | None = None  # Huella de lo que usaría hoy.
    made: str | None = None  # Huella con la que se hizo lo que hay, si se sabe. Manda sobre la del registro.
    valid: bool = False  # Su resultado está y corresponde a lo que hay, diga lo que diga el registro.
    found: bool = False  # Su resultado está, hecho a mano o antes de existir este flujo.
    gone: bool = False  # Su resultado no está en la sesión abierta, aunque se hiciera en otra.
    why: str = ""  # Por qué no vale lo que hay, aunque se diera por hecho.
    skip: str = ""  # Por qué no hace falta.
    state: str = "skipped"  # Cómo queda al saltarlo.


# ---- documento ----
def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def new(pace="balanced"):
    return {"schema": SCHEMA, "run": None, "created_at": _now(), "updated_at": None, "finished_at": None,
            "options": options({"pace": pace}), "files": [], "media": None, "steps": {step: _row() for step in STEPS},
            "import": None, "question": None, "looked": None, "kept": None, "synced": None, "least": None, "error": None,
            "seen": False}


def _row():
    return {"state": "pending", "key": None, "at": None, "note": ""}


def options(changes=None, base=None):
    """Ritmo, uso de la IA y duración mínima, comprobados. Sin mínimo se calcula al pedir la propuesta."""
    values = {"pace": "balanced", "ai": True, "target_seconds": None, **(base or {}), **(changes or {})}
    if unknown := set(values) - {"pace", "ai", "target_seconds"}:
        raise ValueError(f"Opción desconocida: {', '.join(sorted(unknown))}.")
    if values["pace"] not in PACES:
        raise ValueError(f"Elige un ritmo: {', '.join(PACES.values())}.")
    if type(values["ai"]) is not bool:
        raise ValueError("Indica con sí o no si se pide la propuesta a la IA.")
    target = values["target_seconds"]
    if target is not None and (type(target) not in (int, float) or not 0 < target < float("inf")):
        raise ValueError("La duración mínima debe ser un número de segundos mayor que cero.")
    return values


def validate(doc):
    try:
        if doc["schema"] != SCHEMA:
            raise ValueError("No se reconoce el archivo del flujo.")
        steps = {step: {**_row(), **doc["steps"][step]} for step in STEPS}
        clean = {**new(), **doc, "steps": steps, "options": options(doc["options"])}
        if (any(row["state"] not in STATES or not isinstance(row["key"], (str, type(None))) for row in steps.values())
                or not all(isinstance(path, str) for path in clean["files"])
                or not isinstance(clean["media"], (str, type(None)))
                or not all(isinstance(clean[k], (dict, type(None))) for k in ("import", "question", "error"))
                or not all(isinstance(mark, str) for name in ("looked", "kept", "synced") for mark in clean[name] or ())
                or clean["question"] and not {"guess", "key"} <= clean["question"].keys()
                or clean["error"] and clean["error"]["step"] not in STEPS):
            raise ValueError("El archivo del flujo está incompleto.")
        return clean
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("El archivo del flujo está incompleto.") from error


def load(path):
    """El flujo guardado, o None. Un paso a medias es que la app se cerró sin poder avisar."""
    path = Path(path)
    if not path.is_file():
        return None
    doc = validate(read_json(path))
    if step := running(doc):
        close(doc, step, "cancelled", message="La app se cerró antes de terminar este paso.")
    return doc


def save(path, doc):
    doc["updated_at"] = _now()
    atomic_write_json(path, doc)


# ---- transiciones ----
def begin(doc, files=None, changes=None, *, media=None, driver=None):
    """Empieza o continúa. Los pasos hechos conservan su huella y se comprueban al llegar a ellos.

    `media` son las pistas que había al elegir `files`. Sin `files` sigue pendiente lo que se eligió antes. `driver` es
    quien lleva solo esta marcha. No va en `options`, que valen también para las siguientes."""
    doc["options"] = options(changes, doc["options"])
    doc.pop("driver", None)
    if driver:
        doc["driver"] = driver
    if files is not None:
        doc.update(files=list(files), media=media)
    doc.update(run=uuid.uuid4().hex, finished_at=None, error=None, seen=False)
    for row in doc["steps"].values():
        if row["state"] in STOPPED:
            row.update(state="pending", note="")
    return doc


def start(doc, step):
    # La huella anterior sigue ahí: si este intento falla, el paso continúa pendiente.
    doc["steps"][step].update(state="running", at=_now(), note="")


def close(doc, step, state, *, key=None, note="", message=""):
    """El final de un paso, sea cual sea. Devuelve lo que se anuncia, con identificador propio."""
    row = doc["steps"][step]
    row.update(state=state, at=_now(), note=note)
    if state == "done":
        row["key"] = key
        if step == "review":
            doc["finished_at"] = row["at"]
    if state in STOPPED:
        doc["error"] = {"step": step, "state": state, "message": message, "at": row["at"]}
    return {"id": uuid.uuid4().hex, "run": doc["run"], "step": step, "state": state, "message": message or note}


def settled(doc, step, fact):
    """True si ese paso no necesita nada. Deja anotado por qué."""
    row = doc["steps"][step]
    if fact.skip:
        row.update(state=fact.state, note=fact.skip, at=_now())
        return True
    row["key"] = fact.made or row["key"]
    if fact.why:
        return False
    if row["state"] == "done" and fact.key is not None and row["key"] == fact.key and not fact.gone:
        return True
    if fact.valid or fact.found and row["key"] is None:
        row.update(state="done", key=fact.key, at=row["at"] or _now())
        return True
    return False


def following(doc, fact):
    """El primer paso que falta. `fact(step)` solo se consulta cuando los anteriores están resueltos."""
    return next(step for step in STEPS if not settled(doc, step, fact(step)))


def compare(doc, fact, steps=tuple(STEPS)):
    """Lo que hay puede ser otra cosa: otra sesión, otro ritmo u otra propuesta. True si algo cambió.

    Lo que no está vuelve a faltar y, con ello, lo que viene después, que salió de él. Lo que está y no vale falta
    solo. Lo que reaparece vuelve a contar."""
    rows, gone, moved, lost = doc["steps"], False, False, None  # `lost`: el primero que ha dejado de valer.
    first = None  # El primero que no está.
    for step in steps:
        row = rows[step]
        if row["key"] is None or row["state"] == "waiting":
            continue
        now = Fact(gone=True) if gone else fact(step)
        row["key"], gone = now.made or row["key"], now.gone
        first = first or gone and step
        other = bool(now.why) or now.made not in (None, now.key)
        if row["state"] == "done" and (gone or other):
            row.update(state="pending", note=ABSENT if gone else now.why)
            lost = lost or step
        elif row["state"] == "pending" and not gone:
            if not other and (now.valid or now.key == row["key"]):
                row.update(state="done", key=now.key, note="")
                moved = True
            elif row["note"] != now.why:
                row["note"], moved = now.why, True
    if lost or moved and gone:
        order, error = list(STEPS), doc["error"]
        if error and order.index(error["step"]) >= order.index(lost or first):
            forget_error(doc)
        doc.update(finished_at=None, seen=False)
    elif moved and missing(doc) == "review" and rows["review"]["state"] == "done":
        doc["finished_at"] = rows["review"]["at"]
    return moved or bool(lost)


def forget_error(doc):
    """El fallo ya no dice nada: alguien lo resolvió a mano o era de otra sesión."""
    error, doc["error"] = doc["error"], None
    if error and doc["steps"][error["step"]]["state"] in STOPPED:
        doc["steps"][error["step"]].update(state="pending", note="")


# ---- lectura ----
def running(doc):
    return next((step for step, row in doc["steps"].items() if row["state"] == "running"), None)


def missing(doc):
    """El primer paso sin terminar según lo guardado, para enseñarlo sin mirar el proyecto."""
    return next((step for step, row in doc["steps"].items() if row["state"] not in SETTLED
                 and not (step == "cameras" and row["state"] == "waiting")), "review")


def stage(work):
    """A qué paso pertenece cada trabajo del pipeline, por su identificador."""
    return "voices" if work.startswith(_VOICES) else "transcript"


def summary(doc):
    """En qué está el flujo, en JSON puro. Sin documento no ha empezado."""
    if doc is None:
        return {"state": "idle", "step": None, "steps": {step: "pending" for step in STEPS}, "options": options(),
                "error": None}
    step, error = running(doc), doc["error"]
    state = "running" if step else error["state"] if error else "done" if doc["finished_at"] else "pending"
    # Un fallo se cuenta en su paso, aunque alguien haya terminado ese paso a mano.
    step = step or (error["step"] if error else missing(doc))
    return {"state": state, "step": step, "steps": {k: row["state"] for k, row in doc["steps"].items()},
            "options": dict(doc["options"]), "error": copy.deepcopy(error)}


# ---- huellas ----
def media_key(prints):
    """Qué grabaciones hay, sin importar su orden ni su sitio."""
    return digest_json(sorted(digest_json(fp) for fp in prints))


def voices_key(rows, embeddings):
    """`rows` es [(huella del audio, pista, posición, velocidad, opciones)] de cada voz elegida.

    Las muestras de voz se comparan en el reloj de su grabación. Mover la pista no las cambia."""
    result = []
    for fp, stream, offset, scale, choice in rows:
        def local(pair, offset=offset, scale=scale):
            return [round((t - offset) / scale, 2) for t in pair]

        result.append([fp, stream, bool(choice.get("focus")), choice.get("sample") and local(choice["sample"]),
                       sorted(local(pair) for pair in choice.get("protected") or ())])
    return digest_json([sorted(result, key=digest_json), bool(embeddings)])


def least(seconds):
    """La duración mínima cuando nadie la elige: el 60 %, en minutos enteros.

    Es un límite y no una meta: la IA decide cuánto quita, pero sin vaciar el episodio."""
    return seconds * 0.6 // 60 * 60 or round(seconds * 0.6, 3)


def chosen(duration, mine, *known):
    """La duración mínima que eligió la persona, o None.

    IA → Podcast recuerda la última que se usó, aunque la pusiera la app. `mine` es la última de la app."""
    return next((t for t in known if type(t) in (int, float) and 0 < t <= duration
                 and t not in (mine, least(duration))), None)


def choice(catalog, model, effort):
    """Modelo y razonamiento de la cuenta. Sin elección previa, los mismos que enseña Podcast al abrirse."""
    if not catalog:
        raise ValueError("La cuenta no ofrece ningún modelo. Actualiza la app del agente y reintenta.")
    if not model:
        model = next(iter(catalog))
    if model not in catalog:
        raise ValueError(f"Tu cuenta ya no ofrece «{model}». Elige otro modelo en IA → Podcast y reintenta.")
    return model, effort if effort in catalog[model] else catalog[model][0]
