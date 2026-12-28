"""Ajustes del usuario sobre un borrador de Podcast. La propuesta de la IA no se reescribe.

Cada corte propuesto tiene una clave que no depende de su número ni de la versión, `w120-140` para
las palabras que quita y la de `pause_analysis.key` para una pausa, `p120-121`. Todo son funciones puras,
salvo `load` y `save`.
"""

from __future__ import annotations

import re
from pathlib import Path

from editorial_io import atomic_write_json, finite_time, read_json
from editorial_trims import MIN_CUT_SECONDS

SCHEMA = "editorial-draft-edits/1"
FILE = "draft-edits.json"
AWAY = 12  # Colocaciones de las voces cuyos ajustes se recuerdan, además de la actual.
SAME = 0.05  # s. Dos claves con otros números señalan lo mismo si empieza y acaba en el mismo sitio.
_KEY = re.compile(r"(w\d+-\d+|p\d+-\d+(-\d+)?)\Z")


def new(speech):
    return {"schema": SCHEMA, "speech": speech, "revision": 0, "edits": {}}


def _edit(key, row):
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f"Este ajuste no señala un corte del borrador: {key!r}.")
    if not isinstance(row, dict) or not row or set(row) - {"t_ini", "t_fin", "keep"}:
        raise ValueError(f"El ajuste de {key} está incompleto.")
    clean = {k: round(finite_time(row[k], name=f"{key}.{k}"), 3) for k in ("t_ini", "t_fin") if k in row}
    if min(clean.values(), default=0) < 0 or len(clean) == 2 and clean["t_fin"] - clean["t_ini"] < MIN_CUT_SECONDS - 1e-9:
        raise ValueError(f"El corte debe durar al menos {MIN_CUT_SECONDS:.2f} s.")
    if "keep" in row:
        if type(row["keep"]) is not bool:
            raise ValueError(f"El ajuste de {key} no dice si se conserva.")
        clean["keep"] = row["keep"]
    return clean


def validate(doc):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("edits"), dict):
        raise ValueError("No se reconoce el archivo de ajustes del borrador.")
    if not isinstance(doc.get("speech"), str) or type(doc.get("revision")) is not int or doc["revision"] < 0:
        raise ValueError("El archivo de ajustes del borrador está incompleto.")
    away, at = doc.get("away", {}), doc.get("at", {})
    if not all(isinstance(rows, dict) and all(isinstance(row, dict) for row in rows.values()) for rows in (away, at)):
        raise ValueError("El archivo de ajustes del borrador está incompleto.")
    return {**doc, "edits": {key: _edit(key, row) for key, row in doc["edits"].items()}}


def own(doc):
    """Lo que la persona decidió con estas palabras. Con `scope` y sin ajustes, quitó los que traía la propuesta."""
    return {k: doc[k] for k in ("scope", "edits", "at", "others") if doc.get(k)}


def renumbered(doc, places):
    """Los ajustes de `doc` en las claves de otra numeración. `places` dice qué segundos de Fuente señala cada una."""
    at, found = doc.get("at", {}), {}
    for key in doc["edits"].keys() & at.keys():
        for new, place in places.items():
            if key[0] == new[0] and all(abs(at[key][k] - place[k]) <= SAME for k in ("t_ini", "t_fin")):
                found[new] = doc["edits"][key]
    return found


def load(path, speech):
    """Los ajustes de esta transcripción. Los de otra señalan palabras distintas y no se usan.

    Esperan en `away`, cada uno en el reloj de la suya, y vuelven si las voces vuelven a su sitio."""
    path = Path(path)
    if not path.is_file():
        return new(speech)
    try:
        doc = validate(read_json(path))
        if doc["speech"] == speech:
            return doc
        away = {**doc.get("away", {}), doc["speech"]: own(doc)}
        doc = validate({**new(speech), "revision": doc["revision"], **away.pop(speech, {})})
    except (ValueError, OSError) as error:
        raise ValueError(f"No se pudieron leer los ajustes del borrador · {error}") from error
    away = [(k, row) for k, row in away.items() if row][-AWAY:]
    return {**doc, "away": dict(away)} if away else doc


def save(path, doc):
    """Escritura atómica. La revisión crece siempre, también al deshacer y volver a un ajuste anterior."""
    doc = validate(doc)
    try:
        stored = read_json(path)["revision"]
    except (OSError, ValueError, KeyError, TypeError):
        stored = 0
    doc["revision"] = max(doc["revision"], stored if type(stored) is int else 0) + 1
    atomic_write_json(path, doc)
    return doc


def _with(doc, key, **fields):
    row = {k: v for k, v in {**doc["edits"].get(key, {}), **fields}.items() if v is not None}
    edits = {k: v for k, v in doc["edits"].items() if k != key}
    return {**doc, "edits": {**edits, key: _edit(key, row)} if row else edits}


def with_range(doc, key, a, b):
    """Un borde en None sigue donde lo puso la propuesta."""
    return _with(doc, key, t_ini=a, t_fin=b)


def with_keep(doc, key, keep):
    """True conserva ese material, False lo quita aunque la propuesta lo conserve y None no decide."""
    return _with(doc, key, keep=keep)


def without(doc, key):
    return {**doc, "edits": {k: v for k, v in doc["edits"].items() if k != key}}


def changes(edits):
    """Solo los ajustes por clave, venga el documento entero o ese campo."""
    if not edits:
        return {}
    return edits["edits"] if "edits" in edits else edits
