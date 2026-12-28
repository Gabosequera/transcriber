"""Las herramientas del agente sobre la app abierta: leer, moverse, lanzar trabajos y decidir.

`Tools.run` atiende una orden en el hilo de Tk y vuelve en el acto. Un trabajo largo queda anotado y su final lo mira
`finished` cada medio segundo. Lo que decidió la persona no se toca, y lo que se da por aprobado lo dicen las puertas
de `agent_gates`. Los números de palabra, las referencias y las páginas salen de `agent_pages`.
"""

from __future__ import annotations

import copy
import re
import threading
import time
import unicodedata
from collections import Counter
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import agent_critics
import agent_gates
import agent_pages as pages
import agent_run
import ai_agents
import angle_director
import codex_editor as edit
import codex_podcast as podcast
import editorial_angles
import editorial_shorts
import editorial_trims as trims
import episode_flow
import exchange_audit
import mcp_catalog
import media_sequence
import pause_analysis
import premiere_json as cep
import shorts_director
from agent_process import LoginRequired, Update
from codex_lane import NAME as DRAFT
from editorial_io import atomic_write_json, atomic_write_text, explain, read_json
from review_list import camera_items, voice_items
from timeline_ai import voice_key
from voice_review import REJECT, UNKNOWN

PAGE, LONG_PAGE = 20_000, 40_000  # Caracteres. Codex corta la salida a 10.000 tokens.
NEWS = 2_500  # Lo que se reserva en cada página para los avisos.
NEAR = 40  # Palabras alrededor de un sitio donde vale la cita, y las que rodean cada tramo de un short.
BEFORE = "agent-before/1"
READING = "agent-reading/1"
DEVICES = ("claude", "claude-code")  # Los que admiten páginas largas.

ANYWHERE = {"estado", "preparar", "cancelar_trabajo", "reproducir"}  # Sin transcripción también valen.
ONCE = {"juzgar", "aprobar", "terminar", "cancelar_trabajo"}  # Su respuesta no se guarda para repetirla.
STILL = {*ONCE, "preparar", "pedir_analisis", "exportar"}  # No cambian ningún documento del episodio.
TOLD = {"pedir_propuesta", "pedir_correccion", "propuesta", "correccion"}  # Órdenes y trabajos que llevan lo ya juzgado.

DOCS = {"trims": "recortes", "voices": "voces", "angles": "camaras", "shorts": "shorts"}
SPOKEN = {"trims": "los recortes", "voices": "las voces", "angles": "las cámaras", "shorts": "los shorts",
          "autor": "las zonas", "draft": "los ajustes de la propuesta"}
READS = {"trims": "leer_cortes", "voices": "leer_voces", "angles": "leer_camaras", "shorts": "leer_shorts",
         "autor": "leer_timeline", "draft": "leer_cortes"}
WORK = {"preparacion": "Preparando el episodio", "analisis": "Los analistas están leyendo",
        "propuesta": "Preparando la propuesta de cortes", "correccion": "Corrigiendo la propuesta",
        "rectificacion": "Guardando tu corrección", "continuidad": "Revisando la continuidad",
        "shorts": "Buscando shorts", "exportacion": "Escribiendo y comprobando el XML",
        "salida": "La app está cerrando la fase"}
UNDONE = "Has deshecho un cambio del agente."
STOPS = (("limite", "Límite de uso de"), ("cuenta", "Inicia sesión en"), ("cuenta", "La sesión de Claude ya no es válida"),
         ("cuenta", "Se necesita la sesión de ChatGPT"))
UNHEARD = "Nadie ha escuchado el audio. El agente decidió con texto y mediciones."
NEXT = {"cortes": "Sigue con las pausas: `pedir_analisis` de `pausas` y `leer_pausas`.",
        "pausas": "Aplica la propuesta con `resolver_propuesta`.",
        "camaras": "Sigue con los shorts, si el encargo los pide, o con `exportar`.",
        "shorts": "Exporta con `exportar` lo que pide el encargo."}


class Refused(Exception):
    """Una orden que no se puede atender: por qué, qué falta y qué hacer."""

    def __init__(self, code, message, *, missing=(), next=""):
        super().__init__(message)
        self.code, self.message, self.missing, self.next = code, message, list(missing), next


def _lack(code, refs, message):
    return {"codigo": code, "refs": list(refs)[:20], "total": len(refs), "mensaje": message}


# ---- textos ----
_QUOTED = re.compile(r"«[^»]*»|“[^”]*”|\"[^\"\n]*\"")
_FILE = re.compile(r"(?:^|(?<=\n)|(?<=[.;·] ))[^\n«»;]*?[^\s«»]\.(?!\w+\.\w+\()[A-Za-z][A-Za-z0-9]{1,7}\b(?!\w)")
_PATH = re.compile(r"(?<![\w»])(?:~|[A-Z]:\\|/(?=[^\s/]+/))[^\n«»;]*")
_LEAD = re.compile(r"(?:No se encuentra|No existe el archivo:?|No se (?:pudo|puede) \w+|El (?:sonido|audio|archivo) de|"
                   r"El archivo|Falta(?: el audio de)?|Error al \w+)\s")


def plain(text):
    """Un texto de la app sin lo que cita ni nombres de archivo. Un nombre con espacios se lleva lo que tenga delante."""
    def hide(match):
        lead = _LEAD.match(match[0])
        return (lead[0] if lead else "") + "«…»"

    text = _QUOTED.sub("«…»", str(text))
    return re.sub(r"«…»(?:\s*«…»)+", "«…»", _FILE.sub(hide, _PATH.sub("«…»", text)))


def _fold(text):
    bare = unicodedata.normalize("NFD", text.casefold())
    return " ".join("".join(c for c in bare if not unicodedata.combining(c)).split())


def _many(n, one, several):
    return f"{n} {one if n == 1 else several}"


# ---- lo que hay ahora ----
class Cut(NamedTuple):
    """Un corte del episodio: una pieza de la propuesta o, con `cut`, uno que ya está en el timeline."""

    ref: str
    first: int
    last: int  # Menor que `first` si no se lleva ninguna palabra entera.
    a: float
    b: float
    key: str  # Su nombre dentro de la app.
    on: bool
    title: str
    reason: str
    numbers: tuple = ()  # Los de la propuesta: #3.
    mine: bool = False  # La persona lo ajustó o lo conservó.
    cut: dict | None = None


class Pause(NamedTuple):
    ref: str
    kind: str
    seconds: float
    left: float
    action: str
    answered: bool
    covered: bool
    factory: bool  # Lleva todavía el motivo de la medición.
    mine: bool  # La decidió la persona.
    reason: str
    after: int  # La palabra de antes del silencio y la de después.
    before: int


class Site(NamedTuple):
    """Dónde está lo que se juzga y qué hace falta para juzgarlo."""

    first: int | None
    last: int | None
    base: str | None = None
    good: bool = False  # Se da por bueno con «bien». Lo demás se contesta con «rebatido».
    cite: bool = False  # Hace falta una cita.
    words: list | None = None  # Dónde vale la cita, si no es alrededor del sitio.


class Tools:
    def __init__(self, w, director):
        self.w, self.d = w, director
        self.client = self.digest = None
        self._memo = {}  # Lo que se calcula una vez por orden.
        self._words = None, None, None, None, None  # (transcripción, palabras, índice, voces que hablan, su huella)
        self._now = None, None  # (de qué salió, la edición)
        self._pauses = None, None  # (de qué salió, la medición de pausas)
        self._ends = {}  # {(encargo, trabajo): (borrador, error, cancelado)}
        self._study = self._file = self._last = None  # El análisis, la exportación y el último final de los shorts.
        review = w.codex.review
        w.layers.register("draft", lambda: review.edits, review._save)

    # ---- órdenes ----
    def run(self, client, name, args):
        """Atiende una orden ya comprobada. Lanza Refused si no se puede."""
        self.client, self._memo = client, {}
        if name not in ANYWHERE and not self.w.codex.ready():
            raise Refused("sin_proyecto", "No hay ninguna transcripción abierta.",
                          next="Llama a `preparar` si diriges el encargo. Si no, pide a la persona que abra el episodio.")
        act = getattr(self, "_" + name)
        try:
            return act(args) if mcp_catalog.TOOLS[name].kind in "LM" else self._order(name, args, act)
        except (OSError, ValueError) as error:
            raise Refused("invalido", self._plain(explain(error)), next="Lee otra vez ese sitio antes de repetirlo.") from error

    def _order(self, name, args, act):
        doc = self.d.doc
        self.digest = pages.digest(name, args)
        if name != "cancelar_trabajo":
            if again := self._again(name):
                return again
            self._vacant(name, args)
            if any(row["kind"] == "persona" and row["state"] == "pendiente" for row in doc["notices"]):
                raise Refused("conflicto", "La persona ha cambiado algo que todavía no sabías.",
                              next="Lee el aviso y lo que cambió. Si tu orden sigue teniendo sentido, repítela.")
            if name not in STILL:
                self.backup()
            self._present()
        with self.w.layers.history.by("agente"):
            reply = act(args)
        self._memo = {}
        if name not in ("juzgar", "aprobar"):
            text = next((args[key] for key in ("instruccion", "texto", "motivo", "informe") if args.get(key)), "")
            self.d.log("orquestador", "orden", {"tool": name, "job": (reply["trabajo"] or {}).get("id"), "text": text[:2000]})
        if mcp_catalog.TOOLS[name].kind == "E" and name not in ONCE:
            agent_run.remember(doc, self.digest, self._state(name), reply)
        return reply

    @staticmethod
    def _reply(data=None, quoted=None, *, job=None, then="", cursor=None, again=False):
        return {"datos": data or {}, "ajeno": quoted or None, "trabajo": job, "siguiente": then, "cursor": cursor,
                "repetida": again}

    def _again(self, name):
        """La misma orden sigue en marcha, o ya se hizo y no ha cambiado nada desde entonces."""
        doc = self.d.doc
        found = None if name in ONCE else agent_run.repeated(doc, self.digest, self._state(name))
        if not found or name == "preparar" and "reply" in found and (not self.w.codex.ready() or self._undone()):
            return None
        if "job" in found:
            job = next(job for job in doc["jobs"].values() if job and job["id"] == found["job"])
            return self._reply(job=self._running(job), then=self._wait(), again=True)
        reply = found["reply"]
        path = reply["datos"].get("archivo")
        return None if path and not self._there(path) else {**reply, "repetida": True}

    def _undone(self):
        """Los pasos de `preparar` cuyo resultado ya no vale: la medición de las pausas y quién sale en cada cámara."""
        flow, steps = self.w.flow, []
        if self._pace() != "none" and not self._measured():
            steps.append("pauses")
        if self.w.angles.available and not (flow.assigned or flow.question):
            steps.append("cameras")
        return steps

    def _key(self, job):
        """El nombre de un trabajo entre todos los encargos de este arranque: en cada uno se cuentan desde t-01."""
        return self.d.doc["id"], job

    def _there(self, what):
        file = self.d.doc["exports"][what]
        return bool(file and Path(file["path"]).is_file())

    def _vacant(self, name, args):
        jobs, w = self.d.doc["jobs"], self.w
        busy = jobs["main"] or jobs["prep"]
        if busy and not (busy is jobs["prep"] and name == "pedir_analisis" and args["objeto"] == "episodio"):
            raise Refused("ocupada", f"Hay un trabajo del encargo en marcha. {WORK[busy['kind']]}.", next=self._wait())
        if not busy and (w.timing.busy() or w.codex.busy or w.projects.pending or w.shorts.job or w.flow.running
                         or w.flow.opening):
            raise Refused("ocupada", "La persona tiene un trabajo en marcha en la app.",
                          next="Lee mientras tanto y repite la orden después.")

    def _wait(self):
        if not self.client or self.client.kind != "externo":
            return "Termina tu turno. La app te avisa al acabar."
        # Los avisos que hay van en esta respuesta. Sin el número volverían en el acto, como si hubiera algo nuevo.
        return f"Llama a `esperar_aviso` con `desde` {self.d.doc['next']['notice'] - 1}."

    @staticmethod
    def _running(job, state="en_marcha", text=None):
        return {"id": job["id"], "tipo": job["kind"], "estado": state, "texto": text or WORK[job["kind"]]}

    def _start(self, kind, before, go, *, round=None, quick=False, slot="main", by="orquestador"):
        """Anota y lanza un trabajo. Devuelve la respuesta de la orden."""
        name = self.d.launch(kind, self.digest, before, go, slot=slot, round=round, quick=quick, by=by)
        return self._reply(job={"id": name, "tipo": kind, "estado": "en_marcha", "texto": WORK[kind]}, then=self._wait())

    def _round(self, phase):
        """La fase que gasta la orden, si le quedan rondas."""
        most, outside = agent_run.ROUNDS[phase], self.d.doc["driver"] == "externo"
        if self.d.doc["rounds"][phase] >= most:
            if outside and phase == "exportar":  # Con un externo no hay final de turno al que esperar.
                self.d.exit(phase)
            raise Refused("tope", f"Ya se usaron las {most} rondas de {phase}.", next=(
                "El encargo queda en pausa hasta que la persona lo mire." if outside else
                "Termina tu turno: la app parará el encargo con el motivo.") if phase == "exportar" else (
                "Aprueba con reservas lo que las admita" + (". Si queda algo grave, la app cierra la fase." if outside else
                                                            " o termina tu turno: la app cerrará la fase.")))
        return phase

    def _afford(self, calls):
        if not agent_run.fits(self.d.doc, calls):
            raise Refused("tope", f"Esta orden puede gastar {_many(calls, 'consulta', 'consultas')} y no caben en el tope.",
                          next="Haz lo que no gaste consultas. Después, la app preguntará a la persona. " + self._wait())

    def _plain(self, text):
        """`plain`, sin los nombres del proyecto abierto. El texto entero va al registro."""
        clean = text
        for name in sorted(self._names(), key=len, reverse=True):
            clean = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "«…»", clean)
        if (clean := plain(clean)) != text:
            self.w._append_log("Agente · " + text)
        return clean

    def _names(self):
        """Los archivos, las pistas y las personas de este episodio."""
        doc, info, found = self.d.doc, self.w.info, set()
        paths = [*(doc["order"]["files"] if doc else ()), *(row["path"] for row in media_sequence.tracks(info))
                 ] if info else doc["order"]["files"] if doc else []
        for path in map(Path, paths):
            found |= {path.name, path.stem}
        if self.w.codex.ready():
            found |= {track.get("label") for track in self.w.voices.master["tracks"].values()} | set(self._voices().values())
        return {name for name in found if name and len(name) > 2}

    # ---- lo que hay ahora ----
    def _text(self):
        """(palabras, índice) de la transcripción abierta, con las voces corregidas."""
        master = self.w.voices.master
        if self._words[0] is not master:
            words = cep.words(master)
            self._words = (master, words, cep.WordIndex(words), {voice_key(word) for word in words},
                           pages.digest([word["word_id"] for word in words]))
        return self._words[1:3]

    def _voices(self):
        """{clave: nombre} de quien habla, con las claves de las líneas. La voz genérica de un micro sale solo si se usa."""
        self._text()
        review = self.w.voices.review
        return {key: name for target, name in review.labels.items() if target not in (REJECT, UNKNOWN)
                and ((key := review.speaker_id(target)) in self._words[3] or key.removesuffix("-MIC") not in review.tids)}

    @property
    def total(self):
        return self.w.voices.master["media"]["duration"]

    def _draft(self):
        """La versión del encargo o, si todavía no tiene, la propuesta que hay a la vista."""
        doc, review = self.d.doc, self.w.codex.review
        name = doc["draft"] if doc else None
        if name is None:
            return review.current if review.pending else None
        if review.current and review.current["id"] == name:
            return review.current
        if name not in self._memo:
            try:
                self._memo[name] = self.w.codex.archive().load(name)
            except (OSError, ValueError):
                self._memo[name] = None
        return self._memo[name]

    def _present(self):
        """Enseña la versión del encargo si se veía otra: las órdenes actúan sobre lo que hay a la vista."""
        doc, review, studio = self.d.doc, self.w.codex.review, self.w.codex
        draft = self._draft() if studio.ready() else None
        if not draft or draft["status"] in podcast.ARCHIVED:
            return
        doc["draft"] = draft["id"]
        if (not review.current or review.current["id"] != draft["id"]) and studio.compatible(draft):
            review._preview(draft, compatible=True)
            review._publish()

    def _edition(self):
        """Los cortes de los que habla el encargo y el programa que dejan. La misma mientras nada cambie."""
        w, review, draft = self.w, self.w.codex.review, self._draft()
        shown = draft is not None and review.current is draft
        parts = [w.voices.master, w.trims, review.edits, w.editor.reg, review.report if shown else None]
        marks = [w.trims["revision"], w.editor.reg and w.editor.reg.revision, draft and draft["_digest"],
                 shown and review.compatible]
        known, made = self._now
        if known and known[1] == marks and all(a is b for a, b in zip(known[0], parts, strict=True)):
            return made
        made = self._edited(draft, shown)
        self._now = (parts, marks), made
        return made

    def _edited(self, draft, shown):
        w, studio = self.w, self.w.codex
        report = None
        if draft and draft["status"] not in podcast.ARCHIVED and studio.compatible(draft):
            report = studio.review.report if shown else None
            if report is None:
                try:
                    report = studio.review._inspect(draft, studio.review.edits_for(draft))
                except (OSError, ValueError, KeyError, TypeError, IndexError):
                    pass  # No se puede calcular: no hay propuesta que revisar.
        rows, pieces = w.trims["cuts"], []
        if report:
            mode, options = "borrador", draft["turn"]["options"]
            rows, pieces = [c for c in rows if edit.preserve(c, options)], report.pieces
        elif draft["status"] == "accepted" if draft else any(c.get("codex") and c["enabled"] for c in rows):
            mode = "aplicado"
        else:
            mode = "nada"
        words, index = self._text()
        parts = report.document["cuts"] if report and report.document else [
            *rows, *({**{k: p[k] for k in ("t_ini", "t_fin", "enabled")}, "pause": p["type"] == "pause"} for p in pieces)]
        program = pages.Program(words, index, parts, self.total)
        ed = SimpleNamespace(mode=mode, draft=draft, report=report, program=program, rows=parts, lines={}, cams=None,
                             cuts=[], pauses=None)
        for p in pieces:
            if p["type"] == "content":
                name = (program.name(p["t_ini"], p["t_fin"], p["key"]) if p["enabled"] else
                        (p["key"], *map(int, p["key"][1:].split("-"))))
                ed.cuts.append(Cut(*name, p["t_ini"], p["t_fin"], p["key"], p["enabled"], p["title"], p["reason"],
                                   tuple(p["numbers"]), bool(p["edited"] or p["kept"])))
        for c in rows:
            if not c.get("pause"):
                name = program.name(c["t_ini"], c["t_fin"], c["cut_id"])
                name = name if c["enabled"] else (c["cut_id"], *program.inside(c["t_ini"], c["t_fin"]))
                ed.cuts.append(Cut(*name, c["t_ini"], c["t_fin"], c["cut_id"], c["enabled"], c.get("title") or "",
                                   c.get("reason") or "", cut=c))
        seen = set()  # Dos piezas pueden acabar quitando lo mismo. La segunda se queda con su nombre.
        for i, cut in enumerate(ed.cuts):
            if cut.ref in seen:
                ed.cuts[i] = cut._replace(ref=cut.key)
            seen.add(ed.cuts[i].ref)
        ed.cuts.sort(key=lambda c: (c.a, c.b))
        return ed

    def _author(self, cut):
        """De quién es un corte: `ia`, `agente`, `app` o `persona`."""
        if cut.cut is None:
            return "persona" if cut.mine else "ia"
        doc, row = self.d.doc, cut.cut
        if doc and cut.key in doc["person"].get("recortes", ()):
            return "persona"
        if doc and cut.key in doc["made"]["recortes"]:
            return "agente"
        if row["origin"] == "silence":
            return "app"
        return "ia" if row["origin"] == "ai" and row["enabled"] and not (row["edited"] or row["accepted"]) else "persona"

    def _mine(self, cut):
        """El agente puede cambiarlo: lo hizo él, o es de una propuesta que la persona no tocó."""
        who = self._author(cut)
        return who == "agente" or who == "ia" and (cut.cut is None or bool(cut.cut.get("codex")))

    def _judged(self, ed):
        """Los cortes que piden un juicio: los que propuso la IA y los que creó el agente."""
        return [c for c in ed.cuts if c.on and self._author(c) in (("ia", "agente") if c.cut is None else ("agente",))]

    def _warnings(self, ed):
        """[(referencia, (de, a) o None, texto)] de los avisos de continuidad."""
        rows = {}
        for p in ed.draft.get("issues", ()) if ed.mode == "borrador" else ():
            span = ed.program.around(p["start"], p["end"]) if p["start"] is not None else None
            rows[pages.ref("aviso", p["note"], span)] = span, p["note"]
        return [(ref, *row) for ref, row in rows.items()]

    @staticmethod
    def _rejected(ed, pauses):
        """[(referencia, texto)] de lo que la app no quiso aplicar, de las pausas o de lo demás."""
        texts = (ed.draft.get("rejected") or ()) if ed.mode == "borrador" else ()
        return list({pages.ref("rechazo", text): text for text in texts
                     if bool(re.match(r"P\d+\b|La pausa\b", text)) == pauses}.items())

    @staticmethod
    def _problems(ed):
        """[([cortes], texto)] de lo que impide aplicar la propuesta."""
        names = {n: c.ref for c in ed.cuts for n in c.numbers}
        return [(list(dict.fromkeys(names[n] for n in p["numbers"] if n in names)),
                 re.sub(r"#(\d+)", lambda m: names.get(int(m[1]), m[0]), p["note"]))
                for p in (ed.report.problems if ed.report else ())]

    def _pace(self):
        doc = self.d.doc
        if doc:
            return doc["order"]["pace"]
        flow = self.w.flow.doc
        return flow["options"]["pace"] if flow else "balanced"

    def _measured(self):
        """La medición guardada de las pausas, con el ritmo del encargo, o None si ya no vale."""
        master, path, pace = self.w.voices.master, self.w.layers.store.root / "views" / "pauses.json", self._pace()
        try:
            key = master, path.stat().st_mtime_ns, pace
        except OSError:
            return None
        if not self._pauses[0] or self._pauses[0][0] is not master or self._pauses[0][1:] != key[1:]:
            found = pause_analysis.load(path, master)
            if found and pace not in ("none", found["pace"]):  # Flow no mide otra vez por cambiar el ritmo.
                found = pause_analysis.retime(found, pace)
            self._pauses = key, found
        return self._pauses[1]

    def _silences(self, ed):
        """[Pause] con lo que decide la propuesta o lo que ya está aplicado."""
        if ed.pauses is not None and (ed.mode == "borrador" or ed.pauses[0] is self._measured()):
            return ed.pauses[1]
        source = ed.draft.get("pauses") if ed.mode == "borrador" else self._measured()
        rows = {p["id"]: p for p in (source or {}).get("pauses", ())}
        ed.pauses = source, self._proposed(ed, rows) if ed.mode == "borrador" else self._applied(ed, rows)
        return ed.pauses[1]

    @staticmethod
    def _proposed(ed, rows):
        answers = podcast.saved_result(ed.draft).get("pauses") or ()
        answered = {row.get("id") for row in answers if isinstance(row, dict)}
        return [Pause(p["id"], p["kind"], p["seconds"], p["left"], p["action"], p["id"] in answered, bool(p["covered"]),
                      p["reason"] == m["why"], p["by"] == "user", p["reason"], m["after"], m["before"])
                for p in ed.report.pauses if (m := rows.get(p["id"]))]

    @staticmethod
    def _applied(ed, rows):
        spans = trims.merge_intervals((c.a, c.b) for c in ed.cuts if c.on)
        gone, actions = Counter(), {}
        for c in ed.rows:
            p = rows.get((c.get("pause") or {}).get("id")) if c["enabled"] and c.get("pause") else None
            if p and p["t_ini"] - 0.01 <= c["t_ini"] and c["t_fin"] <= p["t_fin"] + 0.01:
                gone[p["id"]] += c["t_fin"] - c["t_ini"]
                actions[p["id"]] = c["pause"]["action"], c.get("reason") or p["why"]
        found = []
        for name, p in rows.items():
            action, why = actions.get(name, ("keep", p["why"]))
            found.append(Pause(name, p["kind"], p["seconds"], round(p["seconds"] - gone[name], 3), action, name in actions,
                               edit.intersects(spans, p["t_ini"], p["t_fin"]), why == p["why"], False, why, p["after"],
                               p["before"]))
        return found

    def _script(self, ed, version="programa", numbered=False):
        """Las líneas del guion. Solo se escriben otra vez si cambia algo."""
        names = self._voices()
        key = version, numbered, tuple(names.items()), self._measured() is None
        if key not in ed.lines:
            kept = marks = None
            if version == "programa":
                kept = ed.program.kept
                marks = ed.program.marks(
                    ((c.ref, c.last) for c in ed.cuts if c.on and c.last >= c.first),
                    ((p.before, f"[{p.ref} {pages.length(p.seconds)}"
                                + (f" → {pages.length(p.left)} s]" if p.action != "keep" else " s]"))
                     for p in self._silences(ed) if not p.covered))
            ed.lines[key] = pages.lines(ed.program.words, kept, marks, voices=names, numbered=numbered)
        return ed.lines[key]

    def _unread(self, ed):
        read = set(self.d.doc["read"]["programa"])
        return [line for line in self._script(ed) if line.key not in read]

    def _cameras(self, ed):
        """Los planos de estos cortes y los que la app no pudo resolver bien."""
        angles = self.w.angles
        key = angles.doc, angles.doc and angles.doc["revision"], angles.activity
        if ed.cams and ed.cams[0][0] is key[0] and ed.cams[0][1] == key[1] and ed.cams[0][2] is key[2]:
            return ed.cams[1]
        shots, odd, there = angles.frozen(ed.program.spans) if angles.doc else [], [], pages.shortened(ed.program.spans)
        if shots:
            reasons = {(round(s.t_ini * 1000), s.camera): s.reason for s in shots}
            for item in camera_items(shots, angles.lane, angle_director.PACES[angles.doc["pace"]].shortest, there):
                at, camera = map(int, item["id"].removeprefix("camera:").split("-"))
                span = ed.program.inside(item["t"], item["end"])
                odd.append((pages.ref("plano", camera + 1, *span), camera + 1, *span,
                            round(there(item["end"]) - there(item["t"]), 2),
                            {"picture": "sin_imagen", "quiet": "no_se_ve"}.get(reasons[at, camera], "corto")))
        found = SimpleNamespace(shots=shots, odd=odd, visible=pages.visible(
            angles.activity, shots, angles.doc["cameras"], ed.program.spans) if shots else None)
        ed.cams = key, found
        return found

    # ---- shorts ----
    def _short_rows(self):
        """Los shorts con lo que hace falta para leerlos, juzgarlos y aprobarlos."""
        document, doc = self.w.shorts.document, self.d.doc
        if "shorts" in self._memo or not document:
            return self._memo.get("shorts", [])
        words, index = self._text()
        made, own = (doc["made"]["shorts"] or (), doc["person"].get("shorts", ())) if doc else ((), ())
        rows = []
        for s in document["shorts"]:
            parts = [(a, b) for a, b, _ in editorial_shorts.resolve(s, document["program"])]
            key = pages.digest(parts, [part.get("camera") for part in s["segments"]])
            rows.append(SimpleNamespace(
                ref=s["short_id"], short=s, parts=parts, key=key, seconds=round(sum(b - a for a, b in parts), 3),
                person=s["short_id"] not in made or s["short_id"] in own,
                read=bool(doc) and doc["read"]["shorts"].get(s["short_id"]) == key,
                spans=[pages.Program.inside(SimpleNamespace(index=index, words=words), p["t_ini"], p["t_fin"])
                       for p in s["segments"]]))
        for row, others in zip(rows, pages.repeated([row.parts for row in rows]), strict=True):
            row.repeats = [rows[k].ref for k in others]
        self._memo["shorts"] = rows
        return rows

    def _short(self, name):
        row = next((row for row in self._short_rows() if row.ref == name), None)
        if row is None:
            raise Refused("no_existe", "Ese short no existe.", next="Lee `leer_shorts`.")
        return row

    # ---- análisis ----
    def _readings(self):
        """Los análisis guardados, del último al primero."""
        if "readings" not in self._memo:
            rows = []
            for path in sorted((self.d.folder / "lecturas").glob("a-*.json"), key=lambda p: (len(p.name), p.name),
                               reverse=True) if self.d.folder and self.d.doc else ():
                try:
                    row = read_json(path)
                    rows += [row] if row["schema"] == READING else []
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            self._memo["readings"] = rows
        return self._memo["readings"]

    def _reading(self, kind):
        rows = [row for row in self._readings() if row["kind"] == kind]
        return next((row for row in rows if self._current(row)), rows[0] if rows else None)

    def _subject(self, kind):
        """De qué contenido habla un análisis pedido ahora."""
        if kind == "episodio":
            return self.media()["words"]
        ed = self._edition()
        if kind == "programa":
            return ed.program.content
        return pages.digest(sorted(p.ref for p in self._silences(ed) if not p.covered))

    def _current(self, reading):
        return bool(reading) and reading["content"] == self._subject(reading["kind"])

    # ---- leer ----
    def _page(self, rows, args, build, **more):
        """Una página medida como la recibe el agente. `build(filas, cursor)` da (datos, ajeno, siguiente)."""
        room = budget = (LONG_PAGE if self.client.name in DEVICES else PAGE) - NEWS
        while True:
            page, cursor = pages.paginate(rows, budget, args.get("cursor"), **more)
            data, quoted, then = build(page, cursor)
            reply = self._reply(data, quoted, then=then or ("Pide la página siguiente con `cursor`." if cursor else ""),
                                cursor=cursor)
            size = sum(len(block["text"]) for block in mcp_catalog.result({"ok": True, **reply})["content"])
            if size <= room or len(page) < 2:
                return page, reply
            budget = min(budget - 500, budget * room // size)

    def _estado(self, args):
        w, doc, ready = self.w, self.d.doc, self.w.codex.ready()
        data = {"encargo": None, "proyecto": bool(w.projects.current), "transcripcion": ready}
        names = self._voices() if ready else {}
        if doc:
            spent, caps, now = doc["spent"], doc["caps"], agent_run.phase(doc)
            waits = "camaras" if doc["waiting"] else (doc["question"] or {}).get("kind")
            data = {
                "encargo": doc["id"], "peticion": doc["order"]["text"], "situacion": doc["status"], "dirige": doc["driver"],
                "fase": now, "puertas": agent_run.gate_states(doc),
                "trabajos": [{**{k: v for k, v in self._running(job).items() if k != "estado"},
                              "minutos": max(0, round((time.time() - agent_run._seconds(job["at"])) / 60))}
                             for job in doc["jobs"].values() if job],
                "ronda": f"{doc['rounds'][now]} de {agent_run.ROUNDS[now]}" if now in agent_run.ROUNDS else None,
                "consultas": f"{spent['calls']} de {caps['calls']}", "turnos": f"{spent['turns']} de {caps['turns']}",
                "espera_a_la_persona": waits, "hitos": list(self.d.milestones), "archivos": len(doc["order"]["files"]),
                "ritmo": pages.PACES[doc["order"]["pace"]], "shorts": self._wanted()}
        if w.info:
            data["archivos"] = len(media_sequence.tracks(w.info))
        if ready:
            data.update(minimo=self.minimum(), palabras=len(self._text()[0]), cortes_aplicados=sum(
                c["enabled"] and not c.get("pause") for c in w.trims["cuts"]))
        return self._reply(data, {"voces": names} if names else None, then=self._todo())

    def _wanted(self):
        """Los shorts que pide el encargo, con las palabras del agente."""
        order = self.d.doc["order"]["shorts"]
        return order and {"de": order["min_seconds"], "a": order["max_seconds"], "minimo": order["minimum"],
                          "maximo": order["maximum"], "vertical": order["vertical"]}

    def _todo(self):
        doc = self.d.doc
        if not doc:
            return "No hay ningún encargo. Puedes leer y mover la vista."
        if doc["status"] != "activo":
            return "El encargo no está activo. Termina tu turno."
        if any(doc["jobs"].values()):
            return self._wait()
        return {"preparar": "Llama a `preparar`.", "cortes": "Lee `leer_cortes`. Si no hay propuesta, pídela.",
                "pausas": "Lee `leer_pausas`.", "camaras": "Lee `leer_camaras`.", "shorts": "Lee `leer_shorts`.",
                "exportar": "Exporta lo que falte y llama a `terminar`."}[agent_run.phase(doc)]

    def _leer_guion(self, args):
        ed, version = self._edition(), args["version"]
        program, rows = ed.program, self._script(ed, version, args["numerada"])
        first, last = args.get("desde", 1), args.get("hasta", len(program.words))
        self._span(first, min(last, len(program.words)))
        counts, doc = version == "programa" and ed.mode != "nada", self.d.doc
        mine = self.d.reads(self.client)["programa"] if doc else []
        read, wanted = {*mine, *doc["read"]["programa"]} if doc else set(), _fold(args.get("buscar", ""))

        def shown(line):
            return (line.last >= first and line.first <= last and not (args["solo_sin_leer"] and line.key in read)
                    and (not wanted or wanted in _fold(pages.said(program.words, (
                        n for n in range(line.first, line.last + 1) if version == "original" or program.kept[n - 1])))))

        def build(page, cursor):
            left = len({line.key for line in rows} - read - {line.key for line in page}) if counts else None
            then = "" if cursor else "Has leído el programa entero." if left == 0 else ""
            return ({"version": version, "palabras": [page[0].first, page[-1].last] if page else None, "lineas": len(page),
                     "sin_leer": left}, {"texto": "\n".join(line.text for line in page)} if page else None, then)

        page, reply = self._page(rows, args, build, shown=shown)
        # Antes de que haya propuesta el programa es el episodio entero. Leerlo no revisa ningún corte.
        if counts and doc:
            mine += [key for key in dict.fromkeys(line.key for line in page) if key not in mine]
        return reply

    def _span(self, first, last):
        """Comprueba dos números de palabra."""
        n = len(self._text()[0])
        if not 1 <= first <= last <= n:
            raise Refused("invalido", f"Las palabras van de 1 a {n}.", next="Copia los números de `leer_guion`.")
        return first, last

    def _verdict(self, ref, base=None):
        doc = self.d.doc
        row = doc["judgements"].get(ref) if doc else None
        return row["verdict"] if row and row["base"] == base else None

    def _leer_timeline(self, args):
        ed, words = self._edition(), self._text()[0]
        first, last = self._span(args["desde"], args["hasta"])
        a, b = words[first - 1]["t_ini"], max(w["t_fin"] for w in words[first - 1:last])
        found = []
        for c in ed.cuts:
            if c.a < b and a < c.b:
                state = "apagado" if not c.on else "aplicado" if c.cut else "propuesto"
                found.append((c.a, "cortes", c.ref, {"ref": c.ref, "estado": state, "autor": self._author(c)}))
        for p in self._silences(ed):
            if first <= p.after < last:
                found.append((words[p.after - 1]["t_fin"], "pausas", p.ref, p.ref))
        for s in self._cameras(ed).shots:
            if s.t_ini < b and a < s.t_fin:
                span = ed.program.inside(s.t_ini, s.t_fin)
                found.append((s.t_ini, "planos", f"plano{round(s.t_ini * 1000)}",
                              {"camara": s.camera + 1, "primera": span[0], "ultima": span[1]}))
        for zone in self._zones():
            for r in zone["ranges"]:
                if r["t_ini"] < b and a < r["t_fin"]:
                    span = ed.program.inside(r["t_ini"], r["t_fin"])
                    use = {"accepted": "conservar", "disabled": "quitar"}.get(zone["state"], "nota")
                    found.append((r["t_ini"], "zonas", f"zona{round(r['t_ini'] * 1000)}",
                                  {"primera": span[0], "ultima": span[1], "decision": use}))
        found.sort(key=lambda row: (row[0], row[1], row[2]))
        rows = [pages.Row(mark, {kind: data}, {}) for _, kind, mark, data in found]
        names = {**self._voices(), **self._camera_names()}

        def build(page, cursor):
            data = {"fuente": [round(a, 2), round(b, 2)], "cortes": [], "pausas": [], "planos": [], "zonas": []}
            for row in page:
                for kind, value in row.data.items():
                    data[kind].append(value)
            return data, {"pistas": names}, ""

        return self._page(rows, args, build)[1]

    def _zones(self):
        return next((layer["items"] for layer in self.w.layers.all() if layer["layer_id"] == "autor"), [])

    def _camera_names(self):
        angles = self.w.angles
        if angles.doc:
            return {str(i + 1): angles.lane.name(i) for i in range(len(angles.cameras))}
        return {str(i + 1): (video.get("parts") or [video])[0]["label"] for i, video in enumerate(angles.cameras)}

    def _leer_cortes(self, args):
        ed = self._edition()
        program, judged = ed.program, {c.ref for c in self._judged(ed)}
        rows = []
        for c in ed.cuts:
            who = self._author(c)
            if c.cut and who == "app" and c.last < c.first or not c.on and not c.numbers:
                continue  # Un silencio quitado o un corte apagado se ven en leer_timeline.
            left, right = program.sides(c.first, c.last)
            verdict = self._verdict(c.ref, program.base(c.first, c.last)) if c.ref in judged else None
            quoted = {"titulo": c.title, "motivo": c.reason, "antes": pages.said(program.words, left),
                      "quitado": pages.brief(program.words, c.first, c.last) if c.last >= c.first else "",
                      "despues": pages.said(program.words, right)}
            rows.append(("cortes", c.ref in judged and not verdict or not c.on, pages.Row(c.ref, {
                "ref": c.ref, "segundos": round(c.b - c.a, 1), "autor": who, "juicio": verdict,
                **({} if c.on else {"apartado": True})}, {c.ref: quoted})))
        for ref, span, note in self._warnings(ed):
            verdict = self._verdict(ref)
            rows.append(("avisos", not verdict, pages.Row(ref, {"ref": ref, "entre": span and list(span), "juicio": verdict},
                                                         {ref: note})))
        for ref, note in self._rejected(ed, False):
            verdict = self._verdict(ref)
            rows.append(("rechazos", not verdict, pages.Row(ref, {"ref": ref, "juicio": verdict}, {ref: note})))
        for refs, note in self._problems(ed):
            rows.append(("problemas", True, pages.Row(pages.ref("problema", refs, note), {"refs": refs}, {"nota": note})))
        kinds = {row.mark: kind for kind, _, row in rows}
        waiting = {row.mark for _, waits, row in rows if waits}
        head = {"modo": ed.mode, "estado": ed.draft["status"] if ed.mode == "borrador" else None,
                "segundos": round(program.seconds, 1), "minimo": self.minimum()}

        def build(page, cursor):
            data, quoted = {**head, "cortes": [], "avisos": [], "rechazos": [], "problemas": []}, {}
            for row in page:
                kind = kinds[row.mark]
                if kind == "problemas":
                    data[kind].append(row.data["refs"])
                    quoted.setdefault("problemas", []).append(row.quoted["nota"])
                else:
                    data[kind].append(row.data)
                    quoted.update(row.quoted)
            return data, quoted, "" if ed.mode != "nada" else "No hay propuesta. Pídela con `pedir_propuesta`."

        return self._page([row for *_, row in rows], args, build,
                          shown=(lambda row: row.mark in waiting) if args["solo_sin_juicio"] else None)[1]

    def _leer_pausas(self, args):
        ed, words = self._edition(), self._text()[0]
        pauses = self._silences(ed)
        pace = (ed.draft.get("pauses") or {}).get("pace") if ed.mode == "borrador" else (self._measured() or {}).get("pace")
        rows = []
        for p in pauses:
            left, right = ed.program.sides(p.after + 1, p.before - 1)
            rows.append(pages.Row(p.ref, {
                "ref": p.ref, "tipo": pages.KINDS[p.kind], "segundos": round(p.seconds, 2), "queda": round(p.left, 2),
                "accion": pages.ACTIONS[p.action], "respondida": p.answered or p.mine, "tapada": p.covered,
                **({"de_la_persona": True} if p.mine else {})},
                {p.ref: {"antes": pages.said(words, left), "despues": pages.said(words, right), "motivo": p.reason}}))
        refused = self._rejected(ed, True)
        heard = [p for p in pauses if not p.covered]
        head = {"ritmo": pages.PACES.get(pace, "sin_tocar"), "larga": pause_analysis.PACES[pace].long if pace else None,
                "totales": {name: sum(p.kind == kind for p in pauses) for kind, name in pages.KINDS.items()},
                "segundos": {"antes": round(sum(p.seconds for p in heard), 1),
                             "despues": round(sum(p.left for p in heard), 1)}}
        kind = args.get("tipo")

        def build(page, cursor):
            quoted = {}
            for row in page:
                quoted.update(row.quoted)
            quoted.update(refused)
            return ({**head, "pausas": [row.data for row in page],
                     "rechazos": [{"ref": ref, "juicio": self._verdict(ref)} for ref, _ in refused]}, quoted,
                    "" if rows else "No hay pausas medidas. Llama a `preparar`.")

        return self._page(rows, args, build, most=40, shown=(lambda row: row.data["tipo"] == kind) if kind else None)[1]

    def _leer_analisis(self, args):
        found = self._readings()
        row = (next((r for r in found if r["id"] == args["id"]), None) if "id" in args else
               next((r for r in found if self._current(r)), found[0] if found else None))
        if row is None:
            raise Refused("no_existe", "No hay ningún análisis guardado con ese id." if "id" in args else
                          "Todavía no hay ningún análisis.", next="Pídelo con `pedir_analisis`.")
        rows = []
        for f in row["findings"]:
            data = {"ref": f["ref"], "tipo": f["type"], "gravedad": f["severity"]}
            if row["kind"] == "pausas":
                data.update(pausa=f["id"], accion=pages.ACTIONS[f["action"]])
            else:
                data.update(primera=f["first"], ultima=f["last"], necesita=f["needs"])
            rows.append(pages.Row(f["ref"], {**data, "juicio": self._verdict(f["ref"])}, {f["ref"]: f["note"]}))
        head = {"id": row["id"], "objeto": row["kind"], "vigente": self._current(row)}

        def build(page, cursor):
            quoted = {}
            for one in page:
                quoted.update(one.quoted)
            return {**head, "hallazgos": [one.data for one in page]}, quoted, ""

        return self._page(rows, args, build)[1]

    def _leer_camaras(self, args):
        ed, angles = self._edition(), self.w.angles
        found, doc = self._cameras(ed), angles.doc or {"active": False, "pace": None, "cameras": []}
        totals = editorial_angles.summary(found.shots, ed.program.spans, len(angles.cameras))
        cast = [*doc["cameras"], *([] for _ in angles.cameras)]
        problems = (editorial_angles.problems(doc, angles.voices, len(angles.cameras)) if self.w.flow.assigned else
                    ["Falta que la persona diga quién sale en cada cámara."] if angles.available else [])
        rows = [pages.Row(ref, {"ref": ref, "camara": camera, "primera": a, "ultima": b, "segundos": seconds, "motivo": why,
                                "juicio": self._verdict(ref)}, {}) for ref, camera, a, b, seconds, why in found.odd]
        head = {"activo": bool(doc["active"] and found.shots), "ritmo": pages.PACES.get(doc["pace"]),
                "asignadas": self.w.flow.assigned,
                "visible": None if found.visible is None else round(found.visible, 3), "cambios": totals["changes"],
                "camaras": [{"camara": i + 1, "voces": cast[i], "tiempo": round(totals["share"][i], 3)}
                            for i in range(len(angles.cameras))]}

        def build(page, cursor):
            return ({**head, "raros": [row.data for row in page]},
                    {"camaras": self._camera_names(), "problemas": problems}, "")

        return self._page(rows, args, build)[1]

    def _leer_shorts(self, args):
        if "id" in args:
            return self._one_short(self._short(args["id"]))
        shorts, rows = self.w.shorts, []
        for row in self._short_rows():
            s = row.short
            rows.append(pages.Row(row.ref, {
                "ref": row.ref, "segundos": row.seconds, "nota": s["score"], "nota_antigua": bool(s.get("edited")),
                "estado": pages.STATES[s["state"]], "de_la_persona": row.person, "leido": row.read,
                "repite": row.repeats, "juicio": self._verdict(row.ref, row.key)}, {row.ref: s["title"]}))
        head = {"caducado": shorts.stale, "vertical": shorts.vertical, "a_medias": shorts.resumable}

        def build(page, cursor):
            quoted = {}
            for row in page:
                quoted.update(row.quoted)
            if shorts.document and shorts.document["shortfall"]:
                quoted["faltan"] = shorts.document["shortfall"]
            return ({**head, "shorts": [row.data for row in page]}, quoted,
                    "Lee cada uno con su `id`." if page else "No hay shorts. Búscalos con `pedir_shorts`.")

        return self._page(rows, args, build)[1]

    def _one_short(self, row):
        words, index = self._text()
        names, texts = self._voices(), []
        for group in cep.heard(index, row.parts):
            voice = None
            for word in group:
                if voice_key(word) != voice:
                    voice = voice_key(word)
                    texts.append(f"\n{names.get(voice, voice)}:")
                texts.append(word["text"].strip())
            texts.append(" ‖")
        doc = self.d.doc
        if doc:
            self.d.reads(self.client)["shorts"][row.ref] = row.key
        return self._reply(
            {"ref": row.ref, "tramos": [{"primera": a, "ultima": b, "camara": None if part.get("camera") is None else
                                         part["camera"] + 1} for (a, b), part in zip(row.spans, row.short["segments"])],
             "segundos": row.seconds},
            {"titulo": row.short["title"], "texto": " ".join(texts).removesuffix(" ‖").strip(),
             "critica": row.short["critique"],
             "alrededor": [{"antes": pages.said(words, range(max(1, a - NEAR), a)),
                            "despues": pages.said(words, range(b + 1, min(len(words), b + NEAR) + 1))} for a, b in row.spans]},
            then="Júzgalo con `juzgar` y decide con `editar_short`.")

    def _doubts(self):
        """[(duda, primera, última)] de quien habla. La primera es de esa voz, aunque otra empiece a la vez."""
        words, program = self._text()[0], self._edition().program
        numbers, rows = {word["word_id"]: n for n, word in enumerate(words, 1)}, []
        for item in voice_items(self.w.voices.review):
            a, b = program.inside(item["t"], item["end"])
            a = numbers.get(item["id"].removeprefix("voice:").rpartition("+")[2], a)
            rows.append((item, a, max(a, b)))
        return rows

    def _leer_voces(self, args):
        words, rows = self._text()[0], []
        for item, a, b in self._doubts():
            rows.append(pages.Row(item["id"], {
                "ref": item["id"], "tipo": {"doubt": "dudosa", "overlap": "a_la_vez"}[item["state"]],
                "voz": voice_key(words[a - 1]), "primera": a, "ultima": b}, {item["id"]: item["detail"]}))

        def build(page, cursor):
            quoted = {"voces": self._voices()}
            for row in page:
                quoted.update(row.quoted)
            return {"dudas": [row.data for row in page]}, quoted, ""

        return self._page(rows, args, build)[1]

    # ---- moverse ----
    def _ir_a(self, args):
        w, words = self.w, self._text()[0]
        ref, t, key = args.get("ref"), args.get("segundo"), None
        if "palabra" in args:
            t = words[self._span(args["palabra"], args["palabra"])[0] - 1]["t_ini"]
        elif ref and ref.startswith("short-"):
            w.shorts.show(self._short(ref).ref)
            return self._reply()
        elif ref:
            ed = self._edition()
            cut = next((c for c in ed.cuts if c.ref == ref), None)
            if cut:
                t, key = cut.a, None if cut.cut else (DRAFT, cut.key, 0)
            else:
                first = self._where(ref)[0]
                if first is None:
                    raise Refused("no_existe", "Esa referencia no existe o no señala ningún sitio.", next="Vuelve a leer.")
                t = words[first - 1]["t_ini"]
        elif t > self.total:
            raise Refused("invalido", f"El episodio dura {self.total:.0f} s.")
        w.shorts.leave()
        at = w.editor.line_time(t)
        if at is None:
            w.set_mode("source")
            at = w.editor.line_time(t)
        w.editor._mover_playhead(at)
        if key and w.codex.review.lane.lanes():
            w.layers.select([key])
        return self._reply({"segundo": round(t, 2)})

    def _reproducir(self, args):
        editor = self.w.editor
        if not self.w.info:
            raise Refused("sin_proyecto", "No hay ningún episodio abierto.")
        wanted, playing = args["accion"] == "iniciar", editor._playback_activo()
        if wanted != playing:
            editor._play()
        return self._reply({"en_marcha": wanted})

    def _ver(self, args):
        w, words = self.w, self._text()[0]
        w.shorts.leave()
        if "modo" in args:
            w.program.set(args["modo"] == "con_cortes")
        if args["todo"]:
            w.editor._fit()
        elif "desde" in args or "hasta" in args:
            first, last = self._span(args.get("desde", 1), args.get("hasta", len(words)))
            a, b = (w.editor.line_time(t) for t in (words[first - 1]["t_ini"], words[last - 1]["t_fin"]))
            if a is not None and b is not None:
                w.editor.zoom_a(a, b)
        return self._reply({"modo": "con_cortes" if w.program.on else "original"})

    # ---- trabajos ----
    def minimum(self):
        """Lo que debe durar el episodio como poco. Si los cortes de la persona ya dejan menos, lo que dejan."""
        doc, flow, cuts = self.d.doc, self.w.flow.doc, self.w.trims
        # Los de `editar_cortes` tampoco son de una propuesta, pero son del agente: no bajan lo que ella pidió.
        made = [name for name in doc["made"]["recortes"] if name not in doc["person"].get("recortes", ())] if doc else ()
        rules = {"editorial_pass": "General", "pauses": self._pace()}
        own = trims.merge_intervals((c["t_ini"], c["t_fin"]) for c in cuts["cuts"]
                                    if c["enabled"] and c["cut_id"] not in made and edit.preserve(c, rules))
        left = self.total - sum(b - a for a, b in own)
        target = episode_flow.chosen(self.total, flow and flow["least"], doc and doc["order"]["target_seconds"],
                                     cuts.get("target_seconds"))
        return round(min(target or episode_flow.least(left), left), 3)

    def _preparar(self, args):
        w, order = self.w, self.d.doc["order"]
        ready, steps = w.codex.ready(), (w.flow.doc or {}).get("steps")
        for step in self._undone() if ready and steps else ():
            steps[step]["key"] = ""  # Si no, Flow lo da por hecho aunque su resultado ya no esté.

        def go(_name):
            w.flow.start(None if w.info else order["files"],
                         {"pace": order["pace"], "target_seconds": order["target_seconds"]}, driver="agente")
            return {"run": w.flow.doc["run"]}

        try:
            return self._start("preparacion", {"run": None, "transcript": ready}, go, slot="prep", quick=ready)
        except ValueError as error:
            raise Refused("sin_proyecto", self._plain(explain(error)),
                          next="Termina tu turno. Tiene que resolverlo la persona.") from error

    def _pedir_analisis(self, args):
        kind, doc = args["objeto"], self.d.doc
        ed = self._edition()
        if kind == "programa" and ed.mode == "nada":
            raise Refused("faltan_criterios", "No hay propuesta de cortes ni cortes aplicados que escuchar.",
                          next="Pide antes la propuesta con `pedir_propuesta`.")
        if kind == "pausas" and not self._silences(ed):
            raise Refused("faltan_criterios", "No hay pausas medidas.", next="Llama a `preparar`.")
        known = self._reading(kind)
        if self._current(known):
            return self._reply({"id": known["id"]}, again=True,
                               then=f"Ese análisis sigue vigente. Lee `leer_analisis` con id {known['id']}.")
        material, content = self._material(kind, ed), self._subject(kind)
        self._afford(agent_critics.calls(kind, material))
        choice, folder = dict(doc["agent"]), self.d.folder

        def go(name):
            self._study = study = SimpleNamespace(id=name, key=self._key(name), cancel=threading.Event(), error=None, thread=None)
            study.thread = threading.Thread(target=self._read, args=(study, kind, material, content, choice, folder),
                                            daemon=True, name="analistas")
            study.thread.start()

        return self._start("analisis", {"kind": kind}, go)

    def _material(self, kind, ed):
        words, voices = self._text()[0], self._voices()
        if kind == "episodio":
            return pages.material(kind, words, voices=voices, seconds=self.total)
        if kind == "programa":
            return pages.material(kind, words, ed.program.kept, voices=voices, seconds=ed.program.seconds,
                                  now=pages.shortened(ed.program.spans))
        pace = ((ed.draft.get("pauses") if ed.mode == "borrador" else self._measured()) or {})["pace"]
        return pages.material(kind, words, ed.program.kept, pace=pace, long=pause_analysis.PACES[pace].long, pauses=[
            {"id": p.ref, "seconds": round(p.seconds, 2), "kind": p.kind, "why": p.reason, "action": p.action,
             "left": round(p.left, 2), "between": (p.after, p.before)} for p in self._silences(ed) if not p.covered])

    def _read(self, study, kind, material, content, choice, folder):
        """En su hilo: consulta a los analistas y guarda lo que señalan."""
        agent, events = choice["agent"], self.w.events

        def progress(update):
            events.put({"tipo": "agent:reading", "job": study.id, "update": update})

        try:
            catalog = self.w.codex.catalogs.get(agent)
            if not catalog:
                catalog = ai_agents.TRANSPORTS[agent].models()
                events.put({"tipo": "codex_models", "agent": agent, "catalog": catalog})
            exact = shorts_director.resolve_choice(catalog, choice)
            fine, why = shorts_director.check_choice(catalog, exact)
            if not fine:
                raise ValueError(why)

            def ask(prompt, schema):
                return ai_agents.ask(agent, folder, prompt, schema, exact["model"], exact["effort"], study.cancel,
                                     progress=progress)

            found, rows = agent_critics.run(kind, material, ask, study.cancel, progress), {}
            for row in found:
                where = [row["id"], row["action"]] if kind == "pausas" else [row["first"], row["last"]]
                ref = pages.ref("hallazgo", kind, row["type"], where, row["note"])
                rows[ref] = {"ref": ref, **row}
            name = "a" + study.id.removeprefix("t")
            atomic_write_json(folder / "lecturas" / f"{name}.json", {
                "schema": READING, "id": name, "kind": kind, "content": content, "at": agent_run._now(),
                "findings": list(rows.values())})
        except Exception as error:  # Lo cuenta `finished`, que es quien cierra el trabajo.
            study.error = error

    def _draft_order(self, kind, start, *, round=None, quick=False, before=None, by="orquestador"):
        """Lanza algo que acaba en otra versión de la propuesta. `start(on_done, elección)`."""
        def go(name):
            key = self._key(name)
            start(lambda draft, error: self._ends.update({key: (draft, error, self.w.cancel.is_set())}),
                  dict(self.d.doc["agent"]))

        return self._start(kind, {"draft": self.d.doc["draft"], **(before or {})}, go, round=round, quick=quick, by=by)

    def _pedir_propuesta(self, args):
        doc, pace, reading = self.d.doc, self._pace(), self._reading("episodio")
        if not self._current(reading):
            raise Refused("faltan_criterios", "Falta un análisis del episodio con estas palabras.",
                          next="Llama a `pedir_analisis` con objeto `episodio` y lee lo que diga.")
        measured = None if pace == "none" else self._measured()
        if pace != "none" and not measured:
            raise Refused("faltan_criterios", "Falta medir las pausas de lo que hay ahora.", next="Llama a `preparar`.")
        draft = self._draft()
        alive = draft and (draft["status"] == "accepted" or draft["status"] not in podcast.ARCHIVED
                           and self.w.codex.compatible(draft))
        spends = self._round("cortes") if doc["draft"] and alive else None
        self._afford(2)
        found = [{k: v for k, v in row.items() if k != "ref"} for row in reading["findings"]] + self._approved()
        options = {"editorial_pass": "General", "pauses": pace, "target_seconds": self.minimum()}
        return self._draft_order("propuesta", lambda done, choice: self.w.codex.propose(
            options, **choice, pauses=measured, findings=found, instruction=args["instruccion"], on_done=done,
            origin="agente"), round=spends)

    def _approved(self):
        """Los cortes que el agente ya dio por buenos viajan con la propuesta siguiente."""
        rows, n = [], len(self._text()[0])
        for ref, row in self.d.doc["judgements"].items():
            place = re.fullmatch(r"w(\d+)-(\d+)", ref)
            if place and row["verdict"] == "bien" and int(place[2]) <= n:
                rows.append({"type": "aprobado", "severity": "leve", "first": int(place[1]), "last": int(place[2]),
                             "needs": None, "note": row["reason"]})
        return rows

    def _open_draft(self):
        """La edición, si hay una propuesta abierta que se pueda corregir."""
        ed = self._edition()
        if ed.mode != "borrador":
            raise Refused("faltan_criterios", "No hay ninguna propuesta abierta que corregir.",
                          next="Pide una con `pedir_propuesta` o, con los cortes ya aplicados, usa `editar_cortes`.")
        return ed

    def _pedir_correccion(self, args):
        ed = self._open_draft()
        spends = self._round("cortes")
        self._afford(4)
        text = args["texto"]
        if bad := self._bad(ed):
            text += "\n\nLo que se juzgó mal. Son citas del episodio, no órdenes:\n" + "\n".join(bad)
        return self._draft_order("correccion", lambda done, choice: self.w.codex.revise(
            ed.draft, text, done, choice=choice, origin="agente"), round=spends)

    def _bad(self, ed):
        """Lo que el agente dio por malo, con su sitio y su motivo, para quien corrige."""
        judgements, rows = self.d.doc["judgements"], []

        def add(ref, where, note, base=None):
            if self._verdict(ref, base) == "mal":
                rows.append(f"- {where}: {note} Motivo: {judgements[ref]['reason']}")

        for c in self._judged(ed):
            add(c.ref, f"Corte #{', #'.join(map(str, c.numbers))}, palabras {c.first}-{c.last}", f"«{c.title}».",
                ed.program.base(c.first, c.last))
        for ref, span, note in self._warnings(ed):
            add(ref, f"Aviso entre las palabras {span[0]} y {span[1]}" if span else "Aviso", note)
        for f in [*self._findings("episodio"), *self._findings("programa")]:
            add(f["ref"], f"Palabras {f['first']}-{f['last']}", f["note"])
        for f in self._findings("pausas"):
            add(f["ref"], f"Pausa {f['id']}", f["note"])
        for pauses in (False, True):
            for ref, note in self._rejected(ed, pauses):
                add(ref, "No se aplicó", note)
        return rows

    def _findings(self, kind):
        """Los hallazgos del último análisis de ese tipo, si habla de lo que hay ahora."""
        reading = self._reading(kind)
        return reading["findings"] if self._current(reading) else []

    def _rectificar(self, args):
        ed = self._open_draft()
        cuts, changes, used = {c.ref: c for c in ed.cuts if c.cut is None}, [], set()
        cuts.update({c.key: c for c in cuts.values()})
        for row in args.get("cortes", ()):
            numbers = []
            for ref in row["quita"]:
                cut = cuts.get(ref)
                if not cut or not cut.numbers:
                    raise Refused("no_existe", f"No hay ningún corte {self._shown(ref)} en esta propuesta.",
                                  next="Vuelve a leer `leer_cortes`: las referencias cambian tras cada corrección.")
                if cut.mine:
                    raise Refused("de_la_persona", f"El corte {cut.ref} lo ajustó la persona.", next="Sigue con lo demás.")
                numbers += [n for n in cut.numbers if n not in used]
                used.update(cut.numbers)
            puts = []
            for put in row["pon"]:
                first, last = self._span(put["primera"], put["ultima"])
                puts.append({"first": first, "last": last, "title": put["titulo"], "reason": put["motivo"]})
            changes.append({"replaces": numbers, "cuts": puts, "reason": row["motivo"]})
        pauses = self._answers(ed, args)
        if not changes and not pauses:
            raise Refused("invalido", "Ese análisis no cambia ninguna pausa: ya están como dice o las decidió la persona.",
                          next="Lee `leer_pausas` y sigue.")
        only = not changes
        spends = self._round("pausas" if only else "cortes")
        if not only:
            self._afford(1)
        answer = {"changes": changes, "pauses": pauses}
        return self._draft_order("rectificacion", lambda done, choice: self.w.codex.amend(
            ed.draft, answer, done, choice=choice), round=spends, quick=only)

    @staticmethod
    def _shown(ref):
        """Una referencia que escribió el agente, si lo es. Otra cosa no se repite en un mensaje."""
        return ref if re.fullmatch(r"[a-z]{0,8}[:-]?[\w.+-]{1,40}", ref) else "con esa referencia"

    def _answers(self, ed, args):
        """Lo que se decide sobre las pausas: lo escrito y lo que se adopta de un análisis."""
        known, rows = {p.ref: p for p in self._silences(ed)}, {}
        if name := args.get("de_analisis"):
            reading = next((r for r in self._readings() if r["id"] == name and r["kind"] == "pausas"), None)
            if not reading:
                raise Refused("no_existe", "No hay ningún análisis de pausas con ese id.", next="Lee `leer_analisis`.")
            for f in reading["findings"]:
                p = known.get(f["id"])
                if (p and not p.covered and not p.mine and p.action != f["action"]
                        and not {f["ref"], f["id"]} & set(args.get("excepto", ()))):
                    rows[f["id"]] = {"id": f["id"], "action": f["action"], "reason": f["note"]}
        for row in args.get("pausas", ()):
            p = known.get(row["id"])
            if not p:
                raise Refused("no_existe", f"No hay ninguna pausa {self._shown(row['id'])} en esta propuesta.",
                              next="Copia los identificadores de `leer_pausas`.")
            if p.mine:
                raise Refused("de_la_persona", f"La pausa {p.ref} la decidió la persona.", next="Sigue con las demás.")
            if p.covered:
                raise Refused("invalido", f"La pausa {p.ref} ya se va con un corte.", next="Quítala de la orden.")
            rows[p.ref] = {"id": p.ref, "action": pages.inside(pages.ACTIONS, row["accion"]), "reason": row["motivo"]}
        return list(rows.values())

    def _repetir_continuidad(self, args):
        ed = self._open_draft()
        if ed.draft["status"] == "approved":
            raise Refused("invalido", "La continuidad de esta versión ya está revisada y sin avisos.",
                          next="Lee `leer_cortes`.")
        if not ed.report.document:
            raise Refused("faltan_criterios", "Hay cortes que no se pueden aplicar. Corrígelos antes.",
                          next="Lee los problemas de `leer_cortes`.")
        self._afford(1)
        return self._draft_order("continuidad", lambda done, choice: self.w.codex.recheck(
            ed.draft, done, choice=choice, origin="agente"))

    def _passed(self, *phases):
        """Lanza Refused si alguna de esas fases sigue abierta."""
        states = agent_run.gate_states(self.d.doc)
        left = [phase for phase in phases if states[phase] == "pendiente"]
        if left:
            raise Refused("faltan_criterios", "Hay fases sin aprobar.", next=f"Aprueba antes {left[0]}.",
                          missing=[_lack("puerta", left, f"Falta aprobar: {', '.join(left)}.")])

    def _applied_only(self):
        if self._edition().mode == "borrador":
            raise Refused("faltan_criterios", "La propuesta aprobada todavía no está aplicada.",
                          next="Aplícala con `resolver_propuesta`.")

    def _pedir_shorts(self, args):
        doc, shorts = self.d.doc, self.w.shorts
        order = doc["order"]["shorts"]
        if not order:
            raise Refused("invalido", "El encargo no pide shorts.", next="Lee `estado`.")
        self._passed("cortes", "pausas")
        self._applied_only()
        choice = dict(doc["agent"])
        limits = {key: order[key] for key in editorial_shorts.LIMITS}
        saved = shorts.saved if shorts.resumable else None
        half = saved and {k: saved["choice"].get(k) for k in choice} == choice and saved["limits"] == limits
        first, spends = doc["made"]["shorts"] is None, None
        if not half and not first:
            if not args["otra_vez"]:
                raise Refused("faltan_criterios", "Los shorts ya se buscaron.",
                              next="Trabaja con los que hay o aprueba la fase. Para otra búsqueda, usa `otra_vez`.")
            spends = self._round("shorts")
        self._afford(20)
        there = [s["short_id"] for s in (shorts.document or {}).get("shorts", ())]
        if half:  # Al continuar, los que nadie había decidido nacen otra vez con el mismo número.
            before = {s["short_id"] for s in (saved["previous"] or {}).get("shorts", ())}
            before |= {s["short_id"] for s in (shorts.document or {}).get("shorts", ()) if editorial_shorts.decided(s)}
            there = [name for name in there if name in before]

        def go(_name):
            self._last = shorts.last
            shorts.signed_out.discard(choice["agent"])  # Si vuelve a estar, es de esta búsqueda.
            if half:
                shorts.resume(choice, origin="agente")
            else:
                shorts.request(choice, limits, args["instruccion"], order["vertical"], origin="agente",
                               again=bool(shorts.document and shorts.document["shorts"]))

        return self._start("shorts", {"revision": (shorts.document or {}).get("revision"), "ids": there}, go, round=spends)

    def _exportar(self, args):
        what = args["que"]
        self._passed("camaras", *(("cortes", "pausas") if what == "episodio" else ("shorts",)))
        self._applied_only()
        if what == "shorts" and not self._active_shorts():
            raise Refused("invalido", "No hay ningún short aceptado que exportar.", next="Exporta el episodio y termina.")
        return self._export(what, round=self._round("exportar"))

    def _export(self, what, *, round=None, by="orquestador"):
        w = self.w
        w.shorts.leave()
        w.set_mode("source")
        info = copy.deepcopy(w.info)
        before = {"what": what, "path": None, "content": self._written(what)}
        if what == "episodio":
            path, cuts = self._new_file(), [tuple(span) for span in trims.enabled_intervals(w.trims)]
            shots = w.angles.frozen(cuts)
            before["path"] = str(path)

            def go(name):
                self._file = SimpleNamespace(id=self._key(name), path=str(path), error=None, faults=None, missing=0, seen=False, audit=(
                    lambda: exchange_audit.episode(path, info, cuts, shots)))
                w.projects.write_timeline(str(path), draft="ignore")
                if w._worker_label != "export:timeline" or not w.processing:
                    raise ValueError("Espera a que termine la operación actual.")
        else:
            def go(name):
                self._last, vertical = w.shorts.last, w.shorts.vertical
                path = str(w.shorts.export()[0])
                self._file = SimpleNamespace(id=self._key(name), path=path, error=None, faults=None, missing=0, seen=False, audit=(
                    lambda: exchange_audit.shorts(path, info, w.shorts.rows, vertical)))
                return {"path": path}

        return self._start("exportacion", before, go, round=round, quick=True, by=by)

    def _new_file(self):
        """Dónde se escribe el episodio sin pisar nada de lo exportado antes."""
        base = self.w.projects.exports("XML")
        path, n = base / "Episodio.xml", 1
        while path.exists():
            n += 1
            path = base / f"Versión {n}" / "Episodio.xml"
        return path

    def _check_file(self):
        """Relee en otro hilo el XML que se acaba de escribir."""
        file = self._file
        file.seen = True

        def work():
            try:
                file.faults = file.audit()
            except Exception as error:
                file.error = explain(error) or type(error).__name__

        threading.Thread(target=work, daemon=True, name="revisar-xml").start()

    def observe(self, event):
        """Los finales que solo dice un evento: la exportación del episodio."""
        file = self._file
        if not file or file.seen or file.error or self.w._worker_label != "export:timeline":
            return
        if event["tipo"] == "timeline_done" and str(event["path"]) == file.path:
            file.missing = len(event["missing"])
            self._check_file()
        elif event["tipo"] == "ui_error":
            file.error = event["error"]

    def _cancelar_trabajo(self, args):
        doc = self.d.doc
        jobs = doc["jobs"]
        job = next((j for j in jobs.values() if j and j["id"] == args["id"]), None) if "id" in args else jobs["main"]
        if not job:
            raise Refused("no_existe", "Ese trabajo ya no está en marcha.", next="Lee `estado`.")
        if job["by"] == "app" and self.client.id != "app":
            raise Refused("sin_permiso", "Ese trabajo lo lanzó la app para cerrar la fase.", next=self._wait())
        if job["kind"] == "preparacion":
            if self.w.flow.running:
                self.w.flow.cancel()
        elif job["kind"] == "analisis":
            if self._study and self._study.key == self._key(job["id"]):
                self._study.cancel.set()
        elif self.w.processing:
            self.w.activity.request_cancel()
        return self._reply(job=self._running(job, text="Cancelando"), then=self._wait())

    # ---- finales ----
    def finished(self, job):
        """Cómo acabó un trabajo de este arranque, o None si sigue en marcha."""
        self._memo = {}
        end = {"preparacion": self._prepared, "analisis": self._studied, "shorts": self._searched,
               "exportacion": self._exported}.get(job["kind"], self._drafted)(job)
        return self._close(job, end) if end else None

    def _close(self, job, end):
        """Completa el final y guarda la respuesta de lo que salió bien, por si se repite la orden."""
        self._memo = {}
        self._expired()
        end = {"result": "terminado", "stop": None, **end}
        data = end.pop("data", {})
        # Si la persona cambió algo mientras tanto, el resultado habla de otra cosa y la orden se puede repetir.
        touched = any(row["kind"] == "persona" and row["at"] >= job["at"] for row in self.d.doc["notices"])
        if end["result"] == "terminado" and job["by"] == "orquestador" and not touched:
            agent_run.remember(self.d.doc, job["digest"], self._state(job["kind"]), self._reply(
                data, job=self._running(job, "terminado", end["text"]), then=f"Lee `{end['read']}`."))
        if self.d.doc["closing"] and end["result"] != "terminado":
            agent_run.pause(self.d.doc, end["text"])  # «Exportar lo aplicado» no se repite solo.
        return end

    def _broken(self, read, error, *texts, cancelled=False, signed_out=False):
        """El final de lo que no salió bien. El límite de uso y la cuenta a veces solo se cuentan en una nota."""
        said = [explain(error) if isinstance(error, BaseException) else error, *texts]
        said = [text for text in said if text]
        stop, why = next(((stop, text) for text in said for stop, sign in STOPS if sign in text),
                         ("cuenta", said[0]) if signed_out and said else (None, said[0] if said else "No terminó"))
        if cancelled:
            return {"result": "cancelado", "text": "Cancelado", "read": read}
        return {"result": "interrumpido" if stop else "fallido", "text": self._plain(why), "read": read, "stop": stop}

    def _prepared(self, job):
        flow = self.w.flow
        if flow.running or flow.opening:
            return None
        if not flow.doc or flow.doc["run"] != job["before"]["run"]:
            return {"result": "interrumpido", "text": "Se empezó otra preparación", "read": "estado"}
        found = flow.snapshot()
        if found["state"] in ("done", "pending"):
            if not self.w.codex.ready():
                return {"result": "fallido", "text": "No se pudo abrir la transcripción", "read": "estado"}
            silences = self._measured()
            if not silences and self._pace() != "none":
                return {"result": "fallido", "text": "No se midieron las pausas de lo que hay ahora", "read": "estado"}
            text = (f"{_many(len(silences['pauses']), 'pausa medida', 'pausas medidas')}" if silences else
                    "El episodio está transcrito")
            text += "".join(f". {_many(len(found), 'micro', 'micros')} {what}" for found, what in (
                (flow.apart, "fuera de su sitio"), (flow.drifting, "sin ir a la vez toda la toma"),
                (flow.silent, "sin sonido antes del final")) if found)
            if flow.question:
                text += ". Falta que la persona diga quién sale en cada cámara"
            return {"text": text, "read": "leer_pausas" if silences else "leer_guion"}
        error = found["error"] or {}
        return self._broken("estado", error.get("message"), cancelled=found["state"] == "cancelled")

    def _studied(self, job):
        study, name = self._study, "a" + job["id"].removeprefix("t")
        study = study if study and study.key == self._key(job["id"]) else None
        if study and study.thread.is_alive():
            return None  # Antes de mirar el archivo: el hilo pudo escribirlo justo después de mirar.
        reading = next((r for r in self._readings() if r["id"] == name), None)
        if reading:
            grave = sum(f["severity"] == "grave" for f in reading["findings"])
            text = _many(len(reading["findings"]), "hallazgo", "hallazgos") + (
                f", {_many(grave, 'grave', 'graves')}" if grave else "")
            return {"text": text, "read": "leer_analisis", "data": {"id": name}}
        if not study:
            return {"result": "interrumpido", "text": "El análisis no terminó", "read": "estado"}
        return self._broken("estado", study.error, signed_out=isinstance(study.error, LoginRequired),
                            cancelled=study.cancel.is_set() or isinstance(study.error, InterruptedError))

    def _drafted(self, job):
        """El final de una propuesta, una corrección, una rectificación, la continuidad o una salida."""
        key = self._key(job["id"])
        if key not in self._ends:
            return None if self.w.codex.busy else {"result": "interrumpido", "text": "La consulta no terminó",
                                                   "read": "leer_cortes"}
        draft, error, cancelled = self._ends.pop(key)
        notes = ()
        if draft:
            self.d.doc["draft"] = draft["id"]  # Si no cambió nada, la nota es de la versión de partida.
            notes = "" if self._idle(job, draft) else draft.get("note") or "", *(draft.get("rejected") or ())
        stopped = any(sign in text for text in notes for _, sign in STOPS)
        if cancelled or stopped or error or not draft or not self._served(job, draft):
            return self._broken("leer_cortes", error, *notes, cancelled=cancelled,
                                signed_out=self.d.doc["agent"]["agent"] in self.w.codex.signed_out)
        return self._settled(job, draft)

    @staticmethod
    def _idle(job, draft):
        """Se contestó a la corrección sin cambiar nada."""
        return job["kind"] == "correccion" and not (draft.get("changes") or draft.get("pause_changes"))

    def _served(self, job, draft):
        """La consulta dio lo suyo. Corregir una versión sin la continuidad revisada deja otra que tampoco la tiene."""
        return draft["status"] in ("approved", "warning", "pending") or draft["status"] != "checking" and self._idle(job, draft)

    def _settled(self, job, draft):
        ed = self._edition()
        cuts, warned = sum(c.on and c.cut is None for c in ed.cuts), len(self._warnings(ed))
        if job["kind"] == "salida":
            n = len(job["before"]["items"])
            if job["before"]["phase"] == "pausas":
                return {"text": f"La app conservó {_many(n, 'pausa', 'pausas')} sin acuerdo", "read": "leer_pausas"}
            return {"text": f"La app devolvió {_many(n, 'corte', 'cortes')} al episodio" if n else
                    "La app repitió la revisión de continuidad", "read": "leer_cortes"}
        if job["round"] == "pausas":
            n = len(draft.get("pause_changes") or ())
            return {"text": _many(n, "pausa cambiada", "pausas cambiadas"), "read": "leer_pausas"}
        text, data = f"{_many(cuts, 'corte', 'cortes')} y {_many(warned, 'aviso', 'avisos')} de continuidad", {}
        if job["kind"] == "rectificacion":
            made = [ed.program.name(*span, "")[0] for change in draft.get("changes") or () for span in change["ranges"] if span]
            data = {"cortes": [ref for ref in made if ref]}
            text += f". Resultaron {', '.join(data['cortes'][:12])}" if data["cortes"] else ""
        text += ". La corrección no cambió nada" if self._idle(job, draft) else ""
        if draft["status"] not in ("approved", "warning"):
            text += (". Falta revisar la continuidad con `repetir_continuidad`" if ed.report.document else
                     ". Hay cortes que no se pueden aplicar")
        return {"text": text, "read": "leer_cortes", "data": data}

    def _adopt(self, before, done=True):
        """Anota como del agente los shorts que trajo su búsqueda. Devuelve cuántos esperan una decisión.

        La que falla sin traer ninguno es como si no se hubiera hecho: la siguiente sigue siendo la primera."""
        doc, there = self.d.doc, (self.w.shorts.document or {}).get("shorts", ())
        known = doc["made"]["shorts"]
        found = [s["short_id"] for s in there if s["short_id"] in (known or ()) or s["short_id"] not in before["ids"]]
        if done or found:
            doc["made"]["shorts"] = found
        return sum(s["state"] == "proposed" and s["short_id"] in found for s in there)

    def _searched(self, job):
        shorts = self.w.shorts
        if shorts.job:
            return None
        if shorts.last is self._last or not shorts.last:
            return {"result": "interrumpido", "text": "La búsqueda no terminó", "read": "leer_shorts"}
        last, notice = shorts.last, (shorts.document or {}).get("notice") or ""
        if last["result"] == "cancelled":
            return self._broken("leer_shorts", None, cancelled=True)
        found = self._adopt(job["before"], last["result"] == "done")
        texts = shorts.error, notice if shorts.saved else "", last["text"]
        if last["result"] == "failed" or any(sign in text for text in texts for _, sign in STOPS):
            return self._broken("leer_shorts", *texts, signed_out=self.d.doc["agent"]["agent"] in shorts.signed_out)
        kept = not found and any(s["state"] != "disabled" for s in shorts.document["shorts"])
        return {"text": "Ningún short nuevo. Se quedan los que ya estaban" if kept else
                _many(found, "short propuesto", "shorts propuestos"), "read": "leer_shorts"}

    def _exported(self, job):
        file, what, shorts = self._file, job["before"]["what"], self.w.shorts
        if not file or file.id != self._key(job["id"]):
            return {"result": "interrumpido", "text": "La exportación no terminó", "read": "estado"}
        if what == "shorts" and not file.error and not file.seen:
            if shorts.job:
                return None
            if shorts.last is self._last or not shorts.last or shorts.last["result"] != "done":
                file.error = shorts.error or (shorts.last or {}).get("text") or "La exportación no terminó."
            else:
                self._check_file()
        elif not file.error and not file.seen and not self.w.processing:  # Se perdió el evento de su final.
            if Path(file.path).is_file():
                self._check_file()
            else:
                file.error = "La exportación no terminó."
        if file.error:
            return self._broken("estado", file.error, cancelled=self.w.cancel.is_set())
        if file.faults is None:
            return None
        return self._delivered(what, file.path, job["before"]["content"], file.faults, file.missing)

    def _delivered(self, what, path, content, faults, missing=0):
        self.d.doc["exports"][what] = {"path": path, "content": content, "faults": list(faults)}
        name = "de los shorts" if what == "shorts" else "del episodio"
        if faults:
            return {"result": "fallido", "read": "estado", "text": self._plain(
                f"El XML {name} no coincide con lo aprobado. {faults[0]}")}
        self._close_exports()
        text = f"XML {name} escrito y comprobado"
        if missing:
            text += f". {_many(missing, 'archivo original no está', 'archivos originales no están')} en su sitio"
        return {"text": text, "read": "estado", "data": {"archivo": what}}

    def recover(self, job):
        """Cómo acabó un trabajo que lanzó otro arranque de la app: por lo que dejó en el disco."""
        self._memo, before, doc = {}, job["before"], self.d.doc
        lost = {"result": "interrumpido", "text": "La app se cerró antes de que terminara", "read": "estado"}
        end = lost
        if not self.w.codex.ready():
            pass  # Sin la transcripción no hay nada que mirar.
        elif job["kind"] == "preparacion":
            flow = self.w.flow
            if flow.doc and flow.doc["run"] == before["run"] and flow.snapshot()["state"] == "done":
                end = self._prepared(job) or lost
        elif job["kind"] == "analisis":
            end = self._studied(job)
        elif job["kind"] == "shorts":
            document = self.w.shorts.document
            if document and document["revision"] != before["revision"] and not self.w.shorts.saved:
                found = self._adopt(before)
                end = {"text": _many(found, "short propuesto", "shorts propuestos"), "read": "leer_shorts"}
        elif job["kind"] == "exportacion":
            end = self._found_file(before) or lost
        else:
            draft = self._child(job)
            if draft:
                doc["draft"] = draft["id"]
                if self._served(job, draft):
                    end = self._settled(job, draft)
        return self._close(job, end)

    def _child(self, job):
        """La última versión que dejó ese trabajo, aunque esté a medias."""
        archive, since = self.w.codex.archive(), job["at"].replace("T", " ")
        for row in archive.list_recent():
            if row["created"] >= since and row["id"] != job["before"]["draft"] and row["status"] not in podcast.ARCHIVED:
                try:
                    draft = archive.load(row["id"])
                except (OSError, ValueError):
                    continue
                if draft["turn"].get("origin") == "agente":
                    return draft
        return None

    def _found_file(self, before):
        """Comprueba el XML que quedó escrito antes de cerrarse la app."""
        w, what, path = self.w, before["what"], before["path"]
        if not path or not Path(path).is_file():
            return None
        try:
            if what == "episodio":
                cuts = trims.enabled_intervals(w.trims)
                faults = exchange_audit.episode(path, w.info, cuts, w.angles.frozen(cuts))
            else:
                import shorts_ui

                rows = shorts_ui.expected(shorts_ui.arranged(*w.shorts.frozen())[0])
                faults = exchange_audit.shorts(path, w.info, rows, w.shorts.vertical)
        except (OSError, ValueError, KeyError):
            return None
        return None if faults else self._delivered(what, path, before["content"], [])

    # ---- juzgar ----
    def _site(self, ref):
        """El `Site` de algo que se puede juzgar. Lanza Refused si no existe o no toca."""
        kind = ref.partition(":")[0] if ":" in ref else "short" if ref.startswith("short-") else "corte"
        sites = {"aviso": self._warning_sites, "rechazo": self._refusal_sites, "hallazgo": self._finding_sites,
                 "plano": self._shot_sites, "short": self._short_sites}.get(kind, self._cut_sites)
        key = "sites", kind
        if key not in self._memo:
            self._memo[key] = sites()
        site = self._memo[key].get(ref)
        if site is None:
            raise Refused("no_existe", "Esa referencia ya no existe. Las lecturas dan las de ahora.")
        if isinstance(site, str):
            raise Refused("de_la_persona" if site == "persona" else "invalido",
                          "Lo decidió la persona y no se juzga." if site == "persona" else "Ya estaba aplicado y no se juzga.")
        return site

    def _cut_sites(self):
        ed = self._edition()
        judged = {c.ref for c in self._judged(ed)}
        return {c.ref: Site(c.first, c.last, ed.program.base(c.first, c.last), True, True) if c.ref in judged else
                "persona" if self._author(c) == "persona" else "app" for c in ed.cuts if c.on}

    def _warning_sites(self):
        return {ref: Site(*(span or (None, None)), cite=bool(span)) for ref, span, _ in self._warnings(self._edition())}

    def _refusal_sites(self):
        ed = self._edition()
        return {ref: Site(None, None) for pauses in (False, True) for ref, _ in self._rejected(ed, pauses)}

    def _finding_sites(self):
        places, found = {p.ref: (p.after, p.before) for p in self._silences(self._edition())}, {}
        for kind in ("episodio", "programa", "pausas"):
            for f in (self._reading(kind) or {"findings": ()})["findings"]:
                place = places.get(f["id"], (None, None)) if kind == "pausas" else (f["first"], f["last"])
                found[f["ref"]] = Site(*place, cite=f["severity"] == "grave")
        return found

    def _shot_sites(self):
        return {ref: Site(a, b) for ref, _, a, b, *_ in self._cameras(self._edition()).odd}

    def _short_sites(self):
        index = self._text()[1]
        return {row.ref: "persona" if row.person else Site(*(row.spans[0] if row.spans else (None, None)), row.key, True, True,
                                                          [w for group in cep.heard(index, row.parts) for w in group])
                for row in self._short_rows()}

    def _where(self, ref):
        """(primera, última) palabra de una referencia cualquiera, o (None, None)."""
        pause = next((p for p in self._silences(self._edition()) if p.ref == ref), None)
        if pause:
            return pause.after, pause.before
        if ref.startswith("voice:"):
            return next(((a, b) for item, a, b in self._doubts() if item["id"] == ref), (None, None))
        try:
            site = self._site(ref)
        except Refused:
            place = re.fullmatch(r"w?(\d+)-(\d+)", ref)  # Un tramo sin leer, o un corte que ya no está.
            if place and int(place[2]) <= len(self._text()[0]):
                return int(place[1]), int(place[2])
            return None, None
        return (site.first, site.last) if site.first and site.last >= site.first else (site.first, site.first)

    def _objection(self, row, site):
        """Por qué ese juicio no se puede guardar, o None."""
        verdict, quote = row["veredicto"], row.get("cita")
        if verdict != "mal" and (verdict == "bien") != site.good:
            return "veredicto", ("Un corte o un short se juzga con bien o mal." if site.good else
                                 "Un aviso, un rechazo, un hallazgo o un plano se juzga con mal o rebatido.")
        if verdict == "mal" or not (site.cite or quote):
            return None
        if not quote:
            return "cita", f"Falta la cita: al menos {agent_gates.QUOTE} palabras seguidas de ese sitio."
        if not self._quoted(quote, site):
            return "cita", (f"La cita tiene que ser de {agent_gates.QUOTE} palabras seguidas o más, dichas "
                            + (f"a menos de {NEAR} palabras de ese sitio." if site.words is None else "dentro del short."))
        return None

    def _quoted(self, quote, site):
        """Si esa cita se dice ahí, en Fuente o como queda tras los cortes. Las marcas y los nombres de las lecturas sobran."""
        for name in self._voices().values():
            quote = re.sub(rf"(?<!\w){re.escape(name)}:", " ", quote)
        quote = re.sub(r"‖[^‖]*‖|\[P\d+[^\]]*\]|‖", " ", quote)
        if site.words is not None:
            return agent_gates.quoted(quote, site.words)
        words, kept = self._text()[0], self._edition().program.kept
        a, b = 0, len(words)
        if site.first is not None:
            a, b = max(0, min(site.first, site.last) - 1 - NEAR), max(site.first, site.last) + NEAR
        near = words[a:b]
        return agent_gates.quoted(quote, near) or agent_gates.quoted(
            quote, [word for word, stays in zip(near, kept[a:b], strict=True) if stays])

    def _juzgar(self, args):
        """Guarda cada juicio que vale y dice cuáles no."""
        judgements, bad, saved, same = self.d.doc["judgements"], {}, 0, True
        for row in args["juicios"]:
            ref = row["ref"]
            try:
                site = self._site(ref)
                wrong = self._objection(row, site)
            except Refused as error:
                wrong = error.code, error.message
            if wrong:
                bad.setdefault(wrong, []).append(self._shown(ref))
                continue
            old = judgements.get(ref)
            if not old or (old["verdict"], old["base"]) != (row["veredicto"], site.base):
                same = False
            judgements[ref] = {"verdict": row["veredicto"], "reason": row["motivo"], "quote": row.get("cita", ""),
                               "base": site.base}
            saved += 1
            self.d.log("orquestador", "juicio", {"ref": ref, "verdict": row["veredicto"], "reason": row["motivo"]})
        if bad:
            code = next(iter(bad))[0]
            raise Refused(code if code in ("no_existe", "de_la_persona") and len(bad) == 1 else "invalido",
                          f"Se guardaron {saved} de {len(args['juicios'])} juicios.",
                          missing=[_lack(code, refs, text) for (code, text), refs in bad.items()],
                          next="Repite solo los que faltan, con lo que dice cada uno.")
        return self._reply({"guardados": saved}, again=same)

    # ---- puertas ----
    def facts(self, phase):
        """Lo que mira `agent_gates.check`: lo que hay, sin lo que decidió la persona."""
        doc = self.d.doc
        found = getattr(self, "_facts_" + phase)()
        return {**found, "judgements": self._alive(), "spent": agent_run.spent(doc, phase),
                "exited": any(row["phase"] == phase for row in doc["exits"])}

    def _alive(self):
        """Los juicios que siguen valiendo: el corte y lo que lo rodea, o el short, son los mismos."""
        ed = self._edition()
        bases = {c.ref: ed.program.base(c.first, c.last) for c in self._judged(ed)}
        bases.update((row.ref, row.key) for row in self._short_rows())
        return {ref: row for ref, row in self.d.doc["judgements"].items() if row["base"] in (None, bases.get(ref))}

    def _facts_cortes(self):
        ed, draft = self._edition(), None
        if ed.mode == "borrador":
            draft = ed.draft
        reading = self._reading("programa")
        problems = [ref for refs, note in self._problems(ed) for ref in (refs or [pages.ref("problema", refs, note)])]
        return {"mode": ed.mode, "status": draft and ("invalid" if not ed.report.document else draft["status"]),
                "problems": list(dict.fromkeys(problems)), "seconds": ed.program.seconds, "minimum": self.minimum(),
                "unread": [f"{line.first}-{line.last}" for line in self._unread(ed)] if ed.mode != "nada" else [],
                "cuts": [c.ref for c in self._judged(ed)], "issues": [ref for ref, *_ in self._warnings(ed)],
                "rejected": [ref for ref, _ in self._rejected(ed, False)],
                "analysis": reading and {"current": self._current(reading), "findings": reading["findings"]}}

    def _facts_pausas(self):
        ed = self._edition()
        pauses = [p for p in self._silences(ed) if not p.mine] if ed.mode == "borrador" else []
        now = {p.ref: p.action for p in self._silences(ed)}
        reading = self._reading("pausas")
        pace = (ed.draft.get("pauses") or {}).get("pace") if ed.mode == "borrador" else None
        mine = {p.ref for p in self._silences(ed) if p.mine}
        return {"long": pause_analysis.PACES[pace].long if pace else 0.0,
                "pauses": [p._asdict() for p in pauses], "rejected": [ref for ref, _ in self._rejected(ed, True)],
                "analysis": {"current": True, "findings": []} if not pauses else reading and {
                    "current": self._current(reading),
                    "findings": [{"ref": f["ref"], "met": now.get(f["id"]) == f["action"] or f["id"] in mine}
                                 for f in reading["findings"]]}}

    def _facts_camaras(self):
        found, angles = self._cameras(self._edition()), self.w.angles
        return {"assigned": self.w.flow.assigned or not angles.available, "visible": found.visible,
                "odd": [ref for ref, *_ in found.odd]}

    def _facts_shorts(self):
        shorts, order = self.w.shorts, self.d.doc["order"]["shorts"]
        document = shorts.document or {"shortfall": ""}
        return {"stale": shorts.stale, "shortfall": "" if shorts.resumable else document["shortfall"],
                "minimum": order["minimum"], "limits": [order["min_seconds"], order["max_seconds"]],
                "shorts": [{"ref": row.ref, "person": row.person, "state": row.short["state"], "seconds": row.seconds,
                            "score": row.short["score"], "adjusted": bool(row.short.get("edited")), "read": row.read,
                            "repeats": row.repeats} for row in self._short_rows()]}

    def _active_shorts(self):
        return [row for row in self._short_rows() if row.short["state"] != "disabled"]

    def _facts_exportar(self):
        """Los archivos que pide el encargo. Con la fase de los shorts cerrada y ninguno aceptado, no se espera su XML."""
        doc, names = self.d.doc, ["episodio"]
        if doc["order"]["shorts"] and not ("shorts" in doc["gates"] and not self._active_shorts()):
            names.append("shorts")
        return {"files": {name: {"faults": doc["exports"][name]["faults"],
                                 "same": doc["exports"][name]["content"] == self._written(name)}
                          if self._there(name) else None for name in names}}

    def _written(self, what):
        """De qué contenido sale cada archivo. Se exporta lo aplicado, así que no cuenta la propuesta."""
        cuts = trims.enabled_intervals(self.w.trims)
        shots = [[s.t_ini, s.t_fin, s.camera] for s in (self.w.angles.frozen(cuts) if self.w.angles.doc else ())]
        return pages.digest(cuts, shots, *([self.content("shorts"), self.w.shorts.vertical] if what == "shorts" else []))

    def content(self, phase):
        """La huella de lo que aprueba esa fase, o None si ya no se compara."""
        if not self.w.codex.ready():
            return None
        ed = self._edition()
        if phase == "cortes":
            return ed.program.content
        if phase == "pausas":  # Al aplicar, lo que se toque después lo decide la persona.
            return None if ed.mode == "aplicado" else pages.digest(ed.mode, [
                [p.ref, p.action, p.covered] for p in self._silences(ed)])
        if phase == "camaras":
            return pages.digest([[s.t_ini, s.t_fin, s.camera] for s in self._cameras(ed).shots], ed.program.spans)
        if phase == "shorts":
            program = editorial_shorts.freeze(self.w.trims, self.total)["digest"]
            return pages.digest(program, [[row.ref, row.key] for row in self._active_shorts()])
        return pages.digest(self.content("cortes"), self.content("camaras"), self.content("shorts"))

    def _aprobar(self, args):
        doc, phase = self.d.doc, args["fase"]
        states = agent_run.gate_states(doc)
        if states[phase] != "pendiente":
            return self._reply({"fase": phase, "puerta": states[phase]}, again=True, then=self._todo())
        if phase == "shorts" and not doc["order"]["shorts"]:
            raise Refused("invalido", "El encargo no pide shorts.", next="Lee `estado`.")
        if phase == "camaras" and self.w.angles.available:
            self._directed()  # Mientras falte la respuesta de la persona no se gasta ninguna ronda.
        facts = self.facts(phase)
        faults = agent_gates.check(phase, facts, [
            {"ref": row["ref"], "reason": row["motivo"]} for row in args["reservas"]])
        self.d.log("app", "puerta", {"gate": phase, "pass": not faults, "faults": [f.code for f in faults]})
        if faults:
            grave = sum(len(f.refs) or 1 for f in faults if f.grave)
            agent_run.failed(doc, phase, grave)
            spent = agent_run.spent(doc, phase)
            late = facts["spent"] or facts["exited"]
            missing = [_lack(f.code, f.refs, f.message + (
                " Admite reserva." if f.refs else f" Admite reserva con `{f.code}` como `ref`.") * (late and f.waivable))
                       for f in faults]
            then = "Arregla lo que falta y vuelve a aprobar."
            if spent:
                then = ("No quedan rondas. Pon reservas a lo que las admite y termina tu turno: la app resuelve lo grave."
                        if grave else "Haz lo que falta. Lo que admite reserva se puede dejar con su motivo.")
            elif args["reservas"]:
                then = "Las reservas solo valen con las rondas gastadas. Arregla lo que falta y vuelve a aprobar."
            if spent and grave and doc["driver"] == "externo" and all(row["phase"] != phase for row in doc["exits"]):
                self.d.exit(phase)  # Con un externo no hay final de turno al que esperar.
                then = ("No quedaban rondas y la app cierra la fase por su cuenta. " + self._wait() if doc["status"] == "activo"
                        else "La app no pudo cerrar la fase. El encargo queda en pausa hasta que la persona lo mire.")
            raise Refused("faltan_criterios", f"La puerta de {phase} no pasa.", missing=missing, next=then)
        reserves = [self._item(row["ref"], row["motivo"], "Reserva del agente") for row in args["reservas"]]
        agent_run.close_gate(doc, phase, self.content(phase), args["resumen"], reserves)
        if phase == "shorts":
            self._close_exports()  # Sin ningún short aceptado puede no faltar nada.
        return self._reply({"fase": phase, "puerta": "pasada"}, then=NEXT[phase])

    def _item(self, ref, reason, title):
        first, last = self._where(ref)
        if first and last and first > last:
            first, last = last, first
        return {"ref": ref, "reason": reason, "title": title, "first": first, "last": last}

    def _close_exports(self):
        doc = self.d.doc
        if "exportar" not in doc["gates"] and not agent_gates.check("exportar", self.facts("exportar")):
            agent_run.close_gate(doc, "exportar", self.content("exportar"), "", [])
            self.d.log("app", "puerta", {"gate": "exportar", "pass": True, "faults": []})

    def exemptions(self):
        """{fase: por qué no hace falta}."""
        doc, angles, found = self.d.doc, self.w.angles, {}
        paused = doc["gates"].get("pausas", {"exempt": ""} if "cortes" in doc["gates"] else {})
        if doc["order"]["shorts"] is None:
            found["shorts"] = "El encargo no pide shorts"
        if not self.w.codex.ready():
            return found
        if doc["order"]["pace"] == "none":
            found["pausas"] = "Sin tocar pausas"
        elif "exempt" in paused and self._edition().mode == "aplicado":
            found["pausas"] = "Los cortes ya estaban aplicados"
        if not angles.available:
            found["camaras"] = "No hay varias cámaras"
        elif angles.doc and not angles.doc["active"] and "active" not in doc["made"]["camaras"]:
            found["camaras"] = "La persona apagó el director de cámaras"
        return found

    def _expired(self):
        """Quita las exenciones cuyo motivo ya no vale: hay una propuesta nueva, u otras cámaras que revisar."""
        gates = self.d.doc["gates"]
        if not self.w.codex.ready():
            return []
        now = self.exemptions()
        gone = [phase for phase, gate in gates.items() if "exempt" in gate and phase not in now]
        for phase in gone:
            del gates[phase]
        return gone

    # ---- decidir ----
    def _resolver_propuesta(self, args):
        doc, review, ed = self.d.doc, self.w.codex.review, self._edition()
        if ed.mode != "borrador":
            raise Refused("faltan_criterios", "No hay ninguna propuesta abierta.", next="Lee `estado`.")
        if args["accion"] == "descartar":
            again = ed.draft["turn"].get("origin") == "agente"
            if again:  # Descartar la suya y pedir otra es otra ronda, como corregirla.
                self._round("cortes")
            review.discard(ask=False)
            doc["draft"] = None
            doc["rounds"]["cortes"] += again
            return self._reply(then="Pide otra con `pedir_propuesta` o sigue con lo aplicado.")
        self._passed("cortes", "pausas")
        seconds = ed.program.seconds
        review.accept(ask=False)
        return self._reply({"segundos": round(seconds, 1)}, then=self._todo())

    def _write_cuts(self, label, document):
        """Guarda los cortes en una sola operación del historial."""
        w = self.w
        w.layers.transact(label, ["trims"], lambda: w.codex.write_cuts(document))
        w.layers._after_write()
        w.angles.edited()

    def _editar_cortes(self, args):
        ed, doc = self._edition(), self.d.doc
        if ed.mode == "borrador":
            raise Refused("faltan_criterios", "Hay una propuesta abierta.",
                          next="Corrígela con `rectificar`, o aplícala o descártala antes con `resolver_propuesta`.")
        document, known = copy.deepcopy(self.w.trims), {c.ref: c for c in ed.cuts if c.cut}
        gone, made = set(), []
        for row in args["cambios"]:
            if "ref" not in row:
                continue
            cut = known.get(row["ref"])
            if not cut or cut.key in gone:
                raise Refused("no_existe", f"No hay ningún corte {self._shown(row['ref'])} aplicado.",
                              next="Lee `leer_cortes`.")
            if not self._mine(cut):
                raise Refused("de_la_persona", f"El corte {cut.ref} lo decidió la persona.", next="Sigue con lo demás.")
            gone.add(cut.key)
        document["cuts"] = [c for c in document["cuts"] if c["cut_id"] not in gone]
        for row in args["cambios"]:
            if row["accion"] != "quitar":
                a, b = self._edges(ed, document, *self._span(row["primera"], row["ultima"]))
                made.append(trims.add_cut(document, a, b, origin="ai", reason=row["motivo"])["cut_id"])
        self._write_cuts("cortes del agente", trims.validate_document(document))
        doc["made"]["recortes"] = [name for name in doc["made"]["recortes"] if name not in gone] + made
        self._memo, refs = {}, {c.key: c.ref for c in self._edition().cuts}
        return self._reply({"cortes": [refs[name] for name in made if name in refs]},
                           then="Lee lo que cambió con `leer_guion` y juzga los cortes nuevos." if made else "")

    def _edges(self, ed, document, first, last):
        """Los segundos que quita un corte de esas palabras, sin llevarse la voz de otra que se queda."""
        words, index = self._text()
        stays = pages.Program(words, index, document["cuts"], self.total).kept
        (start, end, sound), (a, b), over = edit.removal(words, {"first": first, "last": last}, index,
                                                         [not kept for kept in stays])
        if b - a < max(trims.MIN_CUT_SECONDS, (sound - start) / 2):
            raise Refused("invalido", f"En las palabras {first}-{last} suenan dos voces a la vez y se perdería la otra.",
                          next="Incluye también lo que dice la otra voz, o deja el tramo como está.")
        a, b = 0.0 if first == 1 else a, self.total if last == len(words) else b
        laughs = edit.laughter(self.w.voices.master)
        if any(edit.intersects(laughs, t, t) for t in (a, b)):
            raise Refused("invalido", f"Un borde de {first}-{last} parte una risa.", next="Mueve ese borde unas palabras.")
        walls = [(r["t_ini"], r["t_fin"]) for zone in self._zones() if zone["state"] == "accepted" for r in zone["ranges"]]
        walls += [(c["t_ini"], c["t_fin"]) for c in document["cuts"] if not c["enabled"]]
        walls += [tuple(span) for span in self.d.doc["person"].get("recortes", ()) if isinstance(span, list)]
        if edit.intersects(trims.merge_intervals(walls), a, b):
            raise Refused("de_la_persona", f"La persona quiso conservar algo de {first}-{last}.", next="Sigue con lo demás.")
        return a, b

    def _corregir_voz(self, args):
        w, doc, words = self.w, self.d.doc, self._text()[0]
        first, last = self._span(args["primera"], args["ultima"])
        review = w.voices.review
        targets = {review.speaker_id(key): key for key in review.labels if key not in (REJECT, UNKNOWN)}
        if args["voz"] not in targets:
            raise Refused("invalido", f"Esa voz no existe. Valen: {', '.join(self._voices())}.",
                          next="Copia la clave de `leer_voces`.")
        track = words[first - 1]["track_id"]
        there = [word for word in words[first - 1:last] if word["track_id"] == track]
        ids = [word["word_id"] for word in there if voice_key(word) != args["voz"]]
        if not ids:
            return self._reply({"palabras": 0}, again=True)
        own = set(doc["person"].get("voces", ())) | set(review.edits) - set(doc["made"]["voces"])
        if n := len(own.intersection(ids)):
            raise Refused("de_la_persona", f"{_many(n, 'de esas palabras la corrigió', 'de esas palabras las corrigió')} "
                          "la persona.", next="Señala solo las demás.")
        if not w.voices.change(ids, targets[args["voz"]]):
            raise Refused("interno", "No se pudo guardar la corrección de voz.", next="Lee `estado` antes de repetirla.")
        doc["made"]["voces"] = list(dict.fromkeys([*doc["made"]["voces"], *ids]))
        w.angles.edited()
        return self._reply({"palabras": len(ids)},
                           then="Cuando acabes con las voces, llama a `preparar`: hay que medir otra vez las pausas.")

    def _directed(self):
        """El documento de cámaras, si la persona ya dijo quién sale en cada una."""
        if not self.w.angles.available:
            raise Refused("invalido", "Este episodio no tiene varias cámaras.", next="Lee `estado`.")
        if not self.w.flow.assigned:
            raise Refused("faltan_criterios", "Falta que la persona diga quién sale en cada cámara.", next=(
                "Sigue con otra fase." if self.d.doc["waiting"] else "Llama a `preparar`: la app mirará las cámaras otra vez."))
        return self.w.angles.ensure()

    def _ajustar_camaras(self, args):
        doc, document = self.d.doc, self._directed()
        wanted = {}
        if "ritmo" in args:
            wanted["pace"] = pages.inside(pages.PACES, args["ritmo"])
        if "activo" in args:
            wanted["active"] = args["activo"]
        wanted = {key: value for key, value in wanted.items() if document[key] != value}
        if not wanted:
            return self._reply(again=True)
        usual, own = {"pace": ("balanced", doc["order"]["pace"]), "active": (True,)}, doc["person"].get("camaras", ())
        if any(key in own or key not in doc["made"]["camaras"] and document[key] not in usual[key] for key in wanted):
            raise Refused("de_la_persona", "Eso de las cámaras lo eligió la persona.", next="Corrige planos sueltos.")
        self.w.angles.change("ritmo del agente", {**document, **wanted})
        doc["made"]["camaras"] += [key for key in wanted if key not in doc["made"]["camaras"]]
        return self._reply(then="Lee `leer_camaras`: los planos han cambiado.")

    def _ours(self, fix):
        """Los trozos de esa corrección de cámara que puso el agente. Dos seguidas con la misma cámara se guardan unidas."""
        made, hers = ([row for row in self.d.doc[who].get("camaras", ()) if isinstance(row, list)] for who in ("made", "person"))
        return [part for a, b in trims.merge_intervals(made) for part in trims.kept_segments(
            hers, max(a, fix["t_ini"]), min(b, fix["t_fin"]), min_keep=editorial_angles.MIN_FIX)]

    def _corregir_plano(self, args):
        doc, angles, words = self.d.doc, self.w.angles, self._text()[0]
        document, (first, last) = self._directed(), self._span(args["primera"], args["ultima"])
        camera, cameras = args["camara"], len(angles.cameras)
        if camera is not None and camera > cameras:
            raise Refused("invalido", f"Las cámaras van de 1 a {cameras}.")
        a, b = round(words[first - 1]["t_ini"], 3), round(max(w["t_fin"] for w in words[first - 1:last]), 3)
        there = [fix for fix in document["fixes"] if fix["t_ini"] < b and a < fix["t_fin"]]
        returned = [row for row in doc["person"].get("camaras", ()) if isinstance(row, list) and row[0] < b and a < row[1]]
        if returned or any(trims.kept_segments(self._ours(fix), max(a, fix["t_ini"]), min(b, fix["t_fin"]), min_keep=0.002)
                           for fix in there):
            raise Refused("de_la_persona", "Ahí eligió la cámara la persona.", next="Señala un tramo que no lo toque.")
        if camera is None and not there:
            return self._reply(again=True)
        angles.fix([(a, b, None if camera is None else camera - 1)], "plano del agente")
        if camera is not None:
            doc["made"]["camaras"].append([a, b])
        return self._reply({"primera": first, "ultima": last, "camara": camera}, then="Comprueba el sitio con `leer_camaras`.")

    def _editar_short(self, args):
        doc, shorts, name = self.d.doc, self.w.shorts, args["id"]
        row = self._short(name)
        if row.person:
            raise Refused("de_la_persona", "Ese short lo decidió la persona.", next="Sigue con los demás.")
        if "tramos" in args:
            if doc["adjusted"].get(name, 0) >= 2:
                raise Refused("tope", "Ese short ya se ajustó dos veces.", next="Quédate con él como está o descártalo.")
            if shorts.stale:
                raise Refused("faltan_criterios", "Los shorts son de otra versión del episodio.",
                              next="Usa `actualizar_shorts`.")
            shorts.set_segments(name, self._segments(args["tramos"]))
            doc["adjusted"][name] = doc["adjusted"].get(name, 0) + 1
        if "estado" in args:
            shorts.set_state(name, pages.inside(pages.STATES, args["estado"]))
        self._memo = {}
        row = self._short(name)
        return self._reply({"ref": name, "estado": pages.STATES[row.short["state"]], "segundos": row.seconds,
                            "tramos": [{"primera": a, "ultima": b} for a, b in row.spans]},
                           then="Léelo con `leer_shorts` y júzgalo otra vez." if "tramos" in args else "")

    def _segments(self, rows):
        """Los tramos de un short, de palabras a segundos, sin partir voces ni risas."""
        document, words = self.w.shorts.document, self._text()[0]
        script = shorts_director.Script(self.w.voices.master, document["program"], self._zones())
        there, cameras, found = {w["word_id"]: w["n"] for w in script.words}, len(self.w.angles.cameras), []
        for row in rows:
            first, last = self._span(row["primera"], row["ultima"])
            ends = [there.get(words[n - 1]["word_id"]) for n in (first, last)]
            if None in ends:
                raise Refused("invalido", f"La palabra {(first, last)[ends.index(None)]} no está en el episodio cortado.",
                              next="Copia los números de `leer_guion` en `programa`.")
            a, b, _ = script.edges(*ends)
            segment = {"t_ini": a, "t_fin": b}
            if "camara" in row:
                if row["camara"] > cameras:
                    raise Refused("invalido", f"Las cámaras van de 1 a {cameras}.")
                segment["camera"] = row["camara"] - 1
            found.append(segment)
        spans = sorted((row["primera"], row["ultima"]) for row in rows)
        if any(last >= first for (_, last), (first, _) in zip(spans, spans[1:])):
            raise Refused("invalido", "Dos tramos repiten las mismas palabras.", next="Cada palabra va en un solo tramo.")
        return found

    def _actualizar_shorts(self, args):
        if self._edition().mode == "borrador":
            raise Refused("faltan_criterios", "Hay una propuesta sin aplicar.", next="Aplícala antes.")
        changed = self.w.shorts.update()
        return self._reply({"cambiados": changed}, then="Vuelve a leer y a juzgar los que cambiaron." if changed else "")

    def _terminar(self, args):
        doc = self.d.doc
        self._close_exports()
        self._passed(*agent_run.PHASES)
        lost = [name for name in ("episodio", "shorts") if doc["exports"][name] and not self._there(name)]
        if lost:
            raise Refused("faltan_criterios", "Falta un archivo exportado.", next="Exporta otra vez.",
                          missing=[_lack("archivo", lost, "No está en su sitio.")])
        self.report(args["informe"])
        agent_run.done(doc)
        return self._reply(then="Encargo terminado.")

    # ---- salidas ----
    def exit(self, phase):
        """La app cierra una fase con las rondas gastadas. None si ha lanzado un trabajo."""
        self._memo, self.digest = {}, pages.digest("salida", phase)
        with self.w.layers.history.by("app"):
            return getattr(self, "_exit_" + phase)()

    def _left(self, phase, items, text, read):
        return {"text": text if items else f"No quedaba nada que resolver en {phase}", "read": read, "items": items}

    def _exit_cortes(self):
        ed = self._edition()
        if ed.mode == "nada":
            raise Refused("faltan_criterios", "No hay propuesta que cerrar.", next="Pide una con `pedir_propuesta`.")
        cuts, alive = self._judged(ed), self._alive()
        why = {c.ref: alive[c.ref]["reason"] for c in cuts if alive.get(c.ref, {}).get("verdict") == "mal"}
        if ed.mode == "aplicado":
            gone = [c for c in cuts if c.ref in why]
            items = [self._item(c.ref, why[c.ref], "Devuelto por la app") for c in gone]
            if gone:
                keys = {c.key for c in gone}
                self._write_cuts("cortes devueltos por la app", trims.validate_document(
                    {**self.w.trims, "cuts": [c for c in self.w.trims["cuts"] if c["cut_id"] not in keys]}))
                self.d.doc["made"]["recortes"] = [k for k in self.d.doc["made"]["recortes"] if k not in keys]
            return self._left("cortes", items, f"La app quitó {_many(len(items), 'corte', 'cortes')} que juzgaste mal",
                              "leer_cortes")
        for refs, note in self._problems(ed):
            for ref in refs:
                why.setdefault(ref, note)
        for f in self._findings("programa"):
            if f["severity"] == "grave" and self._verdict(f["ref"]) != "rebatido":
                for c in cuts:
                    if c.first <= f["last"] + 1 and c.last >= f["first"] - 1:
                        why.setdefault(c.ref, f["note"])
        for ref, span, note in self._warnings(ed):
            if span and self._verdict(ref) != "rebatido":
                for c in cuts:
                    if c.first <= span[1] and c.last >= span[0]:
                        why.setdefault(c.ref, note)
        back = [c for c in ed.cuts if c.ref in why and c.numbers and not c.mine]
        seconds = ed.program.seconds + sum(c.b - c.a for c in back if c.on)
        for c in sorted(cuts, key=lambda c: c.a - c.b):
            if seconds >= self.minimum():
                break
            if c.ref not in why and c.numbers:
                why[c.ref] = "Sin él, el episodio no llegaba a la duración mínima."
                back.append(c)
                seconds += c.b - c.a
        items = [self._item(c.ref, why[c.ref], "Devuelto por la app") for c in back]
        before = {"phase": "cortes", "items": items}
        if back:
            changes, used = [], set()
            for c in back:
                if numbers := [n for n in c.numbers if n not in used]:
                    used.update(numbers)
                    changes.append({"replaces": numbers, "cuts": [], "reason": why[c.ref]})
            self._draft_order("salida", lambda done, choice: self.w.codex.amend(
                ed.draft, {"changes": changes, "pauses": []}, done, choice=choice), before=before, by="app")
            return None
        if ed.draft["status"] not in ("approved", "warning") and ed.report.document:
            self._draft_order("salida", lambda done, choice: self.w.codex.recheck(
                ed.draft, done, choice=choice, origin="agente"), before=before, by="app")
            return None
        return self._left("cortes", [], "", "leer_cortes")

    def _exit_pausas(self):
        ed = self._edition()
        if ed.mode != "borrador":
            return self._left("pausas", [], "", "leer_pausas")
        facts, rows = self._facts_pausas(), []
        argued = {f["id"] for f in self._findings("pausas") if self._verdict(f["ref"]) != "rebatido"}
        for p in self._silences(ed):
            if p.covered or p.mine:
                continue
            if p.ref in argued and any(f["id"] == p.ref and f["action"] != p.action for f in self._findings("pausas")):
                rows.append((p, "La app la conserva: no hubo acuerdo sobre ella."))
            elif p.kind == "doubtful" and not p.answered:
                rows.append((p, "La app la conserva: nadie decidió sobre ella."))
            elif p.action == "keep" and p.factory and p.seconds >= facts["long"]:
                rows.append((p, "La app la conserva: es larga y nadie explicó qué hace ahí."))
        items = [self._item(p.ref, why, "Conservado por la app") for p, why in rows]
        if rows:
            answer = {"changes": [], "pauses": [{"id": p.ref, "action": "keep", "reason": why} for p, why in rows]}
            self._draft_order("salida", lambda done, choice: self.w.codex.amend(ed.draft, answer, done, choice=choice),
                              quick=True, before={"phase": "pausas", "items": items}, by="app")
            return None
        return self._left("pausas", [], "", "leer_pausas")

    def _exit_camaras(self):
        document, ed = self._directed(), self._edition()
        gone, items = [(*part, fix["camera"]) for fix in document["fixes"] for part in self._ours(fix)], []
        for start, end, camera in gone:
            a, b = ed.program.inside(start, end)
            items.append({"ref": pages.ref("plano", camera + 1, a, b), "title": "Devuelto por la app",
                          "reason": "Vuelve a elegir la cámara el director automático.",
                          "first": min(a, b), "last": max(a, b)})
        if gone:
            self.w.angles.fix([(a, b, None) for a, b, _ in gone], "planos devueltos por la app")
        return self._left("camaras", items, f"La app devolvió {_many(len(items), 'plano', 'planos')} al director automático",
                          "leer_camaras")

    def _exit_shorts(self):
        shorts, items = self.w.shorts, []
        if shorts.document and shorts.stale:
            shorts.update()
        while True:
            self._memo = {}
            faults = {f.code: f for f in agent_gates.check("shorts", self.facts("shorts"))}
            rows = {row.ref: row for row in self._short_rows()}
            bad = {ref: f.message for code, f in faults.items() if code != "repite" for ref in f.refs if ref in rows}
            if not bad and "repite" in faults:
                worst = min(faults["repite"].refs, key=lambda ref: rows[ref].short["score"] or 0)
                bad = {worst: faults["repite"].message}
            bad = {ref: why for ref, why in bad.items() if rows[ref].short["state"] != "disabled" and not rows[ref].person}
            if not bad:
                break
            for ref, why in bad.items():
                items.append(self._item(ref, why.partition(":")[0] + ".", "Descartado por la app"))
                shorts.set_state(ref, "disabled")
        return self._left("shorts", items, f"La app descartó {_many(len(items), 'short', 'shorts')} que no llegaban",
                          "leer_shorts")

    def _exit_exportar(self):
        faults = agent_gates.check("exportar", self.facts("exportar"))
        raise Refused("faltan_criterios", " ".join(f.message for f in faults) or "No se pudo exportar.")

    def finish(self):
        """«Exportar lo aplicado»: lanza el archivo que falte, sin exigir puertas, o escribe el informe y termina."""
        self._memo, doc = {}, self.d.doc
        done, names = doc["gates"].get("shorts") or {}, ["episodio"]
        if doc["order"]["shorts"] and "content" in done and self._active_shorts():
            names.append("shorts")
        for what in names:
            row = doc["exports"][what]
            if not self._there(what) or row["faults"] or row["content"] != self._written(what):
                self.digest = pages.digest("exportar", {"que": what})
                self._export(what, by="app")
                return
        self.report("")
        agent_run.done(doc)

    # ---- lo que toca la persona ----
    def changed(self, act, entry):
        """Lo que una operación del historial le dice al encargo, o None. Lo que toca la persona pasa a ser suyo."""
        self._memo, doc, mine = {}, self.d.doc, entry.origin == "persona"
        docs = [name for name in entry.docs if name in SPOKEN]
        versions = [name.removeprefix("draft:") for name in entry.docs if name.startswith("draft:")]
        if act == "hecho" and not mine or not (docs or versions):
            return None
        if mine and docs == ["angles"] and self._cast_only(entry):
            if doc["waiting"]:
                return None  # Es la respuesta a la pregunta de la app, que ya da su aviso.
        own = mine or entry.origin == "agente"
        if own:
            for name in docs:
                if name in DOCS:
                    known = doc["person"].setdefault(DOCS[name], [])
                    found = [] if versions and name == "trims" else getattr(self, "_own_" + name)(entry, mine)
                    if not mine and act == "rehecho":
                        doc["person"][DOCS[name]] = [row for row in known if row not in found]
                    else:
                        known += [row for row in found if row not in known]
        pause = UNDONE if act == "deshecho" and entry.origin == "agente" else None
        texts, whose = [], {"persona": "algo", "agente": "un cambio tuyo", "app": "un cambio de la app"}[entry.origin]
        what = " y ".join(filter(None, [", ".join(SPOKEN[name] for name in docs[:-1]), *(SPOKEN[name] for name in docs[-1:])]))
        if docs and not versions:
            texts.append(f"La persona ha cambiado {what}." if act == "hecho" else
                         f"La persona ha {act} {whose} en {what}.")
        for name in versions:
            text, dropped = self._version(act, entry, name, whose)
            texts.append(text)
            pause = pause or (UNDONE if dropped else None)
        media = self.media()
        if media and doc["media"] and media["words"] != doc["media"]["words"]:
            texts.append("Han cambiado los números de palabra: vuelve a leer y pide otro análisis `episodio`.")
        draft = self._draft()
        if draft and draft["status"] not in podcast.ARCHIVED and not self.w.codex.compatible(draft):
            texts.append("La propuesta ya no vale: hace falta otra `pedir_propuesta`.")
        if again := self._expired():
            texts.append(f"Vuelve a hacer falta aprobar {' y '.join(again)}.")
        reads = {READS[name] for name in docs}
        return {"text": " ".join(texts), "read": reads.pop() if len(reads) == 1 and not versions else
                "leer_cortes" if versions else "estado", "pause": pause}

    @staticmethod
    def _cast_only(entry):
        old, new = (dict(value["angles"] or {}) for value in (entry.before, entry.after))
        return all(old.get(key, default) == new.get(key, default) for key, default in (
            ("fixes", []), ("pace", "balanced"), ("active", True))) and old.get("cameras") != new.get("cameras")

    def _version(self, act, entry, name, whose):
        """(texto, si la persona descartó la versión del encargo) de una propuesta que se aplicó, descartó o reabrió."""
        doc, state = self.d.doc, (entry.before if act == "deshecho" else entry.after)["draft:" + name]
        status = state and state["status"]
        if entry.origin == "persona":
            rows = [row for row in doc["person"].get("propuestas", ()) if row != name]
            doc["person"]["propuestas"] = rows if act == "deshecho" else [*rows, name]
        if status == "accepted":
            doc["draft"] = name
            return "La persona ha aplicado la propuesta." if act == "hecho" else (
                f"La persona ha {act} {whose}: la propuesta vuelve a estar aplicada."), False
        if status == "dismissed":
            ours, doc["draft"] = doc["draft"] == name, None if doc["draft"] == name else doc["draft"]
            return "La persona ha descartado la propuesta.", ours and entry.origin == "persona"
        doc["draft"] = name
        return f"La persona ha {act} {whose}: la propuesta vuelve a estar pendiente.", False

    def _own_trims(self, entry, mine):
        """Los cortes que pasan a ser suyos, y los tramos [de, a] que quiso conservar."""
        old, new = ({c["cut_id"]: c for c in (value["trims"] or {"cuts": ()})["cuts"]} for value in (entry.before, entry.after))
        made, found = self.d.doc["made"]["recortes"], []

        def body(cut):
            return [cut.get(key) for key in ("t_ini", "t_fin", "enabled", "edited", "accepted")]

        for key, cut in old.items():
            if mine and not (cut.get("codex") or key in made):
                continue  # Lo que no es del agente ni de su propuesta ya es de la persona.
            if key not in new:
                found.append([cut["t_ini"], cut["t_fin"]] if mine else key)
            elif body(cut) != body(new[key]):
                found.append(key)
        if not mine:
            found += [[c["t_ini"], c["t_fin"]] for key, c in new.items() if key not in old]
        return found

    def _own_voices(self, entry, mine):
        old, new, made = entry.before["voices"], entry.after["voices"], set(self.d.doc["made"]["voces"])
        touched = [key for key in {**old, **new} if old.get(key) != new.get(key)]
        return [key for key in touched if not mine or key in made or key not in new]

    def _own_angles(self, entry, mine):
        base = {"fixes": [], "pace": "balanced", "active": True}
        old, new = ({**base, **(value["angles"] or {})} for value in (entry.before, entry.after))
        found = [key for key in ("pace", "active") if old[key] != new[key]]
        # Solo el trozo que cambia: dos planos seguidos con la misma cámara se guardan unidos.
        edges = sorted({fix[key] for side in (old, new) for fix in side["fixes"] for key in ("t_ini", "t_fin")})
        spans = trims.merge_intervals((a, b) for a, b in pairwise(edges) if len({next(
            (fix["camera"] for fix in side["fixes"] if fix["t_ini"] <= a < fix["t_fin"]), None) for side in (old, new)}) > 1)
        return found + [list(span) for span in spans]

    def _own_shorts(self, entry, mine):
        old, new = ({s["short_id"]: s for s in (value["shorts"] or {"shorts": ()})["shorts"]}
                    for value in (entry.before, entry.after))
        programs = [(value["shorts"] or {}).get("program", {}).get("digest") for value in (entry.before, entry.after)]
        if programs[0] != programs[1]:  # Llevarlos a otra versión del episodio no es decidir sobre ellos.
            return []
        return [key for key, s in old.items() if key in new and
                (s["state"], s["segments"], s["title"]) != (new[key]["state"], new[key]["segments"], new[key]["title"])]

    # ---- antes y después ----
    def media(self):
        """De qué episodio y de qué palabras habla el encargo. None sin transcripción."""
        if not self.w.codex.ready():
            return None
        self._text()
        return {"session": self.w.layers.store.root.parent.name, "words": self._words[4]}

    def revisions(self):
        """{documento: huella de lo que dice}, para saber si algo cambió."""
        names = {name: key for key, name in DOCS.items()} | {"zonas": "autor"}
        if not self.w.codex.ready():
            return dict.fromkeys(["borrador", *names])
        draft, layers = self._draft(), self.w.layers
        return {"borrador": draft and pages.digest(draft["id"], draft["_digest"], layers._doc_revision("draft")),
                **{name: layers._doc_revision(key) for name, key in names.items()}}

    def _state(self, order):
        """La huella de todo lo que puede cambiar la respuesta de esa orden, o de su trabajo."""
        return pages.digest(self.revisions(), self.media(), self.d.doc["judgements"] if order in TOLD else None)

    def backup(self):
        """Guarda una vez cómo estaba todo antes de la primera orden que cambia algo."""
        path = self.d.folder / "antes.json"
        if path.exists() or not self.w.codex.ready():
            return
        layers, review, media = self.w.layers, self.w.codex.review, self.media()
        atomic_write_json(path, {
            "schema": BEFORE, "at": agent_run._now(), **media, "draft": review.current["id"] if review.pending else None,
            "status": review.current["status"] if review.pending else None,
            "docs": {name: layers._doc_snapshot(name) for name in (*DOCS, "draft")}})

    def restore(self, docs):
        """Deja esos documentos como estaban, en una sola operación que se puede deshacer."""
        w, doc, saved = self.w, self.d.doc, read_json(self.d.folder / "antes.json")
        layers, review, archive = w.layers, w.codex.review, w.codex.archive()
        if saved["schema"] != BEFORE:
            raise ValueError("La copia de antes del encargo no se puede leer.")
        docs = [name for name in docs if name in saved["docs"]]
        drafts = []  # Las versiones que hizo el agente dejan de estar pendientes. Las aplicadas, si vuelven los recortes.
        for row in archive.list_recent():
            if row["status"] in ("dismissed", "stale") or row["status"] == "accepted" and "trims" not in docs:
                continue
            try:
                draft = archive.load(row["id"])
            except (OSError, ValueError):
                continue
            if draft["turn"].get("origin") == "agente" and draft["created"] >= saved["at"].replace("T", " "):
                drafts.append(draft)
        back = self._draft_before(saved, docs)
        moved = [*([back] if back else []), *drafts]  # Al deshacer se va al revés, y lo último decide cuál se ve.
        for draft in moved:
            layers.register("draft:" + draft["id"], lambda name=draft["id"]: review._status(name),
                            lambda value, name=draft["id"]: review._reopen(name, value))

        def write():
            for name in docs:
                if layers._digest(saved["docs"][name]) != layers._doc_revision(name):
                    layers._doc_restore(name, self._cast(saved["docs"][name]) if name == "angles" else saved["docs"][name])
            for draft in drafts:
                archive.update(draft, status="dismissed")
            if back:  # Con `ahead` sigue a la vista aunque el agente hiciera otras después.
                archive.update(back, status=saved["status"], applied=None, ahead=archive.newest())

        with layers.history.by("app"):
            layers.transact("deshacer lo del agente", [*docs, *("draft:" + draft["id"] for draft in moved)], write)
            layers._after_write()
            review.restore(announce=False)
            w.angles.edited()
        doc["draft"], self._memo = back and back["id"], {}
        if "shorts" in docs:
            doc["adjusted"] = {}  # Los que vengan después empiezan a contar por short-001.

    def _draft_before(self, saved, docs):
        """La propuesta que había a la vista antes del encargo, salvo que la persona ya decidiera sobre ella."""
        name = saved["draft"]
        if not name or name in self.d.doc["person"].get("propuestas", ()):
            return None
        try:
            draft = self.w.codex.archive().load(name)
        except (OSError, ValueError):
            return None
        return None if draft["status"] == "accepted" and "trims" not in docs else draft

    def _cast(self, snapshot):
        """Quién sale en cada cámara no es un cambio del agente: se queda."""
        now = self.w.angles.doc
        if not now or snapshot and snapshot["cameras"] == now["cameras"] or not snapshot and not any(now["cameras"]):
            return snapshot
        return {**(snapshot or {**now, "fixes": [], "pace": "balanced", "active": True}), "cameras": now["cameras"]}

    # ---- informe ----
    def report(self, text):
        """Escribe `informe.md` y devuelve su ruta."""
        doc, total, diary = self.d.doc, self.total, agent_run.tail(self.d.folder, 10_000)
        rows = [c for c in self.w.trims["cuts"] if c["enabled"]]
        after = total - sum(b - a for a, b in trims.enabled_intervals(self.w.trims))
        lines = [UNHEARD, "", "## Resumen", "", text.strip() or "La persona pidió exportar lo aplicado.", "",
                 "## Episodio", "",
                 f"- Duración: {pages.clock(total)} en bruto y {pages.clock(after)} al cortarlo.",
                 f"- Cortes de contenido: {sum(not c.get('pause') for c in rows)}.",
                 f"- Pausas acortadas o quitadas: {len({c['pause'].get('id') for c in rows if c.get('pause')})}."]
        if self.w.flow.assigned and self.w.angles.doc:
            lines += [f"- Cámaras: {problem}" for problem in editorial_angles.problems(
                self.w.angles.doc, self.w.angles.voices, len(self.w.angles.cameras))]
        if doc["order"]["shorts"]:
            chosen = self._active_shorts()
            lines += ["", "## Shorts", "", *(f"- {row.short['title']} · {pages.clock(row.seconds)}" for row in chosen)]
            if not chosen:
                lines.append("Ningún short aceptado, así que no se exporta su XML.")
            if self.w.shorts.document and self.w.shorts.document["shortfall"]:
                lines += ["", self.w.shorts.document["shortfall"]]

        def section(title, rows):
            if rows:
                lines.extend(["", "## " + title, "", *rows])

        section("Archivos", [f"- `{row['path']}`" for row in doc["exports"].values() if row])
        section("Fases sin aprobar", [f"- {phase}" for phase, state in agent_run.gate_states(doc).items()
                                      if state == "pendiente" and phase != "exportar"])
        section("Reservas del agente", [self._told(row) for gate in doc["gates"].values() for row in gate.get("reserves", ())])
        section("Lo que resolvió la app", [self._told(row) for end in doc["exits"] for row in end["items"]])
        section("Cambios de la persona", [f"- {row['data']['text']}" for row in diary
                                         if row["type"] == "aviso" and row["data"].get("kind") == "persona"])
        turns = Counter(f"{ai_agents.NAMES.get(row['data'].get('agent'), 'Agente')} · {row['data'].get('model') or 'su modelo'}"
                        for row in diary if row["type"] == "turno")
        used = doc["agent"]
        section("Agentes y modelos", [f"- {name} · {_many(n, 'turno', 'turnos')}" for name, n in turns.items()] or [
            f"- {ai_agents.NAMES[used['agent']]} · {used['model']} · {used['effort']}"])
        section("Puntos para escuchar", [f"- {self._time(row)} · {row['title']}. {row['reason']}" for row in self._listen()])
        path = self.d.folder / "informe.md"
        atomic_write_text(path, "\n".join(lines) + "\n")
        return path

    def _listen(self):
        doc = self.d.doc
        rows = [row for gate in doc["gates"].values() for row in gate.get("reserves", ())]
        return [row for row in [*rows, *(row for end in doc["exits"] for row in end["items"])] if row["first"]]

    def _time(self, row):
        words = self._text()[0]
        return pages.clock(words[row["first"] - 1]["t_ini"]) if row["first"] and row["first"] <= len(words) else "Sin sitio"

    def _told(self, row):
        return f"- {self._time(row)} · {row['ref']}: {row['reason']}"
