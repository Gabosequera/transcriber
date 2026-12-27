"""Las puertas del agente: qué falta para dar por buena cada fase del episodio.

El agente propone y este código decide si pasa. Módulo puro: `facts` llega calculado y no trae lo que decidió
la persona, salvo sus shorts. Los mensajes nunca citan el episodio.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import NamedTuple

from shorts_director import PASS_SCORE
from timeline_ai import voice_key

QUOTE = 4  # Palabras seguidas que prueban que se leyó un sitio.
SEEN = 0.85  # Parte del tiempo en que se debe ver a quien habla.


class Fault(NamedTuple):
    code: str
    refs: list
    message: str
    waivable: bool  # Admite una reserva.
    grave: bool


RULES = {  # código: (admite reserva, grave, mensaje)
    "sin_propuesta": (False, True, "No hay propuesta de cortes ni cortes aplicados. Pídela con pedir_propuesta."),
    "borrador": (False, True, "La propuesta no se puede aprobar en su estado. Corrígela o repite la continuidad."),
    "problemas": (False, True, "La app apartó {} que no se pueden aplicar así. Corrige o devuelve ese material."),
    "minimo": (False, True, "El episodio dura menos que el mínimo que fijó la persona. Devuelve material."),
    "sin_respuesta": (False, True, "Sin respuesta tuya: {} con duda. Di si se quita, se acorta o se conserva y por qué."),
    "larga": (False, True, "Se conserva entero un silencio largo sin un motivo tuyo: {}. Acorta o explica qué hace ahí."),
    "sin_repartir": (False, True, "Falta que la persona diga quién sale en cada cámara."),
    "no_se_ve": (True, True, f"A quien habla se le ve menos del {SEEN * 100:.0f} % del tiempo."),
    "caducado": (False, True, "Los shorts son de otra versión del episodio. Usa actualizar_shorts."),
    "sin_decidir": (False, True, "Sin aceptar ni descartar: {}."),
    "duracion": (False, True, "Fuera de la duración que fijó la persona: {}. Ajusta los tramos o descarta."),
    "repite": (False, True, "Con material de otro short: {}. Quédate con el mejor."),
    "nota": (True, True, f"Con menos de {PASS_SCORE} en la lectura a ciegas: {{}}. Ajusta los tramos o descarta."),
    "pocos": (True, True, "Hay menos shorts que el mínimo y la búsqueda no explica por qué."),
    "archivo": (False, True, "Falta el XML de {}."),
    "no_coincide": (False, True, "No coincide con lo aprobado el XML de {}. Exporta otra vez."),
    "otro_contenido": (False, True, "Algo cambió después de escribir el XML de {}. Exporta otra vez."),
    "analisis": (None, False, "Falta un análisis de lo que hay ahora. Pídelo con pedir_analisis."),  # Solo tras la salida.
    "sin_leer": (False, False, "Te falta por leer: {}."),
    "sin_juicio": (False, False, "Falta tu juicio sobre {}."),
    "juicio_malo": (True, True, "Sigue sin corregir lo que juzgaste mal: {}."),
}


def check(phase, facts, reserves=()):
    """[Fault], uno por código y con todas sus referencias. Vacío si la puerta pasa.

    Una reserva solo cuenta cuando ya no quedan rondas o la app ya resolvió la fase."""
    late = facts.get("spent") or facts.get("exited")
    reserved = {r["ref"] for r in reserves if r["reason"].strip()} if late else set()
    faults = []
    for code, found in _PHASES[phase](facts).items():
        if not found:
            continue
        waivable, grave, text = RULES[code]
        waivable = bool(facts.get("exited")) if waivable is None else waivable
        refs = list(found) if isinstance(found, list) else []
        if waivable:  # Lo que no señala a nadie se cubre con su código.
            left = [r for r in refs or [code] if r not in reserved]
            if not left:
                continue
            refs = left if refs else []
        faults.append(Fault(code, refs, text.format(_named(refs)), waivable, grave))
    return faults


# ---- fases: {código: referencias, o True si falla sin señalar a nadie} ----
def _cuts(facts):
    if facts["mode"] not in ("borrador", "aplicado"):
        return {"sin_propuesta": True}  # Sin cortes que mirar, lo demás no dice nada.
    stale, findings = _analysis(facts)
    return {
        "borrador": facts["mode"] == "borrador" and facts["status"] not in ("approved", "warning"),
        "problemas": facts["problems"],
        "minimo": facts["seconds"] < facts["minimum"] - 0.01,  # Los dos llegan redondeados.
        "sin_leer": facts["unread"],
        "analisis": stale,
        # Un hallazgo leve no pide juicio, pero lo que el agente dio por malo hay que corregirlo.
        **_judged(facts, facts["cuts"], [*facts["issues"], *facts["rejected"], *(
            f["ref"] for f in findings if f["severity"] == "grave" or _verdict(facts, f["ref"]) == "mal")]),
    }


def _pauses(facts):
    stale, findings = _analysis(facts)
    heard = [p for p in facts["pauses"] if not p["covered"]]
    return {
        "sin_respuesta": [p["ref"] for p in heard if p["kind"] == "doubtful" and not p["answered"]],
        "larga": [p["ref"] for p in heard if p["action"] == "keep" and p["left"] > facts["long"] and p["factory"]],
        "analisis": stale,
        **_judged(facts, (), [*facts["rejected"], *(f["ref"] for f in findings if not f["met"])]),
    }


def _cameras(facts):
    visible = facts["visible"]
    return {"sin_repartir": not facts["assigned"], "no_se_ve": visible is not None and visible < SEEN,
            **_judged(facts, (), facts["odd"])}


def _shorts(facts):
    rows = facts["shorts"]
    mine = [s for s in rows if not s["person"]]
    chosen = [s for s in mine if s["state"] == "accepted"]
    waiting = [s["ref"] for s in mine if s["state"] == "proposed"]
    gone = {s["ref"] for s in rows if s["state"] == "disabled"}
    count = len(chosen) + sum(s["person"] and s["state"] != "disabled" for s in rows)
    low, high = facts["limits"]

    def refs(fails):
        return [s["ref"] for s in chosen if fails(s)]

    return {
        "caducado": facts["stale"],
        "sin_decidir": waiting,
        "sin_leer": refs(lambda s: not s["read"]),
        "duracion": refs(lambda s: not low <= round(s["seconds"], 3) <= high),
        "repite": refs(lambda s: set(s["repeats"]) - gone),
        "nota": refs(lambda s: not s["adjusted"] and (s["score"] or 0) < PASS_SCORE),
        # Los que faltan por decidir ya cierran la puerta, y con ellos puede haber de sobra.
        "pocos": count + len(waiting) < facts["minimum"] and not facts["shortfall"].strip(),
        **_judged(facts, [s["ref"] for s in chosen], ()),
    }


def _exports(facts):
    files = facts["files"] or {"episodio": None}  # El episodio se espera siempre.
    written = {name: file for name, file in files.items() if file}
    return {"archivo": [name for name in files if name not in written],
            "no_coincide": [name for name, file in written.items() if file["faults"]],
            "otro_contenido": [name for name, file in written.items() if not file["same"]]}


_PHASES = {"cortes": _cuts, "pausas": _pauses, "camaras": _cameras, "shorts": _shorts, "exportar": _exports}


def _analysis(facts):
    """(si falta uno vigente, sus hallazgos). Los de un análisis anticuado hablan de algo que ya no está."""
    reading = facts["analysis"]
    return (False, reading["findings"]) if reading and reading["current"] else (True, [])


def _verdict(facts, ref):
    return facts["judgements"].get(ref, {}).get("verdict")


def _judged(facts, good, answered):
    """`good` se aprueba con «bien» y `answered`, con «rebatido». Un veredicto que no toca es como no tenerlo."""
    missing, bad = [], []
    for refs, fine in ((good, "bien"), (answered, "rebatido")):
        for ref in refs:
            verdict = _verdict(facts, ref)
            if verdict == "mal":
                bad.append(ref)
            elif verdict != fine:
                missing.append(ref)
    return {"sin_juicio": missing, "juicio_malo": bad}


_KINDS = {"w": "corte", "cut-": "corte", "P": "pausa", "aviso:": "aviso", "rechazo:": "rechazo",
          "hallazgo:": "hallazgo", "plano:": "plano", "short-": "short"}


def _named(refs):
    """«3 cortes y 1 aviso». Un tramo sin leer es «812-836», y «episodio» o «shorts» van tal cual."""
    count = Counter("tramo" if ref[0].isdigit() else
                    next((name for start, name in _KINDS.items() if ref.startswith(start)), ref) for ref in refs)
    parts = [name if name in refs else f"{n} {name}{'s' * (n > 1)}" for name, n in count.items()]
    return " y ".join(filter(None, (", ".join(parts[:-1]), *parts[-1:])))


# ---- citas ----
def _said(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).casefold())


def quoted(text, words):
    """Si `text` son al menos cuatro palabras dichas seguidas en `words`, filas de `premiere_json.words`.

    También vale seguida dentro de una voz: un «sí» de otra persona en medio no hace falsa la frase."""
    wanted, voices = _said(text), {}
    for w in words:
        voices.setdefault(voice_key(w), []).append(w)
    if sum(bool(_said(part)) for part in text.split()) < QUOTE:  # «www.mi-web.com» es una y no cuatro.
        return False
    for rows in (words, *voices.values()):
        said = [t for w in rows for t in _said(w["text"])]
        if any(said[i:i + len(wanted)] == wanted for i in range(len(said) - len(wanted) + 1)):
            return True
    return False
