"""Ventana de shorts: pide la búsqueda, enseña lo que propone la IA y lo exporta a Premiere.

`Shorts` guarda el documento y hace cada acción sin abrir diálogos: devuelve el resultado o lanza
ValueError con lo que hay que hacer. `ShortsWindow` pinta, pregunta y avisa. La búsqueda y la
exportación van en el trabajador de la app y acaban siempre en `_end`. Tk queda en el hilo principal.
"""

from __future__ import annotations

import copy
import gc
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from tkinter import Entry, Text, messagebox

import customtkinter as ctk

import ai_agents
import editorial_angles
import editorial_montaje
import editorial_shorts as shorts
import hardware
import pause_analysis
import premiere_json as cep
import shorts_director as director
import timeline_exchange as exchange
from agent_process import LoginRequired, Update
from angles_window import ACCENT, BACK, BUTTON, CARD, FAINT, PANEL, PLAIN, RAISED, TEXT
from cameras_ui import MUTED, WARNING
from codex_review_ui import destroy_view
from codex_ui import DOUBLE_CLICK, chat_origin
from editorial_io import atomic_write_json, digest_json, explain, finite_time, keep_aside, make_folder, read_json
from editorial_layers import clock
from editorial_trims import same_identity
from inspector.theme import SUCCESS
from toolbar_ui import Tooltip

KEY = "shorts:"  # Clave del documento prestado a Montaje, seguida del short.
SEARCH, EXPORT = "shorts", "export:shorts"  # Etiquetas del trabajo en la barra de actividad.
RUN = "shorts-request/1"
STEPS = ("Buscar", "Leer a ciegas", "Corregir", "Releer", "Elegir")
_STEP = re.compile(r"Pasada (\d) de 5 · ")
_BATCH = re.compile(r"(?:parte|lote) (\d+) de (\d+)$")
VERBS = {"accepted": "aceptar", "disabled": "descartar", "proposed": "volver a propuesto"}
XML, PANEL_FILE = "Shorts.xml", "Shorts.podcast-shorts.json"


# ---- sin Tk ----
def file_stem(short):
    """Nombre estable de un short en la exportación. El número es el de su identificador."""
    title = "".join(" " if ch in '/\\:*?"<>|' or unicodedata.category(ch)[0] == "C" else ch
                    for ch in unicodedata.normalize("NFC", short["title"]))
    return f"{int(short['short_id'][6:]):02d} {' '.join(title.split())[:60]}".rstrip(" .")


def carry(result, current, base):
    """La búsqueda partió de `base`. Lo que la persona decidió desde entonces en `current` manda.

    Un identificador señala siempre el mismo short. Lo que ya estaba en la lista conserva el suyo y lo que
    llega con el de otro estrena número."""
    if not current:
        return result
    program = result["program"]
    known = {s["short_id"] for s in (base or {}).get("shorts", ()) if shorts.decided(s)}
    mine = [s for s in shorts.refresh(current, program["cuts"])["shorts"] if shorts.decided(s) or s["short_id"] in known]
    taken = [r for s in mine for r in shorts.resolve(s, program)]
    used, same = {s["short_id"] for s in current["shorts"]}, {_spans(s): s["short_id"] for s in current["shorts"]}
    rows, number = [], max(result["next_id"], current["next_id"])
    for short in result["shorts"]:
        if short["short_id"] in known:
            if short["short_id"] not in used:
                rows.append(short)
            continue
        if any(a < y and x < b for a, b, _ in shorts.resolve(short, program) for x, y, _ in taken):
            continue
        if _spans(short) in same:
            short = dict(short, short_id=same[_spans(short)])
        elif short["short_id"] in used:
            short, number = dict(short, short_id=f"short-{number:03d}"), number + 1
        rows.append(short)
    return shorts.validate(dict(result, shorts=mine + rows, next_id=number))


def _spans(short):
    return tuple((s["t_ini"], s["t_fin"]) for s in short["segments"])


def only(value, keys, name):
    """Un dato de fuera con otra forma se explica en vez de fallar o ignorarse."""
    if not isinstance(value, dict) or not value.keys() <= set(keys):
        raise ValueError(f"{name}: usa solo {', '.join(keys)}.")
    return value


def completed(choice, catalog):
    """Un agente sin preferencia para shorts empieza en el primer modelo de su cuenta."""
    choice = dict(choice, model=choice["model"] or next(iter(catalog), ""))
    levels = catalog.get(director.resolve_choice(catalog, choice)["model"]) if catalog else None
    return dict(choice, effort=choice["effort"] or (levels[0] if levels else ""))


def listen(master, audio, cancel=None):
    """{pista: [(inicio, fin)]} con los ratos en que suena cada micro. `audio` es {pista: ruta}."""
    spoken = {}
    for w in cep.words(master):
        spoken.setdefault(w["track_id"], []).append((w["t_ini"], w["t_fin"]))
    return {tid: pause_analysis.listen(path, spoken.get(tid, ()), cancel=cancel).runs for tid, path in audio.items()}


def arranged(document, master, info, cameras=None, *, cancel=None):
    """(secuencias, sus shorts, avisos) de lo que se exporta. `cameras` es (decisiones, actividad, voces) del director."""
    sequences, fine, warnings = [], [], []
    for short in document["shorts"]:
        if short["state"] == "disabled":
            continue
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Exportación de shorts cancelada.")
        try:
            montage = shorts.montage(short, document, master["media"]["fingerprint"])
            shots = []
            if cameras:
                decisions, activity, voices = cameras
                shots = editorial_angles.shots(decisions, info, master, editorial_angles.unused(montage, info["duracion"]),
                                               activity=activity, rows=voices)
            exchange.plan(info, montage, shots=shots, cancel=cancel)
        except ValueError as error:
            warnings.append(f"«{short['title']}» no se ha exportado. {error}")
            continue
        sequences.append({"name": file_stem(short), "document": montage, "shots": shots, "marks": ()})
        fine.append(short)
    return sequences, fine, warnings


def expected(sequences):
    """Lo que debe llevar el XML de esas secuencias, para releerlo con `exchange_audit.shorts`."""
    rows = []
    for sequence in sequences:
        pieces = editorial_montaje.flatten(sequence["document"])
        rows.append({"name": sequence["name"], "pieces": [(p["source_ini"], p["source_fin"]) for p in pieces],
                     "cameras": [p.get("camera") for p in pieces],
                     "shots": [(s.t_ini, s.t_fin, s.camera) for s in sequence["shots"]]})
    return rows


def write_export(folder, document, master, info, cameras=None, *, cancel=None):
    """Escribe el XML, los subtítulos y el archivo del panel. Devuelve (archivos, avisos, shorts del XML, `expected`).

    Lo que un short no admite se explica y el resto sale igual. Los archivos aparecen todos a la vez, cuando ya
    están completos."""
    sequences, fine, warnings = arranged(document, master, info, cameras, cancel=cancel)
    index, captions = cep.spoken(master), {}
    for sequence, short in zip(sequences, fine):
        try:
            captions[sequence["name"] + ".json"] = cep.short_captions(master, short, document["program"], index=index)
        except ValueError as error:
            warnings.append(f"«{short['title']}» sale sin subtítulos. {error}")
    if not sequences:
        raise ValueError("Ningún short se puede exportar. " + " ".join(warnings))
    panel, problems = _panel(master, document, fine)
    folder = make_folder(folder)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".exportando-") as staging:
        exchange.write_many(Path(staging, XML), info, sequences, vertical=document["vertical"], cancel=cancel)
        for name, value in {**captions, **({PANEL_FILE: panel} if panel else {})}.items():
            atomic_write_json(Path(staging, name), value)
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Exportación de shorts cancelada.")
        files = [XML, *([PANEL_FILE] if panel else []), *captions]
        for name in files:
            os.replace(Path(staging, name), folder / name)
    return [folder / name for name in files], warnings + problems, fine, expected(sequences)


def _panel(master, document, rows):
    """El archivo del panel con los shorts que admite, y por qué no lleva los demás."""
    def plan(chosen):
        return cep.shorts_from(master, dict(document, shorts=chosen))

    try:
        return plan(rows), _shared(rows, document["program"])
    except ValueError:
        pass  # Uno solo los para a todos. Se buscan los que sí caben.
    chosen, result, problems = [], None, []
    for short in rows:
        try:
            result = plan([*chosen, short])
            chosen.append(short)
        except ValueError as error:
            problems.append(f"El panel de Premiere no lleva «{short['title']}», que sí está en el XML. {error}")
    return result, problems + _shared(chosen, document["program"])


def _shared(rows, program):
    """Los shorts con material en común. El XML los admite, pero el panel no los monta a la vez."""
    pieces, said = [shorts.resolve(short, program) for short in rows], []
    for i, one in enumerate(rows):
        for j in range(i + 1, len(rows)):
            common = math.fsum(max(0.0, min(b, y) - max(a, x)) for a, b, _ in pieces[i] for x, y, _ in pieces[j])
            if common > 0.001:
                said.append(f"«{one['title']}» y «{rows[j]['title']}» comparten {shorts._decimal(max(common, 0.1))} s. "
                            "El panel de Premiere no los monta juntos: hazlo por separado o usa el XML.")
    return said


def _stamps(folder, names):
    return {name: [stat.st_mtime_ns, stat.st_size] for name in names if (path := folder / name).is_file()
            for stat in [path.stat()]}


def export_folder(base, names, digest, record):
    """`base`, o la primera «Versión N» que no pise una exportación distinta o retocada a mano."""
    number = 1
    while True:
        name = f"Versión {number}" if number > 1 else ""
        folder, saved = base / name, record.get(name) or {}
        same = saved.get("digest") == digest and _stamps(folder, saved["files"]) == saved["files"]
        if same or not any((folder / n).exists() for n in {*names, *saved.get("files", ()), XML}):
            return name, folder
        number += 1


# ---- controlador ----
class Shorts:
    def __init__(self, workspace):
        self.w = workspace
        self.window = self.job = self.sign_in = None
        self.catalogs, self.connecting, self.signed_out = {}, set(), set()
        self.offline = {}  # Por qué no se pudo leer la cuenta de cada agente.
        self._clear()
        workspace.layers.register("shorts", lambda: self.document, self._restore)
        workspace.listeners["shorts"] = self.event

    def _clear(self):
        self.document = self.path = None
        self.saved = None  # Búsqueda a medias: lo que se pidió, desde dónde y lo ya respondido.
        self.damaged = ""  # Por qué no se abrió el archivo guardado. Dura hasta que se guarda otro.
        self.error, self.progress, self.exported = "", None, None
        self.rows = None  # Lo que debe llevar el XML que se acaba de escribir.
        self.last = None  # Cómo acabó el último trabajo.
        self.dismissed = False  # La persona ya lo leyó.
        self.choice, self.picks = dict(director.DEFAULTS), {}
        self.limits, self.instruction = dict(shorts.LIMITS), ""
        self._vertical = None  # El formato pedido en este proyecto. Sin él manda el último que eligió la persona.
        self._built = None  # Clips con los que se abrió el short en el timeline.
        self._back = False  # «Con cortes» estaba puesto al abrirlo.

    # ---- proyecto ----
    def reset(self):
        """Otro proyecto. Una búsqueda en marcha se cancela y su avance queda guardado en el suyo."""
        if self.job:
            self.w.cancel.set()
            self.job = None
        self.cancel_sign_in()
        if self.w.editor.info is self.w.info:  # Con otro medio ya en el editor, lo cierra el propio Montaje.
            self.leave()
        self._destroy()
        self._clear()

    def load(self):
        """Lee los shorts y la búsqueda a medias del proyecto abierto. Un archivo dañado se avisa y no se borra."""
        store = self.w.layers.store
        if store is None:
            return
        self.path = store.root / "views" / shorts.FILE
        self.document, self.damaged = None, ""
        try:
            self.document = shorts.load(self.path, fingerprint=store.master["media"]["fingerprint"],
                                        duration=store.master["media"]["duration"])
        except (OSError, ValueError) as error:
            why = str(error) if type(error) is ValueError else "El archivo está dañado o no se puede leer."
            self.damaged = (f"No se pudieron abrir los shorts guardados. {why} Si buscas otra vez, ese archivo se conserva "
                            "aparte.")
            self.w._append_log(f"Shorts · {self.damaged} ({error})")
        try:
            self.saved = read_json(self._run_path())
            if self.saved["schema"] != RUN or not {"choice", "limits", "checkpoint"} <= self.saved.keys():
                self.saved = None
        except (OSError, ValueError, KeyError, TypeError):
            self.saved = None
        source = self.saved or self.document
        if source:
            request = self.saved["choice"] if self.saved else source["request"]
            if request.get("agent") in ai_agents.TRANSPORTS:
                self.choice = self._picked({k: request[k] for k in director.DEFAULTS if request.get(k)})
            self.limits, self._vertical = dict(source["limits"]), bool(source["vertical"])
            self.instruction = self.saved["instruction"] if self.saved else source["request"].get("instruction", "")
        self._changed()

    def _folder(self):
        """Lo que solo sirve para trabajar con la IA. Lleva texto del episodio y no sale del proyecto."""
        project = self.w.projects.current
        return (project.root / "AI" if project else self.w.layers.store.root / ".transcriptor") / "shorts"

    def _run_path(self):
        return self._folder() / f"{chat_origin(self.w.layers.store)[:24]}.json"

    @property
    def available(self):
        return bool(self.w.codex.ready())

    @property
    def stale(self):
        """El episodio cambió desde que se buscaron los shorts."""
        return bool(self.document and self.w.trims and shorts.stale(self.document, self.w.trims))

    @property
    def vertical(self):
        """9:16 o el formato del episodio. Es del documento, y sin shorts todavía, lo elegido para cuando los haya."""
        if self.document:
            return self.document["vertical"]
        return bool(hardware.load()["shorts_vertical"]) if self._vertical is None else self._vertical

    @property
    def draft(self):
        """Hay un borrador de cortes sin aplicar, y los shorts no lo tienen en cuenta."""
        return bool(self.w.codex.review.pending)

    @property
    def resumable(self):
        """La búsqueda que se quedó a medias sigue valiendo para este episodio."""
        store = self.w.layers.store
        return bool(self.saved and not self.job and self.available
                    and same_identity(self.saved["media"], store.master["media"]["fingerprint"])
                    and self.saved["program"] == self._program()["digest"])

    @property
    def opened(self):
        """Identificador del short abierto en el timeline, o None."""
        key = self.w.montage.external
        return key.removeprefix(KEY) if isinstance(key, str) and key.startswith(KEY) else None

    def _program(self):
        return shorts.freeze(self.w.trims, self.w.layers.store.master["media"]["duration"])

    def _master(self):
        """La transcripción con las voces corregidas y la ruta de la secuencia abierta."""
        master = self.w.voices.master
        return {**master, "media": {**master["media"], "path": self.w.info["path"]}}

    def _existing(self):
        if not self.document:
            raise ValueError("Todavía no hay shorts. Búscalos primero.")
        return self.document

    def _idle(self):
        w = self.w
        if self.job and self.job["label"] == SEARCH:
            raise ValueError("Ya se están buscando shorts. Espera a que termine o cancélalo.")
        if w.processing or w.sources.loading or (w.worker and w.worker.is_alive()):
            raise ValueError("Espera a que termine la operación actual.")
        if not self.available:
            raise ValueError("Primero procesa las voces del episodio.")

    # ---- documento ----
    def _save(self, document):
        kept = keep_aside(self.path) if self.damaged else ""
        shorts.save(self.path, document)
        self.document, self.damaged = document, ""
        if kept:
            self.w._append_log(f"Shorts · El archivo que no se pudo abrir se conserva aparte · {kept}")

    def _commit(self, label, document):
        """Todo cambio pasa por aquí: se guarda, se puede deshacer y se ve en el momento."""
        if document != self.document:
            self.w.layers.transact("shorts: " + label, ["shorts"], lambda: self._save(document))
        self._changed()

    def _restore(self, snapshot):
        """Deshacer y rehacer, por el mismo camino que guarda. None es que no había shorts."""
        def ids(document):
            return {s["short_id"] for s in (document or {}).get("shorts", ())}

        # Los shorts solo llegan con una búsqueda: si deshacer se lleva alguno, lo deshecho es la búsqueda.
        unsearched = self.w.layers.undoing and not ids(self.document) <= ids(snapshot)
        if snapshot is None:
            self.path.unlink(missing_ok=True)
            self.document = None
        else:
            self._save(snapshot)
        if self.window and not self.w.layers.undoing:
            self.window.say("")  # Rehacer deja sin sentido lo que se dijo al deshacer.
        self._changed()
        if unsearched and self.window:  # En lugar de decir que el short abierto se ha cerrado.
            self.window.say("Se ha deshecho la búsqueda de shorts. ⇧⌘Z la recupera.")
        if str(self.w.pipeline_title.cget("text")).startswith("Shorts · "):  # Si no, arriba ya se cuenta otra cosa.
            self.w.pipeline_title.configure(text="Shorts · " + self._standing(), text_color=MUTED)

    def _changed(self):
        self._sync()
        self.refresh()

    def refresh(self):
        if self.window:
            self.window.refresh()

    def set_state(self, short_id, state):
        """`accepted`, `disabled` o `proposed`. Devuelve el short."""
        document = self._existing()
        if state not in shorts.STATES:
            raise ValueError("El estado de un short es accepted, disabled o proposed.")
        title = shorts.by_id(document, short_id)["title"]
        self._commit(f"{VERBS[state]} «{title}»", shorts.with_state(document, short_id, state))
        return self._row(shorts.by_id(self.document, short_id))

    def set_segments(self, short_id, segments):
        """Cambia los tramos, [{t_ini, t_fin, role?, camera?}] en segundos de Fuente y en orden. Devuelve el short."""
        document = self._existing()
        short = shorts.by_id(document, short_id)
        montage = editorial_montaje.new_document(document["media"], document["duration"])
        if not isinstance(segments, (list, tuple)):
            raise ValueError("Los tramos son una lista, cada uno con t_ini y t_fin.")
        for number, segment in enumerate(segments, 1):
            only(segment, ("t_ini", "t_fin", "role", "camera"), f"Tramo {number}")
            a, b = (finite_time(segment.get(key), name=f"{key} del tramo {number}") for key in ("t_ini", "t_fin"))
            if not 0 <= a < b <= document["duration"]:
                raise ValueError("Cada tramo empieza antes de terminar y está dentro del episodio.")
            extra = {k: segment[k] for k in ("role", "camera") if segment.get(k) is not None}
            montage, _ = editorial_montaje.add_clip(montage, a, b, state="accepted", **extra)
        new = shorts.from_montage(short, montage, document["program"])
        self._commit(f"ajustar «{short['title']}»", shorts.with_short(document, new))
        return self._row(shorts.by_id(self.document, short_id))

    def set_vertical(self, vertical):
        """Formato de las secuencias que se exportan: 9:16 o el del episodio."""
        if self.document:
            self._commit("formato " + ("vertical" if vertical else "del episodio"),
                         dict(copy.deepcopy(self.document), vertical=bool(vertical)))
            return
        self._vertical = bool(vertical)
        run = self.job["saved"] if self.job else self.saved
        if run:
            run["vertical"] = self._vertical  # Al continuarla otro día se recuerda.
        self.refresh()

    def choose_vertical(self, vertical):
        """El formato que elige la persona. Se recuerda en este Mac para los próximos episodios y para la ventana Agente."""
        hardware.set_(shorts_vertical=bool(vertical))
        if self.document or self.job or self.saved:
            self.set_vertical(vertical)
        else:
            self._vertical = None
            self.refresh()

    def update(self):
        """Pasa los shorts a los cortes de ahora. Devuelve los que han cambiado, que quedan avisados."""
        before = self._existing()
        after = shorts.refresh(before, self.w.trims)
        changed = [new["short_id"] for old, new in zip(before["shorts"], after["shorts"])
                   if shorts.resolve(old, before["program"]) != shorts.resolve(new, after["program"])]
        self._commit("actualizar al episodio", after)
        return changed

    # ---- timeline ----
    def _montage(self, short):
        return shorts.montage(short, self.document, self.w.layers.store.master["media"]["fingerprint"])

    @staticmethod
    def _shape(montage):
        return [(c["source_ini"], c["source_fin"], c["label"], c.get("camera")) for c in montage["clips"]]

    def show(self, short_id):
        """Arma el short en el timeline para verlo y ajustarlo. Si ya hay otro abierto, lo cambia. Devuelve el short."""
        document = self._existing()
        short = shorts.by_id(document, short_id)
        if not shorts.resolve(short, document["program"]):
            raise ValueError(f"«{short['title']}» ya no está en el episodio. Descártalo o deshaz el corte.")
        if self.w.montage.mode == "source":  # También con otro short en espera: se vuelve a lo último que se vio.
            self._back = self.w.program.on
        montage = self._montage(short)
        self._built = self._shape(montage)
        self.w.montage.open_document(montage, key=KEY + short_id, title=short["title"], history="shorts",
                                     save=lambda doc: self._adjusted(short_id, doc))
        self.refresh()
        return self._row(short)

    def next(self):
        """Abre el short siguiente sin salir del timeline. Salta los descartados."""
        return self._step(1)

    def previous(self):
        return self._step(-1)

    def _step(self, delta):
        rows = self._existing()["shorts"]
        at = next((i for i, s in enumerate(rows) if s["short_id"] == self.opened), -1 if delta > 0 else len(rows))
        for short in rows[at + 1:] if delta > 0 else rows[:max(0, at)][::-1]:
            if short["state"] != "disabled" and shorts.resolve(short, self.document["program"]):
                return self.show(short["short_id"])
        raise ValueError("No hay más shorts." if delta > 0 else "Este es el primer short.")

    def leave(self):
        """Cierra el short abierto y deja el timeline donde estaba."""
        if not self.opened:
            return
        back = self._back and self.w.montage.mode == "montage"
        self._built, self._back = None, False
        self.w.montage.close_document()
        if back and self.w.montage.mode == "source":
            self.w.program.set(True)
        self.refresh()

    def _adjusted(self, short_id, montage):
        """Guarda lo ajustado en el timeline. Lo llama Montaje dentro de su propia entrada del historial."""
        document = self._existing()
        short = shorts.by_id(document, short_id)
        new = shorts.from_montage(short, montage, document["program"])
        if new != short:
            self._save(shorts.with_short(document, new))
        self._built = self._shape(self._montage(shorts.by_id(self.document, short_id)))
        if abs(editorial_montaje.total_seconds(montage) - shorts.seconds(new, document["program"])) > 0.05:
            # Se añadió algo que el episodio cortó. El timeline debe enseñar lo que se ha guardado.
            self._built = None
            self.w.f.after_idle(self._sync)
        self.refresh()

    def _sync(self):
        """El short abierto cambió por otro camino, como deshacer o actualizar: el timeline lo sigue."""
        if not self.opened:
            return
        short = next((s for s in (self.document or {}).get("shorts", ()) if s["short_id"] == self.opened), None)
        if short is None or not shorts.resolve(short, self.document["program"]):
            self.leave()
            if self.window:
                self.window.say("El short que tenías abierto ya no está y se ha cerrado.", warning=True)
            return
        montage = self._montage(short)
        if self._shape(montage) != self._built:
            self._built = self._shape(montage)
            self.w.montage.refresh_document(montage)

    # ---- cuenta de IA ----
    def catalog(self, agent=None):
        """Modelos de la cuenta. Sirven también los que ya leyó la ventana de IA."""
        agent = agent or self.choice["agent"]
        return self.catalogs.get(agent) or self.w.codex.catalogs.get(agent) or {}

    def choose(self, **fields):
        """Agente, modelo o razonamiento de los shorts. No toca lo elegido en Podcast."""
        self._adopt(self._picked(fields))
        self.refresh()

    def _picked(self, fields):
        """La elección con esos cambios. Cada agente parte de lo suyo, porque un modelo de Claude no sirve en Codex."""
        only(fields, director.DEFAULTS, "Modelo de los shorts")
        agent = fields.get("agent", self.choice["agent"])
        if agent not in tuple(ai_agents.TRANSPORTS):
            raise ValueError("El agente es claude o codex.")
        if agent == self.choice["agent"]:
            base = self.choice
        else:
            blank = director.DEFAULTS if agent == director.DEFAULTS["agent"] else {"model": "", "effort": ""}
            base = self.picks.get(agent) or blank
        choice = {**base, **fields, "agent": agent}
        if not all(isinstance(value, str) for value in choice.values()):
            raise ValueError("El modelo y el razonamiento se indican con su nombre.")
        return completed(choice, self.catalog(agent))

    def _adopt(self, choice):
        if choice["agent"] != self.choice["agent"]:
            self.cancel_sign_in()  # El acceso que espera en el navegador es del otro agente.
            self.picks[self.choice["agent"]] = self.choice
        self.choice = choice

    def problem(self):
        """Qué falta en la cuenta para usar lo elegido, o vacío."""
        catalog = self.catalog()
        return director.check_choice(catalog, self.choice)[1] if catalog else self.offline.get(self.choice["agent"], "")

    def connect(self, *, sign_in=False):
        """Lee los modelos de la cuenta sin gastar uso. Con `sign_in` antes espera el acceso en el navegador."""
        agent = self.choice["agent"]
        if agent in self.connecting:
            return
        self.connecting.add(agent)
        self.signed_out.discard(agent)
        self.catalogs.pop(agent, None)
        self.offline.pop(agent, None)
        cancel = self.sign_in = threading.Event() if sign_in else None
        self.refresh()

        def work():
            try:
                if cancel:
                    ai_agents.TRANSPORTS[agent].login(cancel)
                result = {"catalog": ai_agents.TRANSPORTS[agent].models()}
            except Exception as error:
                result = {"error": str(error), "signed_out": isinstance(error, LoginRequired)}
            self.w.events.put({"tipo": "shorts:models", "agent": agent, **result})

        threading.Thread(target=work, daemon=True, name="shorts-modelos").start()

    def sign_back(self):
        """Entra en la cuenta de la búsqueda a medias. Después se puede continuar."""
        self.choose(agent=self.saved["choice"]["agent"])
        self.error = ""
        self.connect(sign_in=True)

    def cancel_sign_in(self):
        if self.sign_in:
            self.sign_in.set()
            self.sign_in = None

    def _connected(self, event):
        agent = event["agent"]
        self.connecting.discard(agent)
        self.catalogs[agent] = event.get("catalog", {})
        (self.signed_out.add if event.get("signed_out") else self.signed_out.discard)(agent)
        self.offline[agent] = event.get("error", "")
        if agent == self.choice["agent"]:
            self.sign_in = None
            self.choice = completed(self.choice, self.catalogs[agent])
        self.refresh()

    # ---- búsqueda ----
    def request(self, choice=None, limits=None, instruction="", vertical=None, again=False, origin="persona"):
        """Busca shorts en el episodio con los cortes aplicados. Devuelve `snapshot()` con la búsqueda en marcha.

        Lo que no se indique sigue como está elegido, menos la instrucción, que se queda vacía. Con `again` hace
        otra búsqueda: conserva los aceptados, ajustados y descartados, y reemplaza el resto. Con `origin="agente"`
        lo que la persona tiene elegido para sus búsquedas no cambia."""
        self._idle()
        if self.document and self.document["shorts"] and not again:
            raise ValueError("Ya hay shorts. Busca otra vez con again=True: se conservan los que ya has decidido.")
        reuse = self.saved["checkpoint"] if self.resumable and not again else None
        if not isinstance(instruction, str):
            raise ValueError("La instrucción es un texto.")
        limits = {**self.limits, **only(limits or {}, shorts.LIMITS, "Cantidad y duración")}
        return self._launch(self._picked(choice or {}), limits, instruction,
                            self.vertical if vertical is None else bool(vertical),
                            copy.deepcopy(self.document) if again else None, reuse, origin)

    def resume(self, choice=None, origin="persona"):
        """Continúa la búsqueda que se quedó a medias. Lo ya respondido no se vuelve a pedir."""
        self._idle()
        if not self.saved:
            raise ValueError("No hay ninguna búsqueda a medias.")
        if not self.resumable:
            raise ValueError("El episodio cambió desde que se paró la búsqueda. Empieza otra.")
        saved = self.saved
        return self._launch(self._picked(choice or {}), saved["limits"], saved["instruction"], self.vertical,
                            saved["previous"], saved["checkpoint"], origin)

    def _launch(self, choice, limits, instruction, vertical, previous, checkpoint, origin):
        w, store, agent = self.w, self.w.layers.store, choice["agent"]
        limits, catalog = shorts.check_limits(limits), self.catalog(agent)
        if catalog:
            fine, message = director.check_choice(catalog, choice)
            if not fine:
                raise ValueError(message)
        zones = next((layer["items"] for layer in w.layers.all() if layer["layer_id"] == "autor"), [])
        program, path = self._program(), self._run_path()
        saved = {"schema": RUN, "media": store.master["media"]["fingerprint"], "program": program["digest"],
                 "choice": choice, "limits": limits, "instruction": instruction, "vertical": vertical,
                 "previous": previous, "checkpoint": checkpoint}
        master = self._master()
        derived = w._master_path() if master.get("derivation") or master.get("retimed_from") else None
        request = director.Request(master, program, copy.deepcopy(zones), limits, instruction,
                                   resume=checkpoint, previous=previous)
        make_folder(path.parent, 0o700)
        if origin == "persona":
            self._adopt(choice)
            self.limits, self.instruction = dict(limits), instruction
        if vertical != self.vertical or not self.document:  # Lo que se elija después para otro episodio no lo cambia.
            self.set_vertical(vertical)
        job = self._begin(SEARCH, saved=saved, path=path, origin=origin)

        def progress(update):
            w.events.put({"tipo": "shorts:progress", "job": job, "update": update})

        def keep(state):
            saved["checkpoint"] = state
            try:
                atomic_write_json(path, saved)
            except OSError as error:
                # Lo que ya está pagado vale más que poder continuar después.
                progress(Update("retry", f"No se pudo guardar el avance · {explain(error)}"))

        def work():
            cancel = w.cancel
            models = catalog
            if not models:
                models = ai_agents.TRANSPORTS[agent].models()
                w.events.put({"tipo": "shorts:models", "agent": agent, "catalog": models})
                saved["choice"] = completed(choice, models)
                fine, message = director.check_choice(models, saved["choice"])
                if not fine:
                    raise ValueError(message)
            exact = request.choice = director.resolve_choice(models, saved["choice"])

            def ask(prompt, schema):
                return ai_agents.ask(agent, path.parent, prompt, schema, exact["model"], exact["effort"], cancel,
                                     progress=progress)

            request.runs = self._sounds(master, derived, cancel, progress)
            document = request.run(ask, cancel, progress, checkpoint=keep)
            return {"document": document, "halted": request.halted, "signed_out": request.signed_out}

        self._run(job, work, "Shorts · Preparando el episodio…")
        return self.snapshot()

    def cancel(self):
        """Para la búsqueda o la exportación en curso. El final llega por `_end`. Devuelve si había algo que parar."""
        if not self.job:
            return False
        self.w.activity.request_cancel()
        self.refresh()
        return True

    def _sounds(self, master, derived, cancel, progress):
        """Los ratos en que suena cada micro. Sin su audio la búsqueda sigue, con los bordes que dé el texto."""
        root = self.w.layers.store.root
        try:
            if derived:
                from editorial_projects import ensure_track_audio

                audio = ensure_track_audio(derived, master["media"]["path"], cancel=cancel)
            else:
                audio = {tid: root / "tracks" / tid / "audio.flac" for tid in master["tracks"]}
            return listen(master, audio, cancel)
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError) as error:
            progress(Update("retry", f"No se pudieron escuchar los micros · {explain(error)}"))
            return {}

    # ---- trabajos ----
    def _begin(self, label, **data):
        self.error, self.exported, self.last, self.dismissed = "", None, None, False
        self.rows = None
        self.progress = {"step": 0, "steps": len(STEPS) if label == SEARCH else 0, "fraction": 0.0, "text": ""}
        self.job = {"label": label, "started": time.monotonic(), **data}
        return self.job

    def _run(self, job, work, text):
        def guarded():
            try:
                result = work()
            except Exception as error:
                result = {"error": explain(error) or type(error).__name__, "cancelled": isinstance(error, InterruptedError),
                          "signed_out": isinstance(error, LoginRequired)}
            self.w.events.put({"tipo": "shorts:end", "job": job, **result})

        self.progress["text"] = text
        gc.collect()  # Los tipos de letra de Tk se liberan aquí y no en el trabajador.
        self.w._background(guarded, label=job["label"])
        self.w.pipeline_title.configure(text=text)
        self.refresh()

    def event(self, event):
        kind = event["tipo"]
        if kind == "shorts:models":
            self._connected(event)
        elif kind == "shorts:end":
            self._end(event)
        elif event["job"] is self.job:
            self._progressed(event["update"])

    def _progressed(self, update):
        # Los resúmenes del agente y sus señales de vida no cambian el estado de la búsqueda.
        if update.kind in ("pulse", "summary", "started", "completed"):
            return
        text, progress = update.text, self.progress
        progress["text"] = text
        if found := _STEP.match(text):
            step, batch = int(found[1]), _BATCH.search(text)
            part = (int(batch[1]) - 1) / int(batch[2]) if batch else 0.0
            # El resumen con el que acaba una pasada no lleva lote, y la barra no debe volver atrás.
            fraction = max(progress["fraction"], (step - 1 + part) / len(STEPS))
            progress.update(step=step, fraction=fraction, text=text[found.end():])
            self.w.activity.update_progress(progress["fraction"])
        if update.kind not in ("approved", "revision"):  # Llevan texto de la IA sobre el episodio.
            self.w._append_log("Shorts · " + text)
        if not self.w.cancel.is_set():
            self.w.pipeline_title.configure(text="Shorts · " + text)
        self.refresh()

    def _end(self, event):
        """El único final de una búsqueda o una exportación: éxito, fallo o cancelación."""
        w, job = self.w, event["job"]
        if w._worker_label == job["label"]:
            w._background_done()
        if job is not self.job:
            return  # Era de otro proyecto. Su avance quedó guardado allí.
        self.job = self.progress = None
        if event.get("signed_out"):
            agent = job["saved"]["choice"]["agent"]
            self.catalogs.pop(agent, None)
            self.w.codex.catalogs.pop(agent, None)
            self.signed_out.add(agent)
            self.offline[agent] = event.get("error", "")
        with w.layers.history.by(job.get("origin", "persona")):
            result, text = self._closed(job, event)
        self.last = {"job": "search" if job["label"] == SEARCH else "export", "result": result, "text": text}
        w.pipeline_title.configure(text="Shorts · " + text, text_color=SUCCESS if result == "done" else WARNING)
        w.editor.status("Shorts · " + text)
        w._append_log("Shorts · " + text)
        self.refresh()
        if self.window and result == "cancelled":
            self.window.say(text)

    def _closed(self, job, event):
        """Guarda lo que trajo el trabajo. Devuelve cómo acabó y qué se dice."""
        try:
            before = ((job.get("saved") or {}).get("previous") or {}).get("shorts", ())
            if event.get("halted") and any(not shorts.decided(s) and not shorts.unread(s) for s in before):
                # Lo que ya estaba revisado no se cambia por ideas a medias. Al continuar se reemplaza.
                # El aviso habla del orden de la lista nueva, que no se enseña.
                why = event["document"]["notice"].replace(" Se ordenan por la nota de la lectura a ciegas.", "")
                return self._stopped(job, {"error": why + " Mientras tanto se conservan los shorts que ya tenías."})
            if "document" in event:
                text = self._found(job, event["document"])
                return ("failed", self._halted(event["document"])) if event.get("halted") else ("done", text)
            if "files" in event:
                return "done", self._written(event)
            return self._stopped(job, event)
        except (OSError, ValueError) as error:  # No se pudo guardar. La búsqueda se puede continuar sin repetirla.
            return self._stopped(job, {"error": f"No se pudo guardar el resultado. {explain(error)}"})

    def _found(self, job, document):
        saved = job["saved"]
        document = carry(dict(document, vertical=self.vertical), self.document, saved["previous"])
        self._commit("buscar", document)
        self.saved = saved if document["notice"] and saved["checkpoint"] else None
        if not self.saved:
            job["path"].unlink(missing_ok=True)
        return self._ready(document) or "No se encontró ningún short nuevo."

    @staticmethod
    def _ready(document):
        found = sum(s["state"] == "proposed" for s in document["shorts"])
        return (f"{_many(found, 'propuesta lista. Ábrela', 'propuestas listas. Ábrelas')} en la ventana de shorts."
                if found else "")

    def _standing(self):
        """Lo que hay después de deshacer o rehacer."""
        if not self.document or not self.document["shorts"]:
            return "Todavía no hay shorts."
        if any(shorts.unread(s) for s in self.document["shorts"]):
            return self._halted(self.document)
        return self._ready(self.document) or "No queda ninguno por decidir."

    @staticmethod
    def _halted(document):
        """La IA dejó de responder y se entrega lo que había. La ventana dice por qué y deja continuar."""
        raw = sum(shorts.unread(s) for s in document["shorts"])
        found = sum(s["state"] == "proposed" for s in document["shorts"])
        return "Búsqueda detenida · " + (f"{raw} sin revisar." if raw else
                                         f"{_many(found, 'propuesta', 'propuestas')} hasta ahora.")

    def _stopped(self, job, event):
        """Un trabajo que no llegó al final. Devuelve cómo acabó y qué se dice."""
        saved = job.get("saved")
        kept = bool(saved and saved["checkpoint"])
        if kept:
            self.saved = saved
        if event.get("cancelled"):
            if not saved:
                return "cancelled", "Exportación cancelada."
            return "cancelled", "Búsqueda cancelada." + (" Puedes continuarla." if kept and self.resumable else "")
        self.error = event["error"]
        return "failed", self.error

    def dismiss(self):
        """La persona ya leyó cómo acabó el último trabajo. `snapshot()` lo sigue contando."""
        self.dismissed = True
        self.refresh()

    # ---- exportación ----
    def frozen(self):
        """(shorts sin descartar, transcripción, medio, cámaras) para `arranged`, copiados para otro hilo."""
        w, angles, document = self.w, self.w.angles, copy.deepcopy(self._existing())
        document["shorts"] = [s for s in document["shorts"] if s["state"] != "disabled"]
        cameras = None
        if angles.doc is not None and "sequence" in w.info:
            cameras = copy.deepcopy(angles.doc), angles.activity, angles.voices
        return document, self._master(), copy.deepcopy(w.info), cameras

    def export(self):
        """Exporta a Premiere los shorts que no están descartados. Devuelve las rutas que se van a escribir.

        Va en segundo plano. Al terminar, `snapshot()["exported"]` dice qué se escribió y qué no cupo."""
        self._idle()
        if self.stale:
            raise ValueError("El episodio cambió desde que se buscaron los shorts. Actualízalos antes de exportar.")
        w, (document, master, info, cameras) = self.w, self.frozen()
        if not document["shorts"]:
            raise ValueError("Todos los shorts están descartados. Recupera alguno para exportarlo.")
        angles, voices, base = w.angles, w.voices.review, w.projects.exports("Shorts")
        if base is None:
            base = w.layers.store.root.parent / "Exports" / "Shorts"
        names = [XML, PANEL_FILE, *(file_stem(s) + ".json" for s in document["shorts"])]
        digest = digest_json([
            document["program"]["digest"], document["vertical"], w.layers.store.source_digest,
            voices.edits if voices else {}, w.info.get("sequence"), angles.doc and angles.doc["revision"],
            [[s[k] for k in ("short_id", "title", "reason", "reorder_reason", "segments")] for s in document["shorts"]]])
        record_path = self._folder() / "exportaciones.json"
        try:
            record = read_json(record_path)
        except (OSError, ValueError):
            record = {}
        name, folder = export_folder(base, names, digest, record)
        job = self._begin(EXPORT)

        def work():
            files, warnings, done, rows = write_export(folder, document, master, info, cameras, cancel=w.cancel)
            record[name] = {"digest": digest, "files": _stamps(folder, [f.name for f in files])}
            atomic_write_json(record_path, record)
            return {"files": files, "warnings": warnings, "shorts": done, "rows": rows}

        self._run(job, work, "Exportando shorts…")
        return [folder / n for n in names]

    def _written(self, event):
        files = event["files"]
        folder, warnings = files[0].parent, event["warnings"]
        where = "Shorts" if folder.name == "Shorts" else f"Shorts/{folder.name}"
        rows = event["shorts"]
        waiting = sum(s["state"] == "proposed" for s in rows)
        text = (f"{_many(len(rows), 'short exportado', 'shorts exportados')} en Exports/{where}"
                + (f", {waiting} por decidir." if waiting else "."))
        self.rows = event["rows"]
        self.exported = {"folder": str(folder), "files": [str(f) for f in files], "text": text, "warnings": warnings}
        for warning in warnings:
            self.w._append_log("Shorts · " + warning)
        return text + (" Hay avisos en la ventana de shorts." if warnings else "")

    # ---- estado ----
    def _row(self, short):
        program = self.document["program"]
        return copy.deepcopy({**short, "seconds": shorts.seconds(short, program),
                              "pieces": [list(p) for p in shorts.resolve(short, program)]})

    def snapshot(self):
        """Todo lo que hay, en JSON puro: estado, progreso, lo elegido y los shorts con su duración real."""
        job, document = self.job, self.document or {}
        state = "idle"
        if job:
            state = ("cancelling" if self.w.cancel.is_set() else "searching" if job["label"] == SEARCH else "exporting")
        elif self.choice["agent"] in self.connecting:
            state = "connecting"
        return json.loads(json.dumps({
            "available": self.available, "state": state,
            "progress": {**self.progress, "seconds": round(time.monotonic() - job["started"], 1)} if job else None,
            "choice": self.choice, "models": self.catalog(), "problem": self.problem(), "limits": self.limits,
            "instruction": self.instruction, "vertical": self.vertical, "draft": self.draft, "stale": self.stale,
            "resumable": self.resumable, "error": self.error or self.damaged, "last": self.last, "open": self.opened,
            "exported": self.exported,
            **{key: document.get(key, "") for key in ("summary", "shortfall", "notice")},
            "shorts": [self._row(s) for s in document.get("shorts", ())]}, ensure_ascii=False))

    # ---- ventana ----
    def open(self):
        if not self.available:
            self.w.editor.status("Primero procesa las voces del episodio. Después podrás buscar shorts.")
            return
        if self.window:
            self.window.deiconify()
            self.window.lift()
            self.refresh()
            return
        self.window = ShortsWindow(self)
        if not self.catalog() and self.choice["agent"] not in self.connecting:
            self.connect()

    def close(self):
        """Cierra la ventana y el short abierto. Una búsqueda en marcha continúa."""
        self.leave()
        self.cancel_sign_in()
        if self.window:
            self.window.keep()
            self._destroy()
            self.w.editor.tl.focus_set()

    def _destroy(self):
        if self.window:
            window, self.window = self.window, None
            destroy_view(window)
            gc.collect()


# ---- ventana ----
TONES = {"gracioso": ("Gracioso", "#e0b354"), "interesante": ("Interesante", "#6fb1e8"), "picante": ("Picante", "#e88a72")}
MARKS = {"proposed": ("•", MUTED), "accepted": ("✓", SUCCESS), "disabled": ("✕", FAINT)}
WHOLE, VERTICAL = "Del episodio", "Vertical 9:16"
GREEN, GREEN_HOVER = "#23835f", "#2d9168"


def _many(count, one, many):
    return f"{count} {one if count == 1 else many}"


def lasting(value):
    value = math.floor(value + 0.5)
    return f"{value} s" if value < 60 else f"{value // 60}:{value % 60:02d}"


def shorten(text, font, width):
    """`text`, o lo que quepa en `width` con puntos suspensivos. Sin tamaño todavía se deja entero."""
    if width < 20 or font.measure(text) <= width:
        return text
    while text and font.measure(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


def notices(s):
    """[(texto, botón)] con todo lo que hay que saber o resolver. Cada cosa en su línea, para que ninguna tape a otra."""
    if s.job:
        return []
    document, rows = s.document or {}, []
    if s.damaged:
        rows.append((s.damaged, None))
    if s.exported and not s.dismissed:
        said = s.exported["warnings"]
        more = [f"Y {_many(len(said) - 4, 'aviso', 'avisos')} más en el Registro."] if len(said) > 4 else []
        rows.append(("\n".join([s.exported["text"], *said[:4], *more]), ("Cerrar", s.dismiss)))
    if s.stale:
        rows.append(("El episodio cambió desde que se buscaron estos shorts. Actualízalos para ver a cuáles afecta.",
                     ("Actualizar", s.update)))
    if s.error and not s.dismissed:
        rows.append((s.error, ("Cerrar", s.dismiss)))
    if s.resumable:
        agent = s.saved["choice"]["agent"]
        if s.sign_in and s.choice["agent"] == agent:
            rows.append(("Aprueba el acceso en el navegador y vuelve aquí.", ("Cancelar", s.cancel_sign_in)))
        else:
            rows.append((document.get("notice")
                         or "La última búsqueda se quedó a medias. Lo ya respondido no se vuelve a pedir.",
                         ("Iniciar sesión", s.sign_back) if agent in s.signed_out else ("Continuar", s.resume)))
    if not rows and (text := " ".join(filter(None, (document.get("notice"), document.get("shortfall"))))):
        rows.append((text, None))
    return rows


class Row(ctk.CTkFrame):
    """Un short en una línea: decisión, nota, título, tono y duración."""

    FIXED = 228  # Lo que ocupan las demás celdas.

    def __init__(self, parent, pick, run):
        super().__init__(parent, height=30, corner_radius=5, fg_color="transparent")
        self.grid_propagate(False)  # Si el título decidiera el ancho, recortarlo cambiaría otra vez la fila.
        self.grid_columnconfigure(2, weight=1)
        font, strong = ctk.CTkFont(size=13), ctk.CTkFont(size=13, weight="bold")
        self.cells = []
        for column, (width, anchor, face) in enumerate((
                (22, "center", strong), (28, "e", font), (1, "w", strong), (78, "w", ctk.CTkFont(size=12)),
                (42, "e", font), (20, "center", strong))):
            cell = ctk.CTkLabel(self, text="", width=width, height=28, anchor=anchor, font=face)
            cell.grid(row=0, column=column, sticky="ew", padx=(8 if column == 2 else 2, 2), pady=1)
            self.cells.append(cell)
        for widget in (self, *self.cells):
            widget.bind("<Button-1>", lambda _e: pick(self.short_id))
            widget.bind("<Double-Button-1>", lambda _e: run(self.short_id))
        self.bind("<Configure>", lambda _e: self._fit())
        self.short_id = self.shown = None

    def _fit(self):
        """El título que no cabe acaba en puntos suspensivos. Entero está al lado."""
        if self.shown:
            cell, room = self.cells[2], self._reverse_widget_scaling(self.winfo_width()) - self.FIXED
            text = shorten(self.shown[0]["title"], cell.cget("font"), room)
            if text != cell.cget("text"):
                cell.configure(text=text)

    def show(self, row, selected, opened):
        values = row, selected, opened
        if values == self.shown:
            return
        self.shown, self.short_id = values, row["short_id"]
        off = row["state"] == "disabled"
        self.configure(fg_color=RAISED if selected else "transparent")
        mark, color = MARKS[row["state"]]
        tone, tint = TONES[row["tone"]]
        for cell, (text, shade) in zip(self.cells, (
                ("▶" if opened else mark, ACCENT if opened else color),
                ("—" if shorts.unread(row) else str(row["score"]), PLAIN),
                (row["title"], TEXT), (tone, tint), (lasting(row["seconds"]), PLAIN),
                ("!" if row["notice"] else "", WARNING))):
            cell.configure(text=text, text_color=FAINT if off else shade)
        self._fit()


class ShortsWindow(ctk.CTkToplevel):
    """Dos caras: la lista completa y, con un short en el timeline, una barra que no lo tapa."""

    def __init__(self, controller):
        w = controller.w
        super().__init__(w.f, fg_color=BACK)
        self.s = controller
        self.selected = None
        self._clicked = -1.0
        self._decided = None, -1.0  # La última decisión y cuándo se tomó.
        self.form_open = False  # «Buscar otra vez», con shorts ya en la lista.
        self.listing = False  # La lista entera, aunque haya un short abierto.
        self.rows, self._timer, self._compact, self._opened, self._seen = [], None, False, None, None
        self.title("Shorts")
        parent = w.f.winfo_toplevel()
        x = max(0, min(parent.winfo_rootx() + 60, self.winfo_screenwidth() - 960))
        y = max(30, min(parent.winfo_rooty() + 40, self.winfo_screenheight() - 700))
        self.geometry(f"940x640+{x}+{y}")
        self.minsize(820, 520)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", controller.close)
        self._build()
        self._fill()
        self.refresh()
        self._keys()
        self._timer = self.after(500, self._tick)
        self.after(120, self._raise)

    def _raise(self):
        if self.s.window is self:
            self.lift()

    # ---- construcción ----
    def _button(self, parent, text, command, width=90, *, primary=False, tip=None):
        button = ctk.CTkButton(parent, text=text, width=width, height=30, command=command,
                               fg_color=GREEN if primary else BUTTON, hover_color=GREEN_HOVER if primary else RAISED)
        if tip:
            Tooltip(button, tip)
        return button

    def _build(self):
        self.full = ctk.CTkFrame(self, fg_color="transparent")
        self.full.pack(fill="both", expand=True)
        full = self.full
        full.grid_columnconfigure(0, weight=1)
        full.grid_rowconfigure(3, weight=1)
        head = ctk.CTkFrame(full, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        ctk.CTkLabel(head, text="Shorts", font=ctk.CTkFont(size=17, weight="bold")).pack(side="left")
        self.totals = ctk.CTkLabel(head, text="", text_color=MUTED)
        self.totals.pack(side="right")

        self.banner = ctk.CTkFrame(full, fg_color="#1d2c40")
        self.banner.grid_columnconfigure(0, weight=1)
        self.banner_rows = []  # (texto, botón) de cada línea.

        self._build_progress(full)
        self._build_form(full)
        self._build_list(full)
        foot = ctk.CTkFrame(full, fg_color="transparent")
        foot.grid(row=5, column=0, sticky="ew", padx=16, pady=(8, 12))
        self._button(foot, "Listo", self.s.close, 76).pack(side="right")
        self.export_button = self._button(foot, "Exportar a Premiere", self._export, 190, primary=True, tip=(
            "Guarda en Exports/Shorts una secuencia y sus subtítulos por cada short que no hayas descartado."))
        self.export_button.pack(side="right", padx=8)
        self.shape = ctk.CTkSegmentedButton(foot, values=[WHOLE, VERTICAL], height=28,
                                            command=lambda text: self._act(self.s.choose_vertical, text == VERTICAL))
        self.shape.pack(side="right", padx=(0, 6))
        ctk.CTkLabel(foot, text="Formato", text_color=MUTED).pack(side="right", padx=(0, 8))
        Tooltip(self.shape, "Vertical amplía cada cámara hasta llenar la pantalla del móvil. En Premiere puedes recolocarla.")
        self.again = self._button(foot, "Buscar otra vez…", self._toggle_form, 140)
        self.again.pack(side="left")
        self.message = ctk.CTkLabel(full, text="", text_color=MUTED, anchor="w", justify="left", wraplength=780, height=20)
        self._build_bar()

    def _build_progress(self, parent):
        self.running = ctk.CTkFrame(parent, fg_color=CARD)
        self.running.grid_columnconfigure(0, weight=1)
        steps = ctk.CTkFrame(self.running, fg_color="transparent")
        steps.grid(row=0, column=0, sticky="w", padx=11, pady=(8, 0))
        self.steps = []
        for name in STEPS:
            label = ctk.CTkLabel(steps, text=name, text_color=FAINT, height=20)
            label.pack(side="left", padx=(0, 16))
            self.steps.append(label)
        self.doing = ctk.CTkLabel(self.running, text="", text_color=MUTED, anchor="w", height=20)
        self.doing.grid(row=1, column=0, sticky="ew", padx=11, pady=(0, 8))
        self.stop = self._button(self.running, "Cancelar", lambda: self._once(self.s.cancel), 96)
        self.stop.grid(row=0, column=1, rowspan=2, padx=10)

    def _build_form(self, parent):
        self.form = form = ctk.CTkFrame(parent, fg_color=PANEL)

        def line(pady=4):
            row = ctk.CTkFrame(form, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=pady)
            return row

        def label(row, text, **pack):
            widget = ctk.CTkLabel(row, text=text, text_color=MUTED)
            widget.pack(**{"side": "left", "padx": (0, 8), **pack})
            return widget

        def menu(row, width, command):
            widget = ctk.CTkOptionMenu(row, values=[""], width=width, command=command, dynamic_resizing=False,
                                       fg_color=BUTTON, button_color=RAISED)
            widget.pack(side="left", padx=(0, 16))
            return widget

        self.intro = ctk.CTkLabel(form, text="", text_color=TEXT, anchor="w", justify="left", wraplength=850)
        self.intro.pack(fill="x", padx=16, pady=(12, 4))
        row = self.engine = line()
        label(row, "Buscar con")
        self.agents = ctk.CTkSegmentedButton(
            row, values=list(ai_agents.NAMES.values()), height=28,
            command=lambda name: self._pick_agent(next(k for k, v in ai_agents.NAMES.items() if v == name)))
        self.agents.pack(side="left", padx=(0, 16))
        label(row, "Modelo")
        self.model = menu(row, 220, lambda model: self._act(self._pick_model, model))
        label(row, "Razonamiento")
        self.effort = menu(row, 120, lambda effort: self._act(self.s.choose, effort=effort))
        self.account = line(0)
        self.account_text = ctk.CTkLabel(self.account, text="", text_color=MUTED, anchor="w", justify="left", wraplength=640)
        self.account_text.pack(side="left")
        self.access = self._button(self.account, "", self._access, 170)
        row = line()
        self.fields = {}

        def number(key):
            entry = self.fields[key] = ctk.CTkEntry(row, width=48, justify="center")
            entry.pack(side="left", padx=(0, 8))

        label(row, "Cuántos")
        number("minimum")
        label(row, "a")
        number("maximum")
        label(row, "Duración", padx=(20, 8))
        number("min_seconds")
        label(row, "a")
        number("max_seconds")
        label(row, "segundos")
        ctk.CTkLabel(form, text="Qué buscas (opcional)", text_color=MUTED, anchor="w").pack(fill="x", padx=16, pady=(6, 0))
        self.wish = ctk.CTkTextbox(form, height=74, wrap="word", fg_color=CARD)
        self.wish.pack(fill="x", padx=16, pady=(2, 6))
        row = line((4, 12))
        self.privacy = ctk.CTkLabel(row, text="", text_color=MUTED, anchor="w", justify="left", wraplength=680)
        self.privacy.pack(side="left")
        self.search = self._button(row, "Buscar shorts", self._search, 150, primary=True)
        self.search.pack(side="right")

    def _build_list(self, parent):
        self.list = ctk.CTkFrame(parent, fg_color="transparent")
        self.list.grid_columnconfigure(0, weight=11, uniform="lista")
        self.list.grid_columnconfigure(1, weight=8, uniform="lista")
        self.list.grid_rowconfigure(0, weight=1)
        self.scroll = ctk.CTkScrollableFrame(self.list, fg_color=PANEL)
        self.scroll.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.scroll.grid_columnconfigure(0, weight=1)
        card = ctk.CTkFrame(self.list, fg_color=PANEL)
        card.grid(row=0, column=1, sticky="nsew")
        self.heading = ctk.CTkLabel(card, text="", anchor="w", justify="left", wraplength=330,
                                    font=ctk.CTkFont(size=15, weight="bold"))
        self.heading.pack(fill="x", padx=14, pady=(12, 0))
        self.facts = ctk.CTkLabel(card, text="", text_color=MUTED, anchor="w", justify="left", wraplength=330)
        self.facts.pack(fill="x", padx=14)
        buttons = ctk.CTkFrame(card, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", padx=12, pady=12)
        self.see = self._button(buttons, "Ver en el timeline", lambda: self._show(self.selected), 140,
                                tip="Abre el short en el timeline para verlo y ajustarlo. Doble clic en la lista hace lo mismo.")
        self.see.pack(side="left")
        self.discard = self._button(buttons, "Descartar", lambda: self._click("disabled"), 90)
        self.discard.pack(side="right")
        self.accept = self._button(buttons, "Aceptar", lambda: self._click("accepted"), 90, primary=True)
        self.accept.pack(side="right", padx=6)
        self.detail = ctk.CTkTextbox(card, wrap="word", fg_color=PANEL, state="disabled", font=ctk.CTkFont(size=13))
        self.detail.pack(fill="both", expand=True, padx=8, pady=(4, 0))
        for tag, color in (("name", MUTED), ("text", TEXT), ("warning", WARNING)):
            self.detail.tag_config(tag, foreground=color)

    def _build_bar(self):
        """Lo que queda a la vista mientras un short está en el timeline."""
        self._bar_parts = "", "", ""
        self.bar = ctk.CTkFrame(self, fg_color="transparent")
        row = ctk.CTkFrame(self.bar, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=(10, 0))
        self.before = self._button(row, "‹", lambda: self._act(self.s.previous), 34, tip="Short anterior")
        self.before.pack(side="left")
        self.place = ctk.CTkLabel(row, text="", text_color=MUTED, width=70)
        self.place.pack(side="left", padx=4)
        self.after_ = self._button(row, "›", lambda: self._act(self.s.next), 34, tip="Short siguiente")
        self.after_.pack(side="left")
        self._button(row, "Volver", lambda: self._act(self.s.leave), 80,
                     tip="Cierra el short y deja el timeline donde estaba.").pack(side="right")
        self._button(row, "Lista", self._expand, 64, tip="Enseña todos los shorts sin cerrar este.").pack(side="right", padx=6)
        self.bar_discard = self._button(row, "Descartar", lambda: self._decide("disabled"), 90)
        self.bar_discard.pack(side="right")
        self.bar_accept = self._button(row, "Aceptar", lambda: self._decide("accepted"), 90, primary=True)
        self.bar_accept.pack(side="right", padx=6)
        self.bar_update = self._button(row, "Actualizar", lambda: self._act(self.s.update), 90,
                                       tip="Pasa los shorts a los cortes de ahora.")
        self.bar_title = ctk.CTkLabel(row, text="", anchor="w", width=1, font=ctk.CTkFont(size=13, weight="bold"))
        self.bar_title.pack(side="left", fill="x", expand=True, padx=10)
        self.bar.bind("<Configure>", lambda _e: self._fit_bar())
        self.bar_text = ctk.CTkLabel(self.bar, text="", text_color=MUTED, anchor="w", width=1, height=20)
        self.bar_text.pack(fill="x", padx=14, pady=(4, 8))

    def _keys(self):
        aqua = self.tk.call("tk", "windowingsystem") == "aqua"
        for sequence, run in (("<Escape>", self._escape), ("<Up>", lambda: self._move(-1)), ("<Down>", lambda: self._move(1)),
                              ("<Return>", lambda: self._show(self.selected)), ("e", lambda: self._decide("accepted")),
                              ("x", lambda: self._decide("disabled")),
                              ("<space>", lambda: self.s.w.editor.ejecutar("transport.play_pause"))):
            self.bind(sequence, lambda event, act=run: self._key(event, act))
        for key in ("z", "Z"):
            self.bind(f"<{'Command' if aqua else 'Control'}-{key}>",
                      lambda event: self._key(event, lambda: self._undo(bool(event.state & 1))))
        for key in ("<Command-w>", "<Command-W>") if aqua else ("<Control-w>",):  # También mientras se escribe.
            self.bind(key, lambda _e: self.s.close())

    def _key(self, event, act):
        """Mientras se escribe, las teclas son del texto, y Esc solo sale de él."""
        focus = self.focus_get()
        if isinstance(focus, (Text, Entry)) and str(focus.cget("state")) != "disabled":
            if event.keysym != "Escape":
                return None
            act = self.focus_set
        act()
        return "break"

    def _undo(self, redo):
        worker = self.s.w.worker
        if worker and worker.is_alive():
            self.say("Podrás deshacer cuando termine la operación en curso.", warning=True)
        else:
            self.s.w.layers.undo(redo=redo)

    def destroy(self):
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        super().destroy()

    def _tick(self):
        """El reloj de la búsqueda, y lo que otra ventana pudo cambiar en el timeline."""
        self._timer = self.after(500, self._tick)
        if self.s.job:
            self._show_progress()
        if self._watch() != self._seen:
            self.refresh()

    def _watch(self):
        return self.s.opened, self.s.stale, self.s.draft, self.s.resumable

    # ---- acciones ----
    def say(self, text, warning=False):
        label = self.bar_text if self._compact else self.message
        label.configure(text=text, text_color=WARNING if warning else MUTED)
        if not self._compact:
            self._place(self.message, bool(text), row=4, column=0, sticky="ew", padx=16, pady=(8, 0))

    def _once(self, action):
        """Continuar y Cancelar ocupan el mismo sitio. El segundo clic de un doble clic no es para el otro."""
        if time.monotonic() - self._clicked > DOUBLE_CLICK:
            self._act(action)
            self._clicked = time.monotonic()

    def _act(self, action, *args, **kwargs):
        """Un botón llama a su método y enseña por qué no se pudo."""
        self.say("")
        try:
            return action(*args, **kwargs) or True
        except (OSError, ValueError) as error:
            self.refresh()
            self.say(explain(error), warning=True)
            return False

    def _pick_agent(self, agent):
        if self._act(self.s.choose, agent=agent) and not self.s.catalog():
            self.s.connect()

    def _pick_model(self, model):
        levels = self.s.catalog().get(model)
        if levels:
            effort = self.s.choice["effort"]
            self.s.choose(model=model, effort=effort if effort in levels else levels[0])

    def _access(self):
        if self.s.sign_in:
            self.s.cancel_sign_in()
        else:
            self.s.connect(sign_in=self.s.choice["agent"] in self.s.signed_out)

    def _read(self):
        try:
            limits = {key: int(entry.get().strip()) for key, entry in self.fields.items()}
        except ValueError:
            raise ValueError("Escribe la cantidad y la duración con números enteros.") from None
        return shorts.check_limits(limits), self.wish.get("1.0", "end-1c").strip()

    def _apply_draft(self):
        """Los shorts salen de los cortes aplicados. Con un borrador pendiente decide la persona. False es no seguir."""
        if not self.s.draft:
            return True
        answer = messagebox.askyesnocancel(
            "Hay cortes sin aplicar", "Hay un borrador de cortes sin aplicar y los shorts se buscan en el episodio ya "
            "cortado.\n\nSí: aplicar el borrador y buscar.\nNo: buscar con los cortes que ya están aplicados.", parent=self)
        if answer:
            if self.s.w.codex.review.accept():
                return True
            self.say("El borrador sigue sin aplicar. Revísalo en la ventana de IA.", warning=True)
            return False
        return answer is not None

    def _search(self):
        def run():
            limits, wish = self._read()
            self.s._idle()
            if self._apply_draft():
                self.s.request(limits=limits, instruction=wish, again=bool(self.s.document and self.s.document["shorts"]))
                self.form_open = False
                self.refresh()

        self._act(run)

    def _toggle_form(self):
        self.form_open = not self.form_open
        self.say("")
        self.refresh()

    def _export(self):
        if self.s.stale:
            if not messagebox.askyesno(
                    "El episodio cambió", "El episodio cambió desde que se buscaron los shorts. ¿Actualizarlos y exportar?\n\n"
                    "Los que cambien quedarán avisados en la lista.", parent=self):
                return
            if not self._act(self.s.update):
                return
        self._act(self.s.export)

    def _pick(self, short_id):
        self.selected = short_id
        self.focus_set()  # Las teclas pasan a la lista.
        self.refresh()
        self._reveal()

    def _reveal(self):
        """Trae a la vista la fila elegida. Con la ventana baja no caben todas."""
        row = next((row for row in self.rows if row.short_id == self.selected), None)
        if row:
            canvas = self.scroll._parent_canvas
            step, top = int(canvas.cget("yscrollincrement")), row.winfo_y() - canvas.canvasy(0)
            below = top + row.winfo_height() - canvas.winfo_height()
            if away := min(top, 0) or max(below, 0):
                canvas.yview_scroll(math.floor(away / step) if away < 0 else math.ceil(away / step), "units")

    def _move(self, delta):
        rows = [row.short_id for row in self.rows]
        if self._compact:
            self._act(self.s.next if delta > 0 else self.s.previous)
        elif rows:
            at = rows.index(self.selected) if self.selected in rows else -1
            self._pick(rows[max(0, min(len(rows) - 1, at + delta))])

    def _click(self, state):
        """El segundo clic de un doble clic no decide el short siguiente ni quita lo que decidió el primero."""
        last, at = self._decided
        if state != last or time.monotonic() - at > DOUBLE_CLICK:
            self._decide(state)

    def _decide(self, state):
        """Repetir la misma decisión la quita. En la lista, decidir pasa al siguiente por decidir."""
        row = self._current()
        if not row:
            return
        undo = row["state"] == state
        done = self._act(self.s.set_state, row["short_id"], "proposed" if undo else state)
        if done:
            self._decided = state, time.monotonic()
        if undo or not done or self.s.opened:
            return
        ids = [s["short_id"] for s in self.s.document["shorts"]]
        at = ids.index(row["short_id"])
        waiting = {s["short_id"] for s in self.s.document["shorts"] if s["state"] == "proposed"}
        if following := next((i for i in ids[at + 1:] + ids[:at] if i in waiting), None):
            self._pick(following)

    def _show(self, short_id):
        if short_id:
            self.listing = False
            if self._act(self.s.show, short_id):
                self.s.w.editor.tl.focus_set()

    def _expand(self):
        self.listing = True
        self.refresh()

    def _escape(self):
        if self._compact:
            self._act(self.s.leave)
        elif self.form_open:
            self._toggle_form()
        else:
            self.s.close()

    # ---- pintado ----
    def _fill(self):
        """Los campos del formulario se escriben una vez. Después son de la persona."""
        for key, entry in self.fields.items():
            entry.delete(0, "end")
            entry.insert(0, f"{self.s.limits[key]:g}")
        self.wish.delete("1.0", "end")
        self.wish.insert("1.0", self.s.instruction)
        self._filled = self._written()

    def _written(self):
        return [entry.get().strip() for entry in self.fields.values()], self.wish.get("1.0", "end-1c").strip()

    def keep(self):
        """Lo que la persona escribió sin llegar a buscar sigue ahí cuando vuelva a abrir. Un número que no vale, no."""
        written = self._written()
        if written == self._filled:
            return
        self.s.instruction = written[1]
        try:
            self.s.limits = self._read()[0]
        except ValueError:
            pass

    def _current(self):
        rows = (self.s.document or {}).get("shorts", ())
        wanted = self.s.opened if self._compact else self.selected
        return next((s for s in rows if s["short_id"] == wanted), None)

    def refresh(self):
        s = self.s
        self._seen = self._watch()
        document = s.document or {"shorts": []}
        rows = [dict(short, seconds=shorts.seconds(short, document["program"])) for short in document["shorts"]]
        if s.opened != self._opened:
            self._opened = s.opened
            self.selected = s.opened or self.selected
            self.listing = self.listing and bool(s.opened)
        if self.selected not in {row["short_id"] for row in rows}:
            self.selected = rows[0]["short_id"] if rows else None
        self._face(bool(s.opened) and not self.listing)
        if self._compact:
            self._draw_bar(rows)
            return
        count = {state: sum(row["state"] == state for row in rows) for state in shorts.STATES}
        self.totals.configure(text="  ·  ".join(filter(None, (
            count["proposed"] and _many(count["proposed"], "por decidir", "por decidir"),
            count["accepted"] and _many(count["accepted"], "aceptado", "aceptados"),
            count["disabled"] and _many(count["disabled"], "descartado", "descartados")))))
        searching = bool(s.job and s.job["label"] == SEARCH)
        form = not searching and (self.form_open or not rows)
        self._draw_banner()
        self._place(self.running, bool(s.job), row=2, column=0, sticky="ew", padx=14, pady=(0, 6))
        self._place(self.form, form, row=3, column=0, sticky="new", padx=14)
        self._place(self.list, bool(rows) and not form, row=3, column=0, sticky="nsew", padx=14)
        if s.job:
            self._show_progress()
        if form:
            self._draw_form(rows)
        elif rows:
            self._draw_list(rows)
        self.shape.set(VERTICAL if s.vertical else WHOLE)
        self.again.configure(text="Volver a la lista" if self.form_open else "Buscar otra vez…",
                             state="normal" if rows and not s.job else "disabled")
        going = len(rows) - count["disabled"]
        self.export_button.configure(
            text=f"Exportar {_many(going, 'short', 'shorts')} a Premiere" if going else "Exportar a Premiere",
            state="normal" if going and not s.job else "disabled")

    @staticmethod
    def _place(widget, visible, **options):
        if bool(widget.winfo_manager()) != visible:
            widget.grid(**options) if visible else widget.grid_forget()

    def _face(self, compact):
        """La barra ocupa el sitio de la lista por arriba, para no tapar el timeline."""
        if compact == self._compact:
            return
        self._compact = compact
        shown, hidden = (self.bar, self.full) if compact else (self.full, self.bar)
        hidden.pack_forget()
        if compact:
            self._size = self.geometry()
            self.minsize(720, 84)
            self.geometry("900x84")
        else:
            x, y = self.geometry().split("+", 1)[1].split("+")
            self.geometry(self._size.split("+", 1)[0] + f"+{x}+{y}")
            self.minsize(820, 520)
        shown.pack(fill="both", expand=True)

    def _draw_bar(self, rows):
        self.say("")
        at = next(i for i, row in enumerate(rows) if row["short_id"] == self.s.opened)
        row = rows[at]
        self.place.configure(text=f"{at + 1} de {len(rows)}")
        self._bar_parts = f"{MARKS[row['state']][0]}  ", row["title"], f"  ·  {lasting(row['seconds'])}"
        stale = self.s.stale and not self.s.job
        if bool(self.bar_update.winfo_manager()) != stale:
            self.bar_update.pack(side="right", before=self.bar_title) if stale else self.bar_update.pack_forget()
        self._fit_bar()
        self.bar_accept.configure(text="Aceptado ✓" if row["state"] == "accepted" else "Aceptar")
        self.bar_discard.configure(text="Recuperar" if row["state"] == "disabled" else "Descartar")
        text = "Ajústalo como cualquier montaje. Se guarda solo en este short"
        text += ". Podrás deshacerlo cuando termine la operación en curso." if self.s.job else " y ⌘Z lo deshace."
        if stale:
            self.say("El episodio cambió. Pulsa Actualizar para usar sus cortes de ahora.", warning=True)
        else:
            self.say(row["notice"] or text, bool(row["notice"]))

    def _fit_bar(self):
        head, title, tail = self._bar_parts
        font = self.bar_title.cget("font")
        room = self._reverse_window_scaling(self.bar.winfo_width()) - 546 - font.measure(head + tail)  # Los botones.
        room -= 96 if self.bar_update.winfo_manager() else 0
        text = head + shorten(title, font, room) + tail
        if text != self.bar_title.cget("text"):
            self.bar_title.configure(text=text)

    def _draw_banner(self):
        rows = notices(self.s)
        while len(self.banner_rows) < len(rows):
            label = ctk.CTkLabel(self.banner, text="", text_color=TEXT, anchor="w", justify="left", wraplength=620)
            self.banner_rows.append((label, self._button(self.banner, "", None, 110)))
        for n, (label, button) in enumerate(self.banner_rows):
            text, action = rows[n] if n < len(rows) else ("", None)
            self._place(label, bool(text), row=n, column=0, sticky="ew", padx=11, pady=7)
            self._place(button, bool(action), row=n, column=1, padx=8, pady=7)
            label.configure(text=text)
            if action:
                button.configure(text=action[0], command=lambda run=action[1]: self._once(run))
        self._place(self.banner, bool(rows), row=1, column=0, sticky="ew", padx=14, pady=(0, 6))

    def _show_progress(self):
        s = self.s
        progress, cancelling = s.progress, s.w.cancel.is_set()
        for n, label in enumerate(self.steps, 1):
            label.configure(text_color=SUCCESS if n < progress["step"] else TEXT if n == progress["step"] else FAINT)
        spent = int(time.monotonic() - s.job["started"])
        text = "Cancelando. Lo ya respondido se conserva." if cancelling else progress["text"]
        self.doing.configure(text=f"{spent // 60}:{spent % 60:02d}  ·  {text}")
        self.stop.configure(state="disabled" if cancelling else "normal", text="Cancelando…" if cancelling else "Cancelar")

    def _draw_form(self, rows):
        s = self.s
        agent, name = s.choice["agent"], ai_agents.NAMES[s.choice["agent"]]
        catalog, problem = s.catalog(), s.problem()
        self.intro.configure(text=(
            "Otra búsqueda conserva los aceptados, los ajustados y los descartados. Los que están por decidir se reemplazan y "
            "⌘Z los recupera." if rows else
            "Busca en el episodio con sus cortes aplicados los momentos que se entienden solos y enganchan.")
            + (" Hay un borrador de cortes sin aplicar." if s.draft else ""))
        self.agents.set(name)
        exact = director.resolve_choice(catalog, s.choice)["model"] if catalog else s.choice["model"]
        self.model.configure(values=list(catalog) or [exact or "Cargando…"])
        self.model.set(exact or "Cargando…")
        self.effort.configure(values=catalog.get(exact) or [s.choice["effort"] or "Auto"])
        self.effort.set(s.choice["effort"] or "Auto")
        out = agent in s.signed_out
        text = ("Aprueba el acceso en el navegador y vuelve aquí." if s.sign_in else
                f"Conectando con {ai_agents.ACCOUNTS[agent]}…" if agent in s.connecting else
                problem or ("" if catalog else "Sin conexión con la cuenta."))
        self.account_text.configure(text=text, text_color=WARNING if problem and not out else MUTED)
        action = ("Cancelar" if s.sign_in else f"Iniciar sesión en {ai_agents.ACCOUNTS[agent]}" if out else
                  "" if catalog or agent in s.connecting else "Reconectar")
        self.access.configure(text=action)
        if bool(self.access.winfo_manager()) != bool(action):
            self.access.pack(side="right") if action else self.access.pack_forget()
        self.account.pack_forget()
        if text:
            self.account.pack(fill="x", padx=16, after=self.engine)
        self.privacy.configure(text=f"El texto del episodio cortado se envía a tu cuenta de {ai_agents.ACCOUNTS[agent]}. "
                                    "El audio y el video no salen de este Mac.")
        self.search.configure(state="normal" if catalog and not problem and not s.job else "disabled")

    def _draw_list(self, rows):
        while len(self.rows) > len(rows):
            self.rows.pop().destroy()
        while len(self.rows) < len(rows):
            row = Row(self.scroll, self._pick, self._show)
            row.grid(row=len(self.rows), column=0, sticky="ew", pady=1)
            self.rows.append(row)
        for widget, row in zip(self.rows, rows):
            widget.show(row, row["short_id"] == self.selected, row["short_id"] == self.s.opened)
        self._draw_detail(next(row for row in rows if row["short_id"] == self.selected))

    def _draw_detail(self, row):
        pieces = shorts.resolve(row, self.s.document["program"])
        self.heading.configure(text=row["title"])
        self.facts.configure(text="  ·  ".join(filter(None, (
            TONES[row["tone"]][0], lasting(row["seconds"]), "sin leer" if shorts.unread(row) else f"nota {row['score']}",
            _many(len(pieces), "tramo", "tramos"), "ajustado por ti" if row["edited"] else ""))))
        parts = [("Aviso", row["notice"], "warning"), ("Por qué", row["reason"], "text"),
                 ("Gancho", f"«{row['hook']}»" if row["hook"] else "", "text"), ("Crítica", row["critique"], "text"),
                 ("Orden", row["reorder_reason"], "text"),
                 ("Tramos", "\n".join(f"{clock(a)} – {clock(b)}   {role}" for a, b, role in pieces), "text")]
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        for name, text, tag in parts:
            if text:
                self.detail.insert("end", name + "\n", "name")
                self.detail.insert("end", text + "\n\n", tag)
        self.detail.configure(state="disabled")
        self.see.configure(state="normal" if pieces else "disabled")
        self.accept.configure(text="Aceptado ✓" if row["state"] == "accepted" else "Aceptar")
        self.discard.configure(text="Recuperar" if row["state"] == "disabled" else "Descartar")
