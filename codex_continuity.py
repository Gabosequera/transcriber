"""Continuidad de Podcast. Solo la aplicación traduce empalmes e índices a tiempo de fuente."""

from __future__ import annotations

import itertools
import json
import re

from editorial_io import finite_time


def _object(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def audit_schema():
    issue = _object(join={"type": "integer"}, note={"type": "string"})
    return _object(
        approved={"type": "boolean"},
        note={"type": "string"},
        issues={"type": "array", "items": issue},
    )


def _joins(kept):
    """N bloques seguidos dan N-1 uniones y dos extremos. Cada tramo revisado aporta los suyos."""
    joins = []
    for rows in kept or []:
        if rows:
            joins.append((rows[0]["start"], rows[0]["start"]))
            joins.extend((left["end"], right["start"]) for left, right in itertools.pairwise(rows))
            joins.append((rows[-1]["end"], rows[-1]["end"]))
    return joins


def audit_prompt(kept):
    joins = _joins(kept)
    if not joins:
        return "No hay empalmes de Podcast identificables. Deja issues vacío y explica el resultado en note.\n"
    # La proyección completa se añade por separado, sin repetir la conversación aquí.
    anchors = [[i, a, b] for i, (a, b) in enumerate(joins)]
    return f"""Cada lista interior es un tramo de Podcast y cada objeto un bloque conservado, incluso si turns está vacío.
Esta tabla da [join, salida, entrada] en segundos de Fuente. Cada join une el bloque que termina en
salida con el que empieza en entrada. Si ambos coinciden, es la apertura o el cierre de un tramo.
No presupongas que esos límites son errores. Usa solo los identificadores de la tabla como join,
nunca segundos o índices de palabras.
{json.dumps(anchors, separators=(",", ":"))}
Por cada problema concreto escribe en issues su join y una note en español que explique qué se rompe.
En note general resume la revisión. Si no puedes localizar un problema, descríbelo ahí sin inventar
un empalme. Si apruebas, devuelve approved=true e issues vacío.
"""


_BLOCK = re.compile(
    r"\b(inicio|principio|final|fin)\s+del\s+bloque\s+(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\b",
    re.IGNORECASE,
)


def _legacy_join(note, rows):
    """Una nota antigua solo localiza el bloque si ambos tiempos coinciden con la proyección."""
    matches = _BLOCK.findall(note)
    if len(matches) == 1:
        side, a, b = matches[0]
        span = float(a.replace(",", ".")), float(b.replace(",", "."))
        for index, row in enumerate(rows):
            if (row["start"], row["end"]) == span:
                return index + int(side.lower() in ("final", "fin"))
    return None


def parse_issues(audit, kept, duration):
    if audit.get("approved") is True and not audit.get("issues"):
        return []
    duration = finite_time(duration, name="Duración")
    joins = _joins(kept)
    note = (audit.get("note") or "").strip()
    issues = audit.get("issues") or []
    if not isinstance(issues, list) or not issues:
        issues = [
            {"join": _legacy_join(note, kept[0]) if joins and len(kept) == 1 else None, "note": note}
        ]
    result = []
    for issue in issues:
        if not isinstance(issue, dict):
            issue = {"note": issue if isinstance(issue, str) else note}
        join = issue.get("join")
        start = end = None
        if type(join) is int and 0 <= join < len(joins):
            a, b = joins[join]
            if 0 <= a <= b <= duration:
                start, end = float(a), float(b)
        result.append(
            {"start": start, "end": end, "note": (issue.get("note") or note).strip()}
        )
    return result
