"""El agente que lleva el episodio entero: sus turnos, sus órdenes, su franja y la ventana «Agente».

`Director` vive en el hilo de Tk. Guarda el encargo antes de actuar, abre los turnos, atiende lo que pide el agente
y mira cada medio segundo qué ha terminado. Qué toca hacer lo decide `agent_run.step` y qué hace cada herramienta,
`agent_tools.Tools`. Solo `call` y `wait` corren en otros hilos: los del servidor.
"""

from __future__ import annotations

import gc
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import Future, InvalidStateError
from contextlib import suppress
from pathlib import Path
from tkinter import Entry, Text, filedialog, messagebox
from typing import NamedTuple

import customtkinter as ctk

import agent_run
import agent_session
import ai_agents
import app_paths
import dialogs
import editorial_shorts as shorts
import episode_flow
import hardware
import mcp_bridge
import mcp_server
import media_sequence as seq
import premiere_json
import shorts_director
from agent_process import LoginRequired
from agent_tools import STOPS, Refused, Tools, plain
from codex_ui import DOUBLE_CLICK
from editorial_io import explain, format_time, make_folder, parse_time, read_json, track_id
from episode_flow_ui import DOING, NOTICE, SETTLE, count
from inspector.components import button, check, enabled, grid_when, heading, menu, note
from inspector.theme import ACCENT, ACCENT_HOVER, BG, BORDER, MUTED, SUCCESS, SURFACE, TEXT, WARNING
from mcp_catalog import TOOLS, refusal
from toolbar_ui import Tooltip

TICK = 500  # ms
PATIENCE, LATE, QUICK = 25, 10, 10  # s: lo que se espera a que Tk atienda, a que acabe y a un trabajo corto.
HANDS = 10  # s que una orden espera a que la persona suelte el ratón o cierre una ventana.
ALONE = 15 * 60  # s sin órdenes ni trabajos hasta que puede dirigir otro agente externo.
MUTE = 30 * 60  # s sin señales de un trabajo antes de avisar.
FEW = 0.2  # Parte del tope de consultas a partir de la que se dice cuántas quedan.
WORKING = ("activo", "limite")
REQUEST = "Prepara el episodio completo, saca los shorts y expórtalo todo para Premiere"
PROGRAMS = {"claude": "Claude Code", "codex": "Codex"}
PHASES = {"preparar": "Preparación", "cortes": "Cortes", "pausas": "Pausas", "camaras": "Cámaras", "shorts": "Shorts",
          "exportar": "Exportación"}
JOBS = {  # Lo que se ve mientras trabaja. {ia} es quien contesta.
    "preparacion": "Preparando el episodio", "analisis": "{ia} lee el episodio", "propuesta": "{ia} propone los cortes",
    "correccion": "{ia} corrige los cortes", "rectificacion": "Rehaciendo la propuesta",
    "continuidad": "{ia} revisa la continuidad", "shorts": "{ia} busca los shorts", "exportacion": "Exportando",
    "salida": "Cerrando la fase",
}
NOTES = {  # Lo que se dice fuera de la app. Nunca lleva nada del episodio.
    "pregunta": "El agente necesita que decidas algo.", "pausado": "El agente se ha parado.",
    "terminado": "El agente ha terminado.", "externo": "Ya puedes volver a tu agente y escribir «continúa».",
    "mudo": "Un trabajo del agente lleva media hora sin dar señales.",
}
CONSULTS = ("codex_progress", "shorts:progress", "agent:reading")
SIGNALS = (*CONSULTS, "agent:progress", "step", "overall", "progress", "log")
TOUCHED = {"recortes": "los cortes", "voces": "las voces", "camaras": "las cámaras", "shorts": "los shorts"}
FILES = {"recortes": "trims", "voces": "voices", "camaras": "angles", "shorts": "shorts"}  # Su nombre en antes.json.
CLOSED = refusal("app_cerrada", "Transcriptor se ha cerrado.", "Termina tu turno.")
APP = mcp_server.Client("app", "app", "app", None)  # Quien cancela cuando lo pide la persona.


class Turn(NamedTuple):
    n: int
    key: str
    cancel: threading.Event
    thread: threading.Thread


class Seen(NamedTuple):
    """Lo que un agente que espera necesita saber sin pasar por Tk."""

    last: int = 0  # El último aviso que se puede dar.
    idle: bool = True  # No hay nada que esperar.
    jobs: frozenset = frozenset()


def notify(text):
    """Una notificación de macOS. Si no sale, la franja dice lo mismo."""
    if sys.platform != "darwin":
        return

    def work():
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["/usr/bin/osascript", "-e", f'display notification "{text}" with title "Transcriptor"'],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)

    threading.Thread(target=work, daemon=True, name="aviso").start()


def join(names):
    *rest, last = names
    return f"{', '.join(rest)} y {last}" if rest else last


def _reopened(phases):
    return [f"Se reabre{'n' * (len(phases) > 1)} {join(phases)}."] if phases else []


def _unexpected(error):
    return f"Error inesperado de la app ({type(error).__name__})."


class Director:
    def __init__(self, workspace):
        w = self.w = workspace
        self.doc = self.folder = None
        self.boot = uuid.uuid4().hex[:4]  # Distingue los trabajos de este arranque.
        self.milestones = []  # «Voz 1 transcrita», para `estado`. Solo informan.
        self.closed = False
        self.turn = None  # El último turno lanzado, aunque sea de otro proyecto.
        self.leader = None  # (cliente externo que dirige, cuándo dio su última orden)
        self.guided = set()  # Externos que ya tienen las instrucciones de este encargo.
        self.early = {}  # {externo que aún no dirige: lo que ha leído}
        self.checking = None  # Lo que espera a la cuenta: (señal, agente, qué hacer después).
        self.want = None  # Lo que hay que hacer cuando el episodio esté abierto: (agente, quién dirige, acceso, desde).
        self.trouble = ""  # Por qué no se pudo empezar.
        self.signing = None
        self._looked, self._spoke = set(), {}  # Cuentas ya preguntadas, y la última orden de cada turno.
        self._touches, self._called = [], set()
        self._known, self._before = (None, None), (None, None)  # Las palabras de ahora y las de antes del agente.
        self._told, self._points, self._rows, self._dirty = None, (None, None, []), [], False
        self._signal = self._muted = 0.0
        self._bell, self._seen, self._asked, self._waiting = threading.Condition(), Seen(), set(), 0
        self._awake = self._key = None
        self._undone = None  # El encargo que ya se deshizo.
        self._button = self.window = None
        self.server = mcp_server.Server(self.call)
        self.tools = Tools(w, self)
        w.layers.history.listener = self._touch
        w.listeners["agent"], w.listeners["*"] = self.event, self.observe
        dialogs.watch()
        self.strip = Strip(self, w.f)
        self._timer = w.f.after(TICK, self._beat)
        top = w.f.winfo_toplevel()
        top.bind("<FocusIn>", lambda event: event.widget is top and self._guard(self._publish), add=True)
        w.f.after(1, self._guard, self._publish)

    # ---- el encargo ----
    def load(self):
        """El encargo del proyecto que se abre. Nada sigue solo: gastaría sin que nadie lo pida."""
        project = self.w.projects.current
        if project is None:
            return
        self.folder = project.root / "AI" / "agente"
        try:
            self.doc = agent_run.load(self.folder)
        except ValueError as error:
            self.w._append_log(f"Agente · {error}")
        if self.doc:
            agent_session.sweep(self.doc["turn"])
            self.doc["turn"] = None
            if self.doc["status"] in WORKING:
                closing = self.doc["closing"]
                agent_run.pause(self.doc, "La app se cerró.")
                self.doc["closing"] = closing  # «Exportar lo aplicado» sigue siendo lo que pidió la persona.
            self._told = self.doc["status"]
            self._guard(self.save)
        self.refresh()

    def reset(self):
        """Otro proyecto. El turno en marcha se corta y lo que falte queda anotado en el suyo."""
        self._hush()
        self.want = self.checking = None
        if self.doc:
            self._guard(self._person)
            self._drop_turn()
            self._guard(self.save)
        self._keep_awake(False)
        self.doc = self.folder = self.leader = self._told = self._undone = None
        self.trouble = ""
        self.milestones, self._touches = [], []
        self._called.clear()
        self.early.clear()
        self.refresh()

    def save(self):
        self._dirty = False
        agent_run.save(self.folder, self.doc)
        self._tell()

    def log(self, who, kind, data, phase=None):
        make_folder(self.folder)  # Con el proyecto movido o su disco desconectado falla, en vez de crear otro vacío.
        agent_run.log(self.folder, who, kind, phase or agent_run.phase(self.doc), data)

    @property
    def working(self):
        return bool(self.doc and self.doc["status"] in WORKING)

    @property
    def outsiders(self):
        """La persona permite agentes externos. El permiso es que exista el archivo."""
        return (app_paths.STATE_DIR / mcp_server.ACCESS).is_file()

    def directs(self, client):
        """Ese cliente es quien lleva el encargo. Solo él consume avisos y marca lecturas."""
        doc = self.doc
        if client.kind == "propio":
            return bool(doc and doc["turn"] and doc["turn"]["n"] == client.turn)
        return bool(doc and doc["driver"] == "externo" and self.leader and self.leader[0].id == client.id)

    def reads(self, client):
        """Dónde se apunta lo que lee. Lo de quien aún no dirige espera aparte y cuenta con su primera orden."""
        return self.doc["read"] if self.directs(client) else self.early.setdefault(client.id, {"programa": [], "shorts": {}})

    # ---- lo que decide la persona ----
    def start(self, order, agent, *, driver="propio", folder=None, sign_in=False):
        """Encarga el episodio. Con todo en regla consulta la cuenta y, si vale, crea el proyecto y empieza."""
        w = self.w
        if self.checking or self.want:
            raise ValueError("Espera a que termine de comprobarse tu cuenta.")
        if self.working:
            raise ValueError("El agente ya está trabajando. Páusalo antes de hacer otro encargo.")
        self._idle()
        text = order["text"].strip()
        if not text:
            raise ValueError("Escribe qué quieres que haga el agente.")
        files = [] if w.info else [str(Path(f).expanduser().resolve()) for f in order["files"]]
        if not w.info and not files:
            raise ValueError("Elige los micros y las cámaras del episodio.")
        if not all(Path(f).is_file() for f in files):
            raise ValueError("Falta uno de los archivos. Elígelos otra vez.")
        if w.projects.current is None and not folder:
            raise ValueError("Elige una carpeta vacía para el proyecto.")
        if driver == "externo" and not self.outsiders:
            raise ValueError("Activa «Permitir agentes externos» para que lo dirija otro agente.")
        episode_flow.options({"pace": order["pace"], "target_seconds": order["target_seconds"]})
        wanted = order["shorts"] and {**shorts.check_limits({k: order["shorts"][k] for k in shorts.LIMITS}),
                                      "vertical": bool(order["shorts"]["vertical"])}
        order = {"text": text, "files": files, "pace": order["pace"], "target_seconds": order["target_seconds"],
                 "shorts": wanted or None}
        self._check(agent, lambda exact: self._begin(order, exact, driver, folder), sign_in)

    def _idle(self):
        if not self._free() or self.w.sources.loading:
            raise ValueError("Espera a que termine la operación actual.")
        if self.doc and any(job and job["boot"] == self.boot for job in self.doc["jobs"].values()):
            raise ValueError("Espera a que acabe el trabajo del encargo anterior, o cancélalo.")

    def _begin(self, order, agent, driver, folder):
        w = self.w
        self._idle()  # Comprobar la cuenta tarda, y mientras tanto pudo empezar otra cosa.
        if w.projects.current is None:
            w.projects.create(folder)
        self.folder = w.projects.current.root / "AI" / "agente"
        agent_run.archive(self.folder)
        make_folder(self.folder)
        self.doc, self.leader, self.milestones = agent_run.new(order, agent, driver), None, []
        self._undone, self._told = None, "activo"
        self._touches.clear()
        self._called.clear()  # Sus trabajos vuelven a empezar por t-01.
        self.early.clear()
        self.guided.clear()  # El mismo programa puede llevarlo en otra conversación.
        self.save()
        if driver == "externo":
            notify(NOTES["externo"])
        if self.window:
            self.window.page = None  # Del formulario a cómo va.
        self.refresh()

    def pause(self, why=""):
        """Termina el turno y deja acabar el trabajo en marcha."""
        self._hang_up()
        if self.doc and self.doc["status"] in (*WORKING, "pregunta"):
            self._pause(why or "Pausaste el encargo.")
            self.save()
        self.refresh()

    def _pause(self, why):
        """Lo ha parado la persona, así que no hace falta avisarla."""
        agent_run.pause(self.doc, why)
        self._told = self.doc["status"]
        self._hush()

    def resume(self, agent=None, *, driver=None, sign_in=False):
        """Continuar, quizá con otro agente o devolviendo el mando al de la app. Antes mira la cuenta y los archivos."""
        doc = self.doc
        if not doc or doc["status"] == "terminado":
            raise ValueError("No hay ningún encargo que continuar.")
        if not (self.checking or self.want):
            doc["seen"] = False
            self.want = dict(agent or doc["agent"]), driver, sign_in, time.monotonic()
            self._continue()
        self.refresh()

    def _continue(self):
        """El proyecto se abre antes que su transcripción. Hasta que esté no se sabe qué falta."""
        agent, driver, sign_in, since = self.want
        if not self._settled():
            if time.monotonic() - since > SETTLE and not self.w.flow.running:
                self.want = None
                self._fault("No se pudo abrir la transcripción. Pulsa «Procesar pistas» en Audio y vuelve a continuar.")
            return
        self.want = None
        if not self.w.info and not all(Path(f).is_file() for f in self.doc["order"]["files"]):
            self._fault("Falta uno de los archivos que elegiste. Conecta su disco y vuelve a continuar.")
            return

        def go(exact):
            self._guard(self._person)
            agent_run.resume(self.doc, agent=exact, driver=driver)
            self._undone = self.leader = None  # Tras Continuar manda el primer externo que dé una orden.
            self.guided.clear()
            if self.doc["driver"] == "externo":
                notify(NOTES["externo"])
            self._told = "activo"
            self.save()

        self._check(agent, go, sign_in)

    def answer(self, id):
        agent_run.answer(self.doc, id)
        self._told = self.doc["status"]
        self.save()
        self._call_back()
        if id != "camaras":
            self.log("persona", "pregunta", {"answer": id})
        self.refresh()

    def call_off(self):
        """El botón «Cancelar trabajo». También pausa: si no, el agente lo pediría otra vez."""
        self._pause("Cancelaste el trabajo.")
        self._call_off()
        self.save()
        self.refresh()

    def _call_off(self):
        for job in list(self.doc["jobs"].values()):
            if job and job["boot"] == self.boot:
                self._called.add(job["id"])
                with suppress(Refused, ValueError):  # Puede haber acabado ya.
                    self.tools.run(APP, "cancelar_trabajo", {"id": job["id"]})

    def undo_all(self):
        """Deja los documentos como estaban antes de la primera orden del agente, menos los que tocó la persona."""
        if why := self.stuck:
            raise ValueError(why)
        self._person()
        touched = [name for name in TOUCHED if name in self.doc["person"]]
        docs = [name for name in self._saved()["docs"] if name not in {FILES[key] for key in touched}]
        rest = ("Podrás deshacerlo con ⌘Z. La transcripción y lo exportado no se borran.")
        parent = self.w.f.winfo_toplevel()
        if touched:
            from project_ui import Question

            names = join([TOUCHED[name] for name in touched])
            sure = Question(parent, "Deshacer lo del agente", "También has hecho cambios tú",
                            f"Durante el encargo cambiaste {names}. Eso se queda como está, con lo que hiciera ahí el "
                            f"agente. {rest}", [("Deshacer solo lo que no tocaste", True)]).ask()
        else:
            sure = messagebox.askokcancel("Deshacer lo del agente", "El episodio vuelve a como estaba antes del encargo. "
                                          + rest, parent=parent)
        if not sure:
            return
        self.tools.restore(docs)
        self._touches.clear()  # Lo escribió la app, no la persona.
        self._undone = self.doc["id"]
        opened = []
        if self.doc["status"] != "terminado":
            opened = self._reopen(person=True)
            self._notice("persona", "terminado", " ".join(["La persona ha deshecho lo que hiciste.", *_reopened(opened)]),
                         "estado")
        self.save()
        self.log("persona", "cambio", {"docs": docs, "undone": True, "reopened": opened})
        self.w.editor.status("Deshecho lo del agente. ⌘Z lo recupera.")
        self.refresh()

    @property
    def stuck(self):
        """Por qué no se puede deshacer lo del agente, o vacío."""
        if not self.doc or self.working or self.doc["status"] == "pregunta":
            return "Pausa el encargo antes de deshacerlo."
        if self._undone == self.doc["id"]:
            return "Ya está deshecho."
        before = self._saved()
        if not before:
            return "El agente no cambió nada."
        if not self._free() or not self.w.codex.ready():
            return "Espera a que termine la operación actual."
        now = self._media_now()
        if (before["session"], before["words"]) != (now["session"], now["words"]):
            return "El episodio ya no es el mismo: se abrió otra versión o cambió la transcripción."
        return ""

    def _saved(self):
        """La sesión, las palabras y los documentos de `antes.json`, o None. Se mira a menudo y solo se lee si cambia."""
        path = self.folder / "antes.json"
        try:
            stamp = path, path.stat().st_mtime_ns
            if self._before[0] != stamp:
                found = read_json(path)
                self._before = stamp, {"session": found["session"], "words": found["words"], "docs": list(found["docs"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return self._before[1]

    def leave(self, then):
        """Otro proyecto: para el encargo, cancela su trabajo y llama a `then` cuando la app queda libre."""
        self._pause("Se paró al cambiar de proyecto.")
        self._call_off()
        self.save()
        if self.w.flow.running:
            self.w.flow.cancel()
        self._leave(then, time.monotonic() + SETTLE)

    def _leave(self, then, end):
        if self.closed or not self.doc:  # La persona ya abrió otro mientras tanto.
            return
        free = self._free()
        for slot in ("prep", "main"):
            self._guard(self._finish, slot, free)
        if free and (not any(self.doc["jobs"].values()) or time.monotonic() > end):
            then()
        else:
            self.w.f.after(50, self._leave, then, end)

    def hide(self):
        """Quita la franja. No borra nada y «Agente» la vuelve a enseñar."""
        self.doc["seen"] = True
        self.save()
        self.refresh()

    # ---- la cuenta ----
    def _check(self, agent, done, sign_in=False):
        """Mira en un hilo si la cuenta ofrece ese modelo. No gasta uso, pero lanza un programa y puede tardar."""
        name, token, self.trouble = agent["agent"], object(), ""
        self.checking = token, agent, done
        cancel = self.signing = threading.Event() if sign_in else None
        known = None if sign_in else self.w.codex.catalogs.get(name)

        def work():
            transport = ai_agents.TRANSPORTS[name]
            try:
                try:
                    catalog = known or transport.models()
                except LoginRequired:
                    if not cancel:
                        raise
                    transport.login(cancel)
                    catalog = transport.models()
                found = {"catalog": catalog}
            except Exception as error:
                found = {"error": explain(error), "signed_out": isinstance(error, LoginRequired)}
            self.w.events.put({"tipo": "agent:models", "token": token, "agent": name, **found})

        gc.collect()  # Los tipos de letra de Tk se liberan aquí y no en el trabajador.
        threading.Thread(target=work, daemon=True, name="agente-cuenta").start()
        self.refresh()

    def look(self, name):
        """Los modelos de una cuenta, para enseñarlos. {} mientras no se sepan."""
        studio = self.w.codex
        if (catalog := studio.catalogs.get(name)) or name in studio.signed_out or name in self._looked:
            return catalog or {}
        self._looked.add(name)

        def work():
            try:
                found = {"catalog": ai_agents.TRANSPORTS[name].models()}
            except Exception as error:  # El motivo se dice al empezar, que vuelve a preguntar.
                found = {"signed_out": isinstance(error, LoginRequired)}
            self.w.events.put({"tipo": "agent:models", "token": None, "agent": name, **found})

        gc.collect()
        threading.Thread(target=work, daemon=True, name="agente-modelos").start()
        return {}

    def _models(self, event):
        studio, name = self.w.codex, event["agent"]
        if event.get("catalog"):
            studio.catalogs[name] = event["catalog"]
            studio.signed_out.discard(name)
        elif event.get("signed_out"):
            studio.signed_out.add(name)
        if not self.checking or event["token"] is not self.checking[0]:
            return
        _, agent, done = self.checking
        self.checking = self.signing = None
        if "error" in event:
            self._fault(event["error"])
            return
        try:
            done(self._exact(event["catalog"], agent))
        except (OSError, ValueError) as error:
            self._fault(explain(error))
        self.refresh()

    @staticmethod
    def _exact(catalog, agent):
        """La elección con el nombre que usa la cuenta. Nunca cambia el modelo por otro."""
        if not agent["model"]:
            model, effort = episode_flow.choice(catalog, None, agent["effort"])
            return {**agent, "model": model, "effort": effort}
        exact = shorts_director.resolve_choice(catalog, agent)
        if exact["effort"] not in catalog.get(exact["model"], ()):
            raise ValueError(f"Tu cuenta de {ai_agents.ACCOUNTS[agent['agent']]} no ofrece {agent['model']} con "
                             f"razonamiento {agent['effort']}. Elige otro modelo.")
        return exact

    def _hang_up(self):
        """Lo que conteste la cuenta a partir de ahora ya no cuenta."""
        if self.signing:
            self.signing.set()
        self.checking = self.want = self.signing = None

    def _fault(self, text):
        """No se pudo empezar o continuar. Lo que seguía solo o espera una respuesta se queda como estaba."""
        self.trouble = text
        if self.doc and self.doc["status"] == "pausado":
            self._pause(text)
            self._guard(self.save)
        elif self.doc:
            self.say(text)
        self.refresh()

    @property
    def signed_out(self):
        """El encargo está parado porque falta entrar en la cuenta."""
        doc = self.doc
        return bool(doc and doc["status"] == "pausado" and (
            doc["agent"]["agent"] in self.w.codex.signed_out
            or any(stop == "cuenta" and sign in doc["why"] for stop, sign in STOPS)))

    # ---- cada medio segundo ----
    def _beat(self):
        try:
            self._guard(self.tick)
        finally:
            self._timer = self.w.f.after(TICK, self._beat)

    def tick(self):
        """Mira cómo está todo y hace lo que toque. Nada espera a un evento: uno perdido solo lo retrasa."""
        doc = self.doc
        if doc:
            free = self._free()
            if free:
                self._person()
            if doc["status"] != "terminado":
                self._look(free)
            self._watch()
            if self._dirty:
                self.save()
        self._tell()
        self.refresh()

    def _look(self, free):
        doc, w = self.doc, self.w
        if w.codex.ready() and not w.flow.opening:
            self._media()
            self._cameras()
            self._heard()
        if self.leader and not mcp_bridge.alive(int(self.leader[0].id.removeprefix("p-"))):
            self.leader = None  # Cerraron el programa que dirigía: puede mandar el que se abra ahora.
        if self.leader and any(doc["jobs"].values()):  # Los 15 min se cuentan desde que acaba su trabajo.
            self.leader = self.leader[0], time.monotonic()
        for slot in ("prep", "main"):
            self._finish(slot, free)
        if self.want:
            self._continue()
        status = doc["status"]
        act = agent_run.step(doc, {"turn": self.turning, "outside": self._outside(free)}, time.time())
        if act or doc["status"] != status:
            self.save()
            if status == "limite":
                self._call_back()
        if act:
            {"turno": self._open, "salida": self.exit, "cerrar": self._wind_up, "pregunta": self._ask_person,
             "parar": lambda why: self._hush()}[act[0]](*act[1:])

    @property
    def turning(self):
        """Hay un turno vivo, también si es de otro encargo: dos a la vez usarían el mismo archivo de clave."""
        return bool(self.doc and self.doc["turn"] or self.turn and self.turn.thread.is_alive())

    def _free(self):
        w = self.w
        return not (w.timing.busy() or w.codex.busy or w.projects.pending or w.flow.running or w.flow.opening)

    def _settled(self):
        """La transcripción ya está abierta, o se sabe que no la hay."""
        w = self.w
        return not (w.sources.loading or w.projects.pending or w.flow.opening) and (
            w.codex.ready() or w._master_path() is None)

    def _outside(self, free):
        """Lo que tiene parado al agente y no es suyo."""
        if self._window_open():
            return "Espera a que cierres la ventana abierta"
        if free or any(self.doc["jobs"].values()):
            return ""
        mine = str(self.w._worker_label or "").startswith("export")
        return "Espera a que termine tu " + ("exportación" if mine and self.w.processing else "trabajo")

    def _window_open(self):
        return dialogs.showing() or bool(self.w.f.tk.call("grab", "current"))

    def _touching(self):
        """La persona está arrastrando algo, o contestando una ventana."""
        w, ed = self.w, self.w.editor
        lanes = ed.nav, w.layers, w.montage, w.timing, w.angles.lane, w.codex.review.lane
        return (self._window_open() or any((ed._drag_extra, ed._drag_marca, ed._drag_loop, w._drag_cut))
                or any(lane.drag for lane in lanes))

    def _media_now(self):
        master = self.w.voices.master
        if self._known[0] is not master:
            self._known = master, self.tools.media()
        return self._known[1]

    def _media(self):
        """De qué palabras habla el encargo. Si ya son otras, lo leído y aprobado no sirve."""
        doc = self.doc
        known, found = doc["media"], self._media_now()
        if found == known:
            return
        doc["media"], self._dirty = found, True
        if not known:
            return
        agent_run.forget(doc)
        self.early.clear()
        if found["session"] != known["session"] and not doc["jobs"]["prep"]:
            agent_run.pause(doc, "Se abrió otra versión del episodio.")
            self._hush()

    def _cameras(self):
        """Si falta que la persona diga quién sale en cada cámara, y si acaba de decirlo."""
        doc, flow = self.doc, self.w.flow
        waiting = bool(flow.question)
        asked = (doc["question"] or {}).get("kind") == "camaras"
        if (asked or doc["waiting"]) and not waiting and (flow.assigned or not self.w.angles.available):
            agent_run.answer(doc, "camaras")
            self._told, self._dirty = doc["status"], True
        elif asked and not waiting:  # Era sobre otras voces: el agente vuelve a mirarlas.
            doc.update(status="activo", question=None)
            self._told, self._dirty = "activo", True
        if asked and not waiting:
            self._call_back()
        if doc["waiting"] != waiting:
            doc["waiting"], self._dirty = waiting, True

    def _heard(self):
        """Whisper ha terminado y su texto ya está abierto, aunque la preparación siga."""
        doc, flow = self.doc, self.w.flow.doc
        job = doc["jobs"]["prep"]
        if (job and job["boot"] == self.boot and flow and not job["before"].get("transcript", True)
                and flow["run"] == job["before"].get("run") and flow["steps"]["transcript"]["state"] == "done"
                and not any(row["job"] == job["id"] for row in doc["notices"])):
            self._notice("transcripcion", "terminado", "La transcripción ya se puede leer", "leer_guion", job["id"])

    def _notice(self, kind, result, text, read, job=None):
        agent_run.notice(self.doc, kind, result, text, read, job)
        self.log("app", "aviso", {"kind": kind, "result": result, "text": text})
        self._dirty = True

    # ---- trabajos ----
    def launch(self, kind, digest, before, go, *, slot="main", round=None, quick=False, by="orquestador"):
        """Anota el trabajo, lo guarda y lo lanza con `go(id)`, que puede devolver más datos para reconocerlo."""
        doc = self.doc
        name = agent_run.start_job(doc, slot, kind, digest, self.boot, before, round=round, quick=quick, by=by)
        if kind == "preparacion":
            self.milestones = []
        try:
            self.save()
            more = go(name)
        except BaseException:
            agent_run.drop_job(doc, slot)
            with suppress(OSError):
                self.save()
            raise
        self._signal, self._muted = time.monotonic(), 0.0
        if more:
            doc["jobs"][slot]["before"].update(more)
        self.save()
        return name

    def _finish(self, slot, free):
        """Cierra el trabajo si ha terminado y la app puede con el siguiente. El análisis no la ocupa."""
        doc = self.doc
        job, closing = doc["jobs"][slot], doc["closing"]
        if not job or not (free or job["kind"] == "analisis"):
            return
        try:
            if job["boot"] == self.boot:
                end = self.tools.finished(job)
            else:
                end = self.tools.recover(job) if self._settled() else None
                doc["closing"] = closing  # Lo cortó el cierre de la app: no es un fallo de la exportación.
        except Exception as error:  # Sin un final, ese trabajo ocuparía su sitio para siempre.
            self.w.f._root().report_callback_exception(*sys.exc_info())
            end = {"result": "fallido", "text": _unexpected(error), "read": "estado", "stop": None}
        if not end:
            return
        agent_run.end_job(doc, slot, end["result"], end["text"], end["read"], time.time(), stop=end["stop"])
        done = end["result"] == "terminado"
        if end["result"] == "cancelado" and job["id"] not in self._called:
            self._pause("Cancelaste el trabajo.")
        if done and job["kind"] == "preparacion":
            agent_run.close_gate(doc, "preparar", None, "", [])
            self._exempt()
        if done and job["kind"] == "salida":
            self._exited(job["before"]["phase"], job["before"]["items"])
        self._reopen()
        if doc["status"] == "pausado":
            self._hush()
        self.save()  # Antes que el diario: si falla el disco, la puerta y el aviso ya están puestos.
        self.log("app", "aviso", {"kind": job["kind"], "result": end["result"], "text": end["text"]})
        self._call_back()

    def _call_back(self):
        """Un agente de fuera ya puede seguir. Si no está esperando aquí, solo la persona puede hacer que vuelva."""
        doc = self.doc
        if doc["driver"] == "externo" and doc["status"] == "activo" and not (doc["closing"] or self._waiting):
            notify(NOTES["externo"])

    def _exempt(self):
        for phase, why in self.tools.exemptions().items():
            agent_run.exempt(self.doc, phase, why)

    def _reopen(self, person=False):
        """Abre las puertas de lo que ya no está como se aprobó."""
        if not self.w.codex.ready():
            return []
        gates = [name for name, gate in self.doc["gates"].items() if "content" in gate]
        return agent_run.reopen(self.doc, {name: self.tools.content(name) for name in gates}, person=person)

    def exit(self, phase):
        """La app cierra la fase con las rondas agotadas."""
        try:
            end = self.tools.exit(phase)
        except (Refused, OSError, ValueError) as error:
            agent_run.pause(self.doc, plain(explain(error)))
            self._hush()
        else:
            if end:  # Acabó en el acto. Si es un trabajo, lo cierra `_finish`.
                self._notice("salida", "terminado", end["text"], end["read"])
                self._exited(phase, end["items"])
                self._reopen()
        self.save()

    def _exited(self, phase, items):
        agent_run.exited(self.doc, phase, items)
        self.log("app", "salida", {"phase": phase, "items": len(items)})

    def _wind_up(self):
        """«Exportar lo aplicado»: lanza lo que falte o escribe el informe y acaba."""
        try:
            self.tools.finish()
        except (Refused, OSError, ValueError) as error:
            agent_run.pause(self.doc, plain(explain(error)))
        self.save()

    def _ask_person(self, kind):
        self.log("app", "pregunta", {"kind": kind})

    # ---- turnos ----
    def _open(self):
        doc = self.doc
        n, text = agent_run.begin_turn(doc, agent_run.tail(self.folder))
        try:
            self.save()
            self._serve()
        except Exception:  # No ha llegado a empezar: si quedara apuntado, el encargo lo esperaría siempre.
            self._drop_turn()
            raise
        agent, talk, order = dict(doc["agent"]), dict(doc["session"]), doc["id"]
        key = self.server.grant("propio", turn=n, name=agent["agent"])
        cancel, events, spoke = threading.Event(), self.w.events, self._spoke

        def work():
            try:
                result = agent_session.turn(
                    agent, talk, text, url=self.server.url, key=key, folder=app_paths.STATE_DIR,
                    system=agent_session.guide(), cancel=cancel, alive=lambda: spoke.get(n),
                    progress=lambda update: events.put({"tipo": "agent:progress", "update": update}),
                    started=lambda pid, mark: events.put({"tipo": "agent:started", "n": n, "order": order, "pid": pid,
                                                          "mark": mark}))
            except Exception as error:
                result = agent_session.Result("caido", message=explain(error))
            events.put({"tipo": "agent:ended", "n": n, "order": order, "agent": agent, "result": result, "key": key})

        gc.collect()
        self.turn = Turn(n, key, cancel, threading.Thread(target=work, daemon=True, name="agente"))
        self.turn.thread.start()

    def _ended(self, event):
        self.server.revoke(event["key"])
        doc, n, result = self.doc, event["n"], event["result"]
        self._spoke.pop(n, None)
        if not doc or doc["id"] != event["order"] or not doc["turn"] or doc["turn"]["n"] != n:
            return
        agent, phase = event["agent"], agent_run.phase(doc)  # Ya puede dirigir otro.
        agent_run.end_turn(doc, n, result, time.time())
        if result.end == "cuenta":  # Lo que se sabía de esa cuenta ya no vale.
            self.w.codex.catalogs.pop(agent["agent"], None)
        self.save()
        self.log("app", "turno", {"n": n, "end": result.end, "tokens": result.tokens, **agent,
                                  "model": result.model or agent["model"]}, phase)

    def _drop_turn(self):
        """El turno no acabó: lo que se le dijo vuelve a estar pendiente."""
        if turn := self.doc["turn"]:
            agent_run.settle(self.doc, turn["n"], False)
            self.doc["turn"] = None

    def _hush(self):
        """Corta el turno. Sin su clave, un proceso que tarde en morir ya no puede tocar nada."""
        if self.turn:
            self.server.revoke(self.turn.key)
            self.turn.cancel.set()

    # ---- lo que toca la persona ----
    def _touch(self, act, entry):
        """Se llama a mitad de la operación. Se mira después."""
        if self.doc:
            self._touches.append((act, entry))
        if act != "hecho":
            self._undone = None  # Con ⌘Z pudo volver lo del agente.

    def _person(self):
        """Le cuenta al encargo lo que la persona acaba de cambiar."""
        doc = self.doc
        if not self._touches or not self.w.codex.ready():
            return
        touches, self._touches = self._touches, []
        found = [row for act, entry in touches if (row := self.tools.changed(act, entry))]
        if not found:
            return
        self._dirty = True
        if doc["status"] == "terminado":
            return
        self._media()
        opened = self._reopen(person=True)
        texts, reads = list(dict.fromkeys(row["text"] for row in found)), {row["read"] for row in found}
        self._notice("persona", "terminado", " ".join([*texts, *_reopened(opened)]),
                     reads.pop() if len(reads) == 1 else "estado")
        if why := next((row["pause"] for row in found if row["pause"]), None):
            self._pause(why)

    # ---- eventos ----
    def event(self, event):
        kind = event["tipo"]
        if kind == "agent:call":
            self._attend(event)
        elif kind == "agent:models":
            self._models(event)
        elif kind == "agent:ended":
            self._ended(event)
        elif kind == "agent:started" and self.doc and self.doc["id"] == event["order"]:
            turn = self.doc["turn"]
            if turn and turn["n"] == event["n"]:
                turn.update(pid=event["pid"], mark=event["mark"])
                self.save()

    def observe(self, event):
        """Todos los avisos de la app, antes de que los atienda nadie."""
        self._guard(self._observe, event)

    def _observe(self, event):
        kind, doc = event["tipo"], self.doc
        if kind in SIGNALS:
            self._signal, self._muted = time.monotonic(), 0.0
        if not doc:
            return
        prep, main = doc["jobs"]["prep"], doc["jobs"]["main"]
        if kind == "step" and prep and event.get("status") in ("ok", "reused"):
            stage, _, track = event.get("step", "").partition("_")
            names = [track_id(k) for k in range(len(self.w.track_widgets))]
            if stage == "whisper" and track in names:
                said = f"Voz {names.index(track) + 1} transcrita"
                self.milestones += [said] if said not in self.milestones else []
        if kind in CONSULTS and main and main["boot"] == self.boot and event["update"].kind == "started":
            agent_run.spend(doc, 1)
            self._dirty = True
        self.tools.observe(event)

    def _guard(self, action, *args):
        """Un fallo imprevisto se anota y para el encargo. La app y su bucle siguen."""
        try:
            return action(*args)
        except Exception as error:
            self.w.f._root().report_callback_exception(*sys.exc_info())
            if self.doc and self.doc["status"] not in ("pausado", "terminado"):
                agent_run.pause(self.doc, plain(f"No se pudo guardar el encargo. {explain(error)}")
                                if isinstance(error, OSError) else _unexpected(error))
                self._hush()
                with suppress(OSError):
                    self.save()

    # ---- órdenes: hilos HTTP ----
    def call(self, client, name, args):
        """La respuesta a una orden. La llama el servidor desde el hilo de cada petición."""
        if name == "esperar_aviso":
            return self.wait(client, args["desde"], args["segundos"])
        reply = self._ask(client, name, args)
        if job := reply.pop("corto", None):  # Suele acabar enseguida, y así el agente se ahorra un turno.
            with self._bell:
                self._waiting += 1  # Sigue ahí: no hace falta avisar a la persona de que vuelva a su agente.
                self._bell.wait_for(lambda: self.closed or job not in self._seen.jobs, QUICK)
                self._waiting -= 1
            late = self._ask(client, name, args, LATE, ended=(job, reply))
            reply = late if late["ok"] else {**reply, "avisos": reply["avisos"] + late["avisos"]}
        return reply

    def wait(self, client, since, seconds):
        """Espera a que haya un aviso posterior a `since`, o a que no quede nada que esperar."""
        end = time.monotonic() + seconds
        with self._bell:
            self._waiting += 1
        try:
            while True:
                with self._bell:
                    self._bell.wait_for(lambda: self.closed or self._seen.last > since or self._seen.idle,
                                        max(0.0, end - time.monotonic()))
                reply = self._ask(client, "esperar_aviso", {"desde": since})
                if not reply["ok"] or reply["datos"]["estado"] != "sigue_en_curso" or time.monotonic() >= end:
                    return reply
        finally:
            with self._bell:
                self._waiting -= 1

    def _ask(self, client, name, args, seconds=PATIENCE, **more):
        """Pasa la orden a Tk y espera. Si Tk no llega a atenderla, la retira para que no se ejecute tarde."""
        future, doc = Future(), self.doc
        with self._bell:
            if self.closed:
                return dict(CLOSED)
            self._asked.add(future)
        self.w.events.put({"tipo": "agent:call", "client": client, "name": name, "args": args, "order": doc and doc["id"],
                           "until": time.monotonic() + HANDS, "future": future, **more})
        try:
            with suppress(TimeoutError):
                return future.result(seconds)
            if future.cancel():
                return refusal("persona_editando", "La app está ocupada con lo que hace la persona.",
                               "Espera un momento y repite la orden.")
            with suppress(TimeoutError):
                return future.result(LATE)
            return refusal("respuesta_perdida", "La orden empezó, pero no se sabe cómo acabó.",
                           "Lee `estado` antes de repetirla.")
        finally:
            with self._bell:
                self._asked.discard(future)

    # ---- órdenes: Tk ----
    def _tell(self):
        """Lo que mira quien espera en otro hilo."""
        doc, seen = self.doc, Seen()
        if doc and doc["status"] != "terminado":
            jobs = frozenset(job["id"] for job in doc["jobs"].values() if job)
            idle = doc["status"] == "activo" and not (jobs or self.turning) and self._free()
            seen = Seen(max((row["seq"] for row in self._given()), default=0), idle, jobs)
        elif doc:
            seen = Seen(max((row["seq"] for row in self._given()), default=0))
        if seen != self._seen:
            with self._bell:
                self._seen = seen
                self._bell.notify_all()

    def _given(self):
        """Los avisos que ya se pueden dar. Los hallazgos llegan con la preparación."""
        doc = self.doc
        return [row for row in doc["notices"] if not (row["kind"] == "analisis" and doc["jobs"]["prep"])]

    def _attend(self, call):
        future, client, name = call["future"], call["client"], call["name"]
        if future.done():
            return
        kind, refused = TOOLS[name].kind, None
        try:
            self._admit(client, kind, call["order"])
            if kind != "L" and "ended" not in call and self._touching():
                if time.monotonic() < call["until"]:
                    self.w.f.after(200, self._attend, call)
                    return
                raise Refused("persona_editando", "La persona está moviendo algo o tiene una ventana abierta.",
                              next="Espera un momento y repite la orden.")
        except Refused as error:
            refused = error
        if not future.set_running_or_notify_cancel():
            return
        try:
            try:
                if refused:
                    raise refused
                reply = (self._late(client, *call["ended"]) if "ended" in call else
                         self._run(client, name, kind, call["args"]))
            except Refused as error:
                reply = self._refuse(client, error)
        except Exception:
            self.w.f._root().report_callback_exception(*sys.exc_info())
            reply = refusal("interno", "Transcriptor ha fallado al atender esta orden.",
                            "Lee `estado` antes de repetirla.")
            if self.directs(client):  # Los avisos que iban con la respuesta no le llegan.
                agent_run.settle(self.doc, self._who(client), False)
        with suppress(InvalidStateError):  # La app se cerró mientras tanto y ya contestó.
            future.set_result(reply)

    def _admit(self, client, kind, order):
        """Quién puede dar qué orden, sin mirar todavía lo que pide."""
        doc = self.doc
        if self.closed:
            raise Refused("app_cerrada", CLOSED["mensaje"], next=CLOSED["siguiente"])
        if client.kind == "propio" and (not self.directs(client) or doc["id"] != order):
            raise Refused("pausado", "Ese turno ya terminó.", next="Termina tu turno.")
        if kind in "LM":
            return
        if not doc or doc["status"] == "terminado":
            raise Refused("sin_permiso", "No hay ningún encargo en marcha. Pide a la persona que pulse Agente.")
        if doc["id"] != order:
            raise Refused("pausado", "La persona ha cambiado de encargo.", next="Lee `estado`.")
        self._active()
        if client.kind == "propio":
            return
        if doc["driver"] == "propio":
            raise Refused("sin_permiso", "Dirige el agente de la app.", next="Puedes leer y mover la vista.")
        if self.leader and self.leader[0].id != client.id and time.monotonic() - self.leader[1] < ALONE:
            raise Refused("sin_permiso", "Dirige otro agente. Queda libre tras 15 min sin órdenes.",
                          next="Puedes leer y mover la vista. Para dirigir tú ya, la persona tiene que pulsar Pausar y "
                               "Continuar en Agente.")
        self.leader = client, time.monotonic()
        if early := self.early.pop(client.id, None):
            read = doc["read"]
            read["programa"] += [key for key in early["programa"] if key not in read["programa"]]
            read["shorts"].update(early["shorts"])

    def _active(self):
        doc = self.doc
        if doc["status"] == "activo":
            return
        if doc["status"] == "limite":
            raise Refused("pausado", "Se agotó el uso de la cuenta.", next="Termina tu turno. La app avisa cuando se pueda seguir.")
        why = ("El encargo espera una respuesta de la persona." if doc["status"] == "pregunta" else
               f"El encargo está en pausa. {plain(doc['why'])}".strip())
        raise Refused("pausado", why, next="Termina tu turno. La persona tiene que contestar o pulsar Continuar en Agente.")

    def _run(self, client, name, kind, args):
        doc = self.doc
        if kind in "TE":
            self._person()
            self._active()  # Lo que acaba de tocar puede haberlo parado.
        leads = self.directs(client)
        if leads and client.kind == "externo":
            self.leader = client, time.monotonic()
            agent_run.settle(doc, client.id, True)  # Con esta orden demuestra que recibió los anteriores.
        elif leads:
            self._spoke[client.turn] = time.monotonic()
        if name == "esperar_aviso":
            return self._news(client, args["desde"], leads)
        result = self.tools.run(client, name, args)
        if kind in "TE":
            if name == "cancelar_trabajo":
                self._called.update(job["id"] for job in doc["jobs"].values()
                                    if job and args.get("id", (doc["jobs"]["main"] or job)["id"]) == job["id"])
            if name == "aprobar" and args["fase"] == "cortes":
                self._exempt()
            if kind == "E":
                self._reopen()
            if not result["repetida"]:
                doc.update(idle=0, wanted=0)
        if name == "estado" and doc and doc["driver"] == "externo" and client.kind == "externo":
            if args.get("guia") or client.id not in self.guided:
                result["datos"]["guia"] = agent_session.guide()
            self.guided.add(client.id)
        reply = {"ok": True, **{key: result[key] for key in ("datos", "ajeno", "repetida", "trabajo")},
                 "avisos": self._deliver(client, leads), "siguiente": result["siguiente"], "cursor": result["cursor"]}
        if leads:
            self.save()
            job = result["trabajo"] and next((job for job in doc["jobs"].values()
                                              if job and job["id"] == result["trabajo"]["id"]), None)
            if job and job["quick"]:
                reply["corto"] = job["id"]
        return reply

    def _refuse(self, client, error):
        leads = self.directs(client)
        reply = {**refusal(error.code, error.message, error.next), "faltan": list(error.missing),
                 "avisos": self._deliver(client, leads)}
        if leads:
            self.save()
        return reply

    def _deliver(self, client, leads):
        """Los avisos sin entregar. Solo los gasta quien dirige."""
        if not self.doc:
            return []
        rows = (agent_run.take(self.doc, self._who(client)) if leads else
                [row for row in self._given() if row["state"] != "entregado"])
        return [self._row(row) for row in rows]

    @staticmethod
    def _who(client):
        return client.turn if client.kind == "propio" else client.id

    @staticmethod
    def _row(row):
        return {"seq": row["seq"], "tipo": row["kind"], "resultado": row["result"], "texto": row["text"],
                "leer": row["read"]}

    def _news(self, client, since, leads):
        """La respuesta de `esperar_aviso`: también los avisos que ya se dieron, por si se perdieron por el camino."""
        self._tell()
        fresh = {row["seq"] for row in agent_run.take(self.doc, client.id)} if leads else ()
        if fresh:
            self.save()
        rows = [self._row(row) for row in self._given() if row["seq"] > since or row["seq"] in fresh] if self.doc else []
        if rows:
            state, then = "hay_aviso", f"Sigue con `{rows[-1]['leer']}`."
        elif self._seen.idle:
            state, then = "sin_trabajo", "No hay nada en marcha. Lee `estado` y haz lo que toque."
        elif client.name == "claude-code":
            state, then = "sigue_en_curso", "Llama otra vez a `esperar_aviso`."
        else:
            state, then = "sigue_en_curso", ("Termina tu turno y di a la persona que, cuando la app la avise, vuelva y "
                                             "escriba «continúa».")
        return {"ok": True, "datos": {"estado": state}, "ajeno": None, "repetida": False, "trabajo": None, "avisos": rows,
                "siguiente": then, "cursor": None}

    def _late(self, client, job, reply):
        """La misma respuesta con el final de un trabajo corto, si ha terminado."""
        row = next((row for row in self.doc["notices"] if row["job"] == job), None) if self.doc else None
        if not row:
            return reply
        more = self._deliver(client, self.directs(client))
        self.save()
        return {**reply, "avisos": reply["avisos"] + more, "siguiente": f"Sigue con `{row['read']}`.",
                "trabajo": {**reply["trabajo"], "estado": row["result"], "texto": row["text"]}}

    # ---- servidor y agentes externos ----
    def _serve(self):
        if not self.server.url:
            self.server.start()

    def _publish(self):
        """Dice dónde está esta app si la persona lo permite y no lo dice ya. Otra copia abierta conserva su sitio."""
        access = app_paths.STATE_DIR / mcp_server.ACCESS
        if self.closed or not access.is_file():
            return
        known = (mcp_bridge.read(access) or {}).get("server") or {}
        if known.get("pid") != os.getpid() or known.get("url") != self.server.url:
            try:
                self._announce()
            except OSError as error:  # No es cosa del encargo: solo afecta a quien quiera conectarse.
                self.w._append_log(f"Agente · No se pudo dar acceso a los agentes externos. {explain(error)}")

    def _announce(self):
        self._serve()
        self._key = self._key or self.server.grant("externo")
        mcp_server.publish(app_paths.STATE_DIR, url=self.server.url, key=self._key)

    def allow(self, on):
        """«Permitir agentes externos»."""
        if on:
            self._announce()
        else:
            mcp_server.unpublish(app_paths.STATE_DIR)
            self.server.revoke(self._key)
            self._key = None
        self.refresh()

    # ---- fuera de la app ----
    def _watch(self):
        """El Mac despierto mientras se trabaja, y un aviso cuando hace falta la persona."""
        doc = self.doc
        self._keep_awake(self.working and (doc["driver"] == "propio" or self._followed()))
        if doc["status"] != self._told:
            self._told = doc["status"]
            if self._told in NOTES:
                notify(NOTES[self._told])
        if self.mute and not self._muted:
            self._muted = time.monotonic()
            notify(NOTES["mudo"])
        rows = self._reserves()
        if rows != self._rows:
            self._rows = rows
            self.w.review_list.refresh()

    def _followed(self):
        """El agente de fuera sigue en ello: hay un trabajo, está esperando o dio una orden hace poco. Puede no volver."""
        return bool(any(self.doc["jobs"].values()) or self._waiting
                    or self.leader and time.monotonic() - self.leader[1] < ALONE)

    @property
    def mute(self):
        """Hay un trabajo y lleva demasiado sin decir nada."""
        return bool(self.doc and any(self.doc["jobs"].values()) and self._signal
                    and time.monotonic() - self._signal > MUTE)

    def _keep_awake(self, on):
        if on == bool(self._awake) or sys.platform != "darwin":
            return
        if on:
            with suppress(OSError):
                self._awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL)
        else:
            self._awake.kill()
            self._awake.wait()
            self._awake = None

    def close(self):
        """La app se cierra. Cada paso va aparte: ninguno puede impedir los demás ni el cierre."""
        with self._bell:
            self.closed = True
            asked = list(self._asked)
            self._bell.notify_all()
        self.w.f.after_cancel(self._timer)
        self._hang_up()
        self._hush()
        for step in (self._person, self._shut_turn, self._shut_readers, lambda: self._answer_all(asked), self.server.stop,
                     lambda: mcp_server.publish(app_paths.STATE_DIR), lambda: self._keep_awake(False)):
            try:
                step()
            except Exception:
                self.w.f._root().report_callback_exception(*sys.exc_info())

    def _shut_turn(self):
        if self.turn:
            self.turn.thread.join(2)
        if self.doc:
            turn = self.doc["turn"]
            self._drop_turn()
            if self.turn and self.turn.thread.is_alive():
                self.doc["turn"] = turn  # Sigue vivo: lo cierra `sweep` al volver a abrir.
            self.save()

    def _shut_readers(self):
        """Los analistas son programas aparte. Sin esto seguirían gastando uso con la app cerrada."""
        study = self.tools._study
        if study and study.thread.is_alive():
            study.cancel.set()
            study.thread.join(2)

    @staticmethod
    def _answer_all(asked):
        for future in asked:
            with suppress(InvalidStateError):
                future.set_result(dict(CLOSED))

    # ---- lo que se ve ----
    def snapshot(self):
        """Lo que enseñan la franja y la ventana."""
        doc = self.doc
        text, color = self.message()
        return {"status": doc["status"] if doc else None, "text": text, "color": color, "buttons": self.visible(),
                "phase": agent_run.phase(doc) if doc else None, "spent": dict(doc["spent"]) if doc else None,
                "caps": dict(doc["caps"]) if doc else None}

    def _reserves(self):
        doc = self.doc or {"gates": {}, "exits": []}
        rows = [row for gate in doc["gates"].values() for row in gate.get("reserves", ())]
        return rows + [row for end in doc["exits"] for row in end["items"]]

    def points(self):
        """Lo que conviene escuchar: las reservas del agente y lo que resolvió la app. Sale en «Por revisar»."""
        rows = [row for row in self._reserves() if row.get("first")]
        if not rows or not self.w.codex.ready():
            return []
        master = self.w.voices.master
        if self._points[0] is not master or self._points[1] != rows:
            words = premiere_json.words(master)
            self._points = master, rows, [
                {"ref": row["ref"], "t": words[row["first"] - 1]["t_ini"], "end": words[row["last"] - 1]["t_fin"],
                 "title": row["title"], "detail": row["reason"]}
                for row in rows if 0 < row["first"] <= row["last"] <= len(words)]
        return self._points[2]

    @property
    def shown(self):
        """La franja se ve. Quitarla solo vale con el encargo parado."""
        doc = self.doc
        return bool(doc and not (doc["seen"] and doc["status"] in ("pausado", "terminado")))

    @property
    def other(self):
        """Con qué se puede seguir cuando se agota una cuenta: otro agente con el modelo que da la suya, o None."""
        name = "codex" if self.doc["agent"]["agent"] == "claude" else "claude"
        catalog = self.look(name)
        if not catalog:
            return None
        model, effort = episode_flow.choice(catalog, None, None)
        return {"agent": name, "model": model, "effort": effort}

    def message(self):
        """(texto, color) de la franja."""
        doc = self.doc
        if self.checking or self.want:
            return ("Agente · " + ("Aprueba el acceso en el navegador y vuelve aquí" if self.signing else
                                   "Comprobando tu cuenta…" if self.checking else "Abriendo el episodio…")), TEXT
        if not doc:
            return self.trouble, WARNING
        status, ia = doc["status"], ai_agents.NAMES[doc["agent"]["agent"]]
        if status == "terminado":
            left, done = len(self.points()), "Exportado" if any(doc["exports"].values()) else "Terminado"
            listen = [count(left, "punto", "puntos") + " para escuchar"] if left else []
            return " · ".join(["Agente", done, *listen]), SUCCESS
        if status == "pausado":
            return f"Agente · En pausa. {doc['why']}", WARNING
        if status == "pregunta":
            return f"Agente · {doc['question']['text']}", WARNING
        if status == "limite":
            when = time.localtime(doc["limit"]["until"])
            day = "" if when[:3] == time.localtime()[:3] else time.strftime("el %d/%m ", when)
            then = "Podrá seguir" if doc["driver"] == "externo" else "Sigue solo"
            return f"Agente · Límite de uso de {ia}. {then} {day}a las {time.strftime('%H:%M', when)}", WARNING
        phase, cap = agent_run.phase(doc), doc["caps"]["calls"]
        left = max(0, cap - doc["spent"]["calls"])
        parts = ["Agente", PHASES[phase]]
        if phase in agent_run.ROUNDS and doc["rounds"][phase]:
            parts.append(f"corrección {doc['rounds'][phase]} de {agent_run.ROUNDS[phase]}")
        parts.append(self.doing(ia))
        if left <= cap * FEW:  # Antes no se dice: un tope contado paso a paso parece un avance.
            parts.append(f"queda{'n' * (left != 1)} {count(left, 'consulta', 'consultas')}")
        if doc["waiting"]:
            parts.append("Falta decir quién sale en cada cámara")
        return " · ".join(parts), WARNING if self.mute else TEXT

    def doing(self, ia):
        doc = self.doc
        prep, main = doc["jobs"]["prep"], doc["jobs"]["main"]
        if self.mute:
            return "El trabajo lleva 30 min sin dar señales"
        if main:
            return JOBS[main["kind"]].format(ia=ia)
        if self.turning:
            return f"{ia} está decidiendo"
        if prep:
            step = episode_flow.running(self.w.flow.doc) if self.w.flow.doc else None
            return DOING.get(step, JOBS["preparacion"])
        if why := self._outside(self._free()):
            return why
        if doc["driver"] == "externo":
            return "Dirige otro agente" if self.leader else "Esperando a que empiece tu agente"
        return f"{ia} espera para seguir" if doc["retry"] else f"{ia} va a seguir"

    def visible(self):
        """Qué botones tocan ahora."""
        doc = self.doc
        status = doc["status"] if doc else None
        waiting = bool(self.checking or self.want)
        question = (doc["question"] or {}) if status == "pregunta" else {}
        stopped = status == "pausado" and not waiting
        jobs = bool(doc and any(doc["jobs"].values()))
        done = status == "terminado" and not waiting
        return {
            "cameras": bool(doc and doc["waiting"] and not done),
            "more": question.get("kind") == "tope", "export": question.get("kind") == "tope",
            "stop": bool(question),
            "other": status == "limite" and not waiting and self.other is not None,
            "takeover": status == "activo" and doc["driver"] == "externo" and not jobs and not waiting
            and not self._waiting,
            "connect": stopped and self.signed_out, "resume": stopped and not self.signed_out,
            "review": done and bool(self.points()), "finder": done and any(doc["exports"].values()),
            "report": done and (self.folder / "informe.md").is_file(),
            "undo": (stopped or done) and self._saved() is not None,
            "cancel": jobs, "pause": waiting or status in WORKING,
            "hide": stopped or done,
        }

    def ask_cameras(self):
        self.w.flow.ask()

    def reveal(self):
        """Enseña lo exportado en Finder."""
        paths = [row["path"] for row in self.doc["exports"].values() if row]
        if not paths or not Path(paths[0]).exists():
            raise ValueError("Lo exportado ya no está en su sitio.")
        subprocess.Popen(["/usr/bin/open", "-R", paths[0]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL).wait()

    def button(self, parent, command=None):
        """El botón de la cabecera de la app. Azul mientras el agente trabaja, también desde Manual."""
        self._button = ctk.CTkButton(parent, text="Agente", width=72, height=26, fg_color="#30363f",
                                     command=command or self.open)
        Tooltip(self._button, "Encarga el episodio entero a Claude o a Codex.")
        return self._button

    def open(self, report=False):
        """La ventana «Agente»: el encargo nuevo o cómo va el que hay."""
        if self.doc and self.doc["seen"]:
            self.doc["seen"] = False
            self._guard(self.save)
        if not self.window:
            self.window = Window(self)
        self.window.show("report" if report else None)
        self.refresh()

    def press(self, action):
        """Un botón hace la acción y enseña lo que haya que corregir."""
        try:
            return action()
        except (OSError, ValueError, Refused) as error:
            self.say(explain(error))

    def say(self, text):
        self.w.editor.status(text)
        self.strip.say(text)
        if self.window:
            self.window.say(text)

    def refresh(self):
        if self.closed:
            return
        self.strip.refresh()
        if self._button:
            color = ACCENT if self.working else "#30363f"
            if self._button.cget("fg_color") != color:
                self._button.configure(fg_color=color)
        if self.window:
            self.window.refresh()


class Actions:
    """Los botones del encargo: los mismos en la franja y en la ventana."""

    LIST = (
        ("cameras", "Elegir cámaras", lambda d: d.ask_cameras(), False, "Di quién sale en cada cámara."),
        ("more", "Ampliar", lambda d: d.answer("ampliar"), True, "El agente sigue donde estaba."),
        ("export", "Exportar lo aplicado", lambda d: d.answer("exportar"), False,
         "Exporta el episodio como está ahora y termina."),
        ("stop", "Parar", lambda d: d.answer("parar"), False, "Lo hecho se conserva. Podrás continuar."),
        ("other", "Seguir con otro", lambda d: d.resume(d.other), True, "Empieza otra conversación con lo que ya hay."),
        ("takeover", "Que siga el agente de la app", lambda d: d.resume(
            driver="propio", sign_in=d.doc["agent"]["agent"] in d.w.codex.signed_out), False,
         "Continúa este encargo y deja de atender las órdenes del otro agente."),
        ("connect", "Conectar y continuar", lambda d: d.resume(sign_in=True), True,
         "Abre el acceso a tu cuenta en el navegador."),
        ("resume", "Continuar", lambda d: d.resume(), True, "Sigue desde lo que hay ahora."),
        ("review", "Revisar", lambda d: d.w.review_list.open(), True, "Abre la lista «Por revisar»."),
        ("finder", "Mostrar en Finder", lambda d: d.reveal(), False, "Enseña lo exportado."),
        ("report", "Informe", lambda d: d.open(report=True), False, "Lo que hizo el agente y con qué motivos."),
        ("undo", "Deshacer lo del agente", lambda d: d.undo_all(), False,
         "Deja cortes, voces, cámaras y shorts como estaban antes del encargo."),
        ("cancel", "Cancelar trabajo", lambda d: d.call_off(), False, "Detiene lo que está en marcha y pausa el encargo."),
        ("pause", "Pausar", lambda d: d.pause(), False, "El agente se detiene. El trabajo en marcha termina."),
    )

    def __init__(self, owner, parent, column=0):
        self.d, self._clicked = owner, -1.0
        self.controls = {}
        for i, (name, title, action, primary, tip) in enumerate(self.LIST):
            control = self.controls[name] = button(parent, title, lambda a=action: self.click(lambda: a(owner)))
            if primary:
                control.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER)
            Tooltip(control, tip if name != "undo" else lambda t=tip: owner.stuck or t)
            control.place_at = dict(row=0, column=column + i, padx=(0, 6), pady=4)

    def click(self, action):
        """El segundo clic de un doble clic cae en el botón que ha ocupado ese sitio, y nadie lo ha pedido."""
        if time.monotonic() - self._clicked > DOUBLE_CLICK:
            self.d.press(action)
            self._clicked = time.monotonic()

    def titles(self, visible):
        """Los nombres que dependen de lo que se ofrece."""
        doc, found = self.d.doc, {}
        if visible["more"]:
            found["more"] = doc["question"]["options"][0]["text"]
        if visible["other"]:
            other = self.d.other
            found["other"] = f"Seguir con {ai_agents.NAMES[other['agent']]} · {other['model']}"
        return found

    def draw(self, visible, titles, stuck):
        for name, control in self.controls.items():
            if name in titles and control.cget("text") != titles[name]:
                control.configure(text=titles[name])
            grid_when(control, visible[name], **control.place_at)
        enabled(self.controls["undo"], not stuck)


class Strip:
    """Una línea en el sitio de la de «Preparar episodio», que se esconde mientras esta se ve."""

    def __init__(self, owner, parent):
        self.d = owner
        self.frame = frame = ctk.CTkFrame(parent, fg_color=SURFACE, corner_radius=6)
        frame.grid_columnconfigure(0, weight=1)
        self.text = note(frame, "")
        self.text.grid(row=0, column=0, sticky="ew", padx=(10, 10), pady=4)
        self.actions = Actions(owner, frame, 1)
        last = 1 + len(Actions.LIST)
        button(frame, "Ver", lambda: self.actions.click(owner.open), tip="Abre la ventana «Agente».").grid(
            row=0, column=last, padx=(0, 6), pady=4)
        self.close = button(frame, "✕", lambda: self.actions.click(owner.hide), tip="Quitar esta franja. No borra nada.")
        self.close.place_at = dict(row=0, column=last + 1, padx=(0, 6), pady=4)
        self._drawn = self._said = None

    def refresh(self):
        owner = self.d
        shown, look = owner.shown, None
        if shown:
            visible = owner.visible()
            message = owner.message()
            if self._said and (self._said[1] != message or time.monotonic() > self._said[2]):
                self._said = None
            if self._said:
                message = self._said[0], WARNING
            look = message, visible, self.actions.titles(visible), visible["undo"] and owner.stuck
        if look and look != self._drawn:
            (text, color), visible, titles, stuck = look
            self.text.configure(text=text, text_color=color)
            self.actions.draw(visible, titles, stuck)
            grid_when(self.close, visible["hide"], **self.close.place_at)
        self._drawn = look
        grid_when(self.frame, shown, row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        if (flow := owner.w.flow).covered != shown:
            flow.covered = shown
            flow.strip.refresh()

    def say(self, text):
        """La respuesta a un botón que no pudo hacer su trabajo. Dura unos segundos o hasta que cambie el estado."""
        if self.d.shown:
            self._said = text, self.d.message(), time.monotonic() + NOTICE
            self.refresh()


# ---- la bitácora ----
ORDERS = {
    "preparar": "Prepara el episodio", "pedir_analisis": "Pide un análisis", "pedir_propuesta": "Pide los cortes",
    "pedir_correccion": "Pide una corrección", "rectificar": "Corrige la propuesta",
    "repetir_continuidad": "Pide repasar la continuidad", "pedir_shorts": "Pide los shorts", "exportar": "Exporta",
    "cancelar_trabajo": "Cancela el trabajo", "juzgar": "Juzga los cortes", "aprobar": "Pide aprobar la fase",
    "resolver_propuesta": "Resuelve la propuesta", "editar_cortes": "Cambia cortes", "corregir_voz": "Corrige una voz",
    "ajustar_camaras": "Ajusta las cámaras", "corregir_plano": "Corrige un plano", "editar_short": "Cambia un short",
    "actualizar_shorts": "Actualiza los shorts", "terminar": "Da por terminado el encargo",
}
MISSING = {  # Los códigos de `agent_gates.RULES`, dichos a la persona.
    "sin_propuesta": "no hay propuesta de cortes", "borrador": "la propuesta tiene algo sin resolver",
    "problemas": "hay cortes que no se pueden aplicar", "minimo": "dura menos que el mínimo",
    "sin_respuesta": "quedan pausas dudosas sin decidir", "larga": "queda un silencio largo sin explicar",
    "sin_repartir": "falta decir quién sale en cada cámara", "no_se_ve": "no siempre se ve a quien habla",
    "caducado": "los shorts son de otra versión", "sin_decidir": "quedan shorts sin decidir",
    "duracion": "hay shorts fuera de duración", "repite": "hay shorts que se repiten",
    "nota": "hay shorts que no se entienden solos", "pocos": "hay pocos shorts", "archivo": "falta un archivo",
    "no_coincide": "un archivo no coincide con lo aprobado", "otro_contenido": "algo cambió después de exportar",
    "analisis": "falta un análisis", "sin_leer": "queda episodio por leer", "sin_juicio": "quedan cortes sin juzgar",
    "juicio_malo": "sigue algo que juzgó mal",
}
ENDS = {"cancelado": "detenido", "limite": "sin uso en la cuenta", "cuenta": "falta la cuenta", "red": "sin conexión",
        "caido": "se cortó", "sesion": "empieza otra conversación", "contexto": "empieza otra conversación"}
TO_HER = "la persona diga quién", "digas quién"  # El aviso está escrito para el agente.
ANSWERS = {"ampliar": "Ampliaste el tope.", "exportar": "Pediste exportar lo aplicado.", "parar": "Paraste el encargo."}


def phrase(row):
    """Un asiento del diario en una frase, o vacío si no le dice nada a la persona."""
    kind, data, name = row["type"], row["data"], PHASES.get(row["phase"], "")
    if kind == "orden":
        text = " ".join(str(data.get("text") or "").split())
        return ORDERS.get(data["tool"], data["tool"]) + (f": «{text}»" if text else ".")
    if kind == "juicio":
        return "" if data["verdict"] == "bien" else f"No le convence {data['ref']}: {data['reason']}"
    if kind == "puerta":
        faults = [MISSING.get(code, code) for code in data.get("faults", ())]
        return f"{name}: aprobado." if data["pass"] else f"Devuelta: {join(faults)}." if faults else ""
    if kind == "aviso":
        return str(data.get("text", "")).rstrip(".").replace(*TO_HER) + "."
    if kind == "turno":
        ia = ai_agents.NAMES.get(data.get("agent"), "Agente")
        end = ENDS.get(data["end"])
        return f"Turno {data['n']} de {ia}" + (f" · {end}" if end else "") + "."
    if kind == "pregunta":
        return ANSWERS.get(data.get("answer"), "Espera a que decidas.")
    if kind == "salida":
        return f"La app cierra {name.lower()}. " + (count(data["items"], "punto", "puntos") + " para escuchar."
                                                    if data.get("items") else "")
    return "Se deshizo lo del agente." if row["who"] == "persona" and data.get("undone") else ""


def privacy(name, driver):
    """Quién recibe la transcripción y qué puede hacer con el episodio."""
    ia, account = ai_agents.NAMES[name], ai_agents.ACCOUNTS[name]
    sent = (f"La transcripción se envía a {ia} con tu cuenta de {account} y la conversación queda guardada en "
            f"{PROGRAMS[name]}." if driver == "propio" else
            f"La transcripción la reciben el agente que conectes, que dirige, y {ia}, que analiza y propone con tu cuenta "
            f"de {account}.")
    return sent + " El audio y el video no salen del Mac. El agente aplicará los cortes y exportará. Podrás deshacerlo."


def commands():
    """(programa, qué hacer, texto que se copia). La app no lo ejecuta nunca."""
    path = str(app_paths.STATE_DIR / mcp_server.COMMAND)
    return (("Claude Code", "Pégalo en Terminal.", f'claude mcp add --scope user transcriptor -- "{path}"'),
            ("Codex", "Pégalo en Terminal.", f'codex mcp add transcriptor -- "{path}"'),
            ("App de Claude", "Pégalo en Ajustes → Desarrollador → Editar configuración. Si ya hay "
             "otros servidores, añade solo «transcriptor» entre ellos.",
             json.dumps({"mcpServers": {"transcriptor": {"command": path}}}, ensure_ascii=False, indent=2)))


class Window(ctk.CTkToplevel):
    """El encargo que se va a hacer, cómo va el que hay, su informe y cómo conectar otro agente."""

    OWN, OTHER = "El agente de la app", "Otro agente"

    def __init__(self, owner):
        w = owner.w
        super().__init__(w.f, fg_color=BG)
        self.d, self.page, self.files, self.folder = owner, None, [], ""
        self._drawn = self._read = self._on = None  # Lo pintado, lo leído y la página que se ve.
        self._format = None  # (proyecto, formato de sus shorts) con que se marcó «En vertical».
        self._filled = None  # (proyecto, ritmo, duración mínima) con que se rellenó el formulario.
        self._fresh = self._checked = False  # Hay algo dicho que aún no se ha pintado, y el formulario enseña la espera.
        last = owner.doc["agent"] if owner.doc else shorts_director.DEFAULTS
        self.choice, self._picks = dict(last), {}
        self.title("Agente")
        parent = w.f.winfo_toplevel()
        x = max(0, min(parent.winfo_rootx() + 80, self.winfo_screenwidth() - 780))
        y = max(30, min(parent.winfo_rooty() + 40, self.winfo_screenheight() - 660))
        self.geometry(f"760x600+{x}+{y}")
        self.minsize(700, 560)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.bind("<Escape>", self._escape)
        for keys in ("<Command-w>", "<Command-W>") if w.editor.aqua else ("<Control-w>",):
            self.bind(keys, lambda _e: self.withdraw())
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 4))
        head.grid_columnconfigure(0, weight=1)
        heading(head, "Agente").grid(row=0, column=0, sticky="w")
        self.back = button(head, "Volver", lambda: self.show())
        self.again = button(head, "Nuevo encargo…", lambda: self.show("form"),
                            tip="Este se guarda en el proyecto y empieza otro desde lo que hay.")
        self.connect = button(head, "Conectar un agente externo…", lambda: self.show("others"),
                              tip="Conecta Claude Code, Codex o la app de Claude para que lean y dirijan Transcriptor.")
        for i, control in enumerate((self.back, self.again, self.connect)):
            control.place_at = dict(row=0, column=1 + i, padx=(6, 0))
        self.pages = {"form": self._form(), "run": self._run(), "others": self._others()}
        self.message = note(self, "")
        self.message.place_at = dict(row=2, column=0, sticky="ew", padx=20, pady=(0, 10))

    # ---- construcción ----
    def _page(self):
        page = ctk.CTkFrame(self, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)
        page.place_at = dict(row=1, column=0, sticky="nsew", padx=18, pady=(4, 10))
        return page

    def _form(self):
        page = self._page()
        page.grid_rowconfigure(9, weight=1)  # Lo que sobra queda debajo de las opciones y no agranda el texto.

        def line(row, title):
            line = ctk.CTkFrame(page, fg_color="transparent")
            line.place_at = dict(row=row, column=0, sticky="ew", pady=3)
            line.grid(**line.place_at)
            ctk.CTkLabel(line, text=title, width=132, anchor="w", text_color=MUTED).pack(side="left")
            return line

        def word(row, text, pad=(0, 8)):
            label = ctk.CTkLabel(row, text=text, text_color=MUTED)
            label.pack(side="left", padx=pad)
            return label

        def put(control, pad=(0, 8)):
            control.pack(side="left", padx=pad)
            return control

        def choice(row, values, command):
            return put(ctk.CTkSegmentedButton(row, values=values, height=28, command=command, selected_color=ACCENT,
                                              selected_hover_color=ACCENT_HOVER), (0, 14))

        def entry(row, width=48):
            return put(ctk.CTkEntry(row, width=width, height=28, justify="center", fg_color=SURFACE, border_color=BORDER))

        self.files_row = line(0, "Micros y cámaras")
        put(button(self.files_row, "Elegir…", self._pick_files))
        self.files_text = word(self.files_row, "")
        self.folder_row = line(1, "Carpeta del proyecto")
        put(button(self.folder_row, "Elegir…", self._pick_folder))
        self.folder_text = word(self.folder_row, "")
        note(page, "Qué quieres que haga").grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.request = ctk.CTkTextbox(page, height=64, wrap="word", fg_color=SURFACE, text_color=TEXT)
        self.request.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        self.request.insert("1.0", REQUEST)
        row = line(4, "Ritmo")
        self.pace = put(menu(row, list(episode_flow.PACES.values()), width=150), (0, 20))
        word(row, "Duración mínima")
        self.least = entry(row, 76)
        self.least.configure(placeholder_text="45:00")
        word(row, "opcional")
        row = line(5, "Shorts")
        self.clips = put(check(row, "Sacar shorts", self.refresh), (0, 16))
        self.clips.select()
        self.vertical = put(check(row, "En vertical", self._pick_format))
        self.numbers, self.numbers_row = {}, line(6, "")
        for text, key in (("De", "minimum"), ("a", "maximum"), ("shorts, de", "min_seconds"), ("a", "max_seconds")):
            word(self.numbers_row, text)
            self.numbers[key] = entry(self.numbers_row)
            self.numbers[key].insert(0, str(shorts.LIMITS[key]))
        word(self.numbers_row, "segundos")
        self.driver_row = line(7, "Dirige")
        self.driver = choice(self.driver_row, [self.OWN, self.OTHER], lambda _v: self.refresh())
        self.driver.set(self.OWN)
        row = line(8, "Con")
        self.agents = choice(row, list(ai_agents.NAMES.values()), self._pick_agent)
        self.model = put(menu(row, [""], self._pick_model, width=200))
        self.effort = put(menu(row, [""], lambda effort: self.choice.update(effort=effort), width=100))
        self.privacy = note(page, "")
        self.privacy.grid(row=10, column=0, sticky="ew", pady=(8, 8))
        self.go = button(page, "Empezar", self._start, primary=True, width=150)
        self.go.grid(row=11, column=0, sticky="e")
        return page

    def _run(self):
        page = self._page()
        page.grid_rowconfigure(3, weight=1)
        self.status = note(page, "")
        self.status.configure(font=ctk.CTkFont(size=13))
        self.status.grid(row=0, column=0, sticky="ew")
        self.figures = note(page, "")
        self.figures.grid(row=1, column=0, sticky="ew")
        row = ctk.CTkFrame(page, fg_color="transparent")
        row.grid(row=2, column=0, sticky="w", pady=(4, 4))
        self.actions = Actions(self.d, row)
        self.diary = ctk.CTkTextbox(page, wrap="word", fg_color=SURFACE, text_color=TEXT, state="disabled",
                                    font=ctk.CTkFont(size=13))
        self.diary.grid(row=3, column=0, sticky="nsew")
        self.diary.tag_config("hour", foreground=MUTED)
        return page

    def _others(self):
        page = self._page()
        text = ("Un agente que ya uses puede leer el episodio abierto y, si creas un encargo para él, llevarlo entero. "
                "Conéctalo una vez con la orden de su fila. La app no la ejecuta.")
        note(page, text).grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.outside = check(page, "Permitir agentes externos", self._allow)
        self.outside.grid(row=1, column=0, sticky="w", pady=(0, 10))
        for i, (name, how, command) in enumerate(commands()):
            row = ctk.CTkFrame(page, fg_color=SURFACE, corner_radius=6)
            row.grid(row=2 + i, column=0, sticky="ew", pady=(0, 8))
            row.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(row, text=name, anchor="w", text_color=TEXT, height=22).grid(
                row=0, column=0, sticky="w", padx=12, pady=(8, 0))
            note(row, how).grid(row=1, column=0, sticky="ew", padx=12)
            shown = note(row, command)
            shown.configure(font=ctk.CTkFont(family="Menlo", size=11), text_color=TEXT)
            shown.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(2, 10))
            copy = button(row, "Copiar", lambda c=command, n=name: self._copy(c, n))
            copy.grid(row=0, column=1, rowspan=2, padx=12, pady=(8, 0))
        note(page, "Quitar el permiso corta el acceso en el acto, también al que esté dirigiendo.").grid(
            row=6, column=0, sticky="ew")
        return page

    # ---- acciones ----
    def show(self, page=None):
        """Sin página elige la que toca: el encargo que hay o el formulario."""
        self.page = page
        self.d._looked.clear()  # Una cuenta que no contestó puede contestar ahora.
        self.say("")
        self._drawn = self._read = None
        self.deiconify()
        self.lift()
        self.refresh()

    def say(self, text):
        self._fresh = True
        self.message.configure(text=text, text_color=WARNING)
        grid_when(self.message, bool(text), **self.message.place_at)

    def _escape(self, _event):
        """Mientras se escribe, Esc solo sale del texto."""
        focus = self.focus_get()
        if isinstance(focus, (Text, Entry)) and str(focus.cget("state")) != "disabled":
            self.focus_set()
        else:
            self.withdraw()

    def _pick_files(self):
        files = filedialog.askopenfilenames(
            parent=self, title="Elige todos los micros y las cámaras del episodio",
            filetypes=[("Medios", " ".join("*" + s for s in seq.SOUND + seq.PICTURE)), ("Todos", "*")])
        self.files = list(files) or self.files
        self.refresh()

    def _pick_folder(self):
        self.folder = self.d.w.projects.choose() or self.folder
        self.refresh()

    def _pick_agent(self, title):
        name = next(key for key, value in ai_agents.NAMES.items() if value == title)
        if name != self.choice["agent"]:
            self._picks[self.choice["agent"]] = self.choice
            fresh = shorts_director.DEFAULTS if name == shorts_director.DEFAULTS["agent"] else {"model": "", "effort": ""}
            self.choice = self._picks.get(name) or {**fresh, "agent": name}
        self.refresh()

    def _pick_model(self, model):
        levels = self.d.look(self.choice["agent"]).get(model)
        if levels:
            effort = self.choice["effort"]
            self.choice.update(model=model, effort=effort if effort in levels else levels[0])
        self.refresh()

    def _pick_format(self):
        """Lo que elige la persona se recuerda, también para la ventana Shorts."""
        hardware.set_(shorts_vertical=bool(self.vertical.get()))
        self.d.w.shorts.refresh()

    def _allow(self):
        self.d.press(lambda: self.d.allow(bool(self.outside.get())))
        self.refresh()

    def _copy(self, text, name):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.message.configure(text=f"Copiado para {name}.", text_color=SUCCESS)
        grid_when(self.message, True, **self.message.place_at)

    def _start(self):
        def go():
            doc = self.d.doc
            if doc and doc["status"] not in ("terminado", *WORKING) and not messagebox.askokcancel(
                    "Nuevo encargo", "El encargo anterior no ha terminado. Se guarda en el proyecto y empieza uno nuevo "
                    "desde lo que hay ahora.", parent=self):
                return
            driver = "propio" if self.driver.get() == self.OWN else "externo"
            self.d.start(self.order(), dict(self.choice), driver=driver, folder=self.folder or None,
                         sign_in=self.choice["agent"] in self.d.w.codex.signed_out)

        self.say("")
        self.d.press(self.d.pause if self.d.checking else go)
        self.refresh()

    def order(self):
        """Lo que pide el formulario, con su forma en el encargo."""
        try:
            least = parse_time(self.least.get()) if self.least.get().strip() else None
        except ValueError:
            raise ValueError("Escribe la duración mínima como 45:00 o 1:10:00.") from None
        limits = None
        if self.clips.get():
            try:
                limits = {key: int(entry.get().strip()) for key, entry in self.numbers.items()}
            except ValueError:
                raise ValueError("Escribe la cantidad y la duración de los shorts con números enteros.") from None
            limits["vertical"] = bool(self.vertical.get())
        pace = next(key for key, label in episode_flow.PACES.items() if label == self.pace.get())
        return {"text": self.request.get("1.0", "end-1c"), "files": self.files, "pace": pace, "target_seconds": least,
                "shorts": limits}

    # ---- lo que se ve ----
    def refresh(self):
        if self.state() != "normal":
            return
        d, page = self.d, self.page
        run = d.doc is not None
        now = page if page in ("form", "others") else "run" if run else "form"
        if now == "form" and d.working:
            now = "run"
        if now != self._on and not self._fresh:
            self.say("")  # Hablaba de la página anterior. Un error que se acaba de dar se queda.
        self._on = now
        for name, frame in self.pages.items():
            grid_when(frame, name == now, **frame.place_at)
        grid_when(self.back, page is not None and (page != "form" or run), **self.back.place_at)
        grid_when(self.again, now == "run" and page is None and not d.working and not d.checking, **self.again.place_at)
        grid_when(self.connect, now != "others", **self.connect.place_at)
        {"form": self._draw_form, "run": self._draw_run, "others": self._draw_others}[now]()
        self._fresh = False

    def _draw_form(self):
        d, w = self.d, self.d.w
        name = self.choice["agent"]
        catalog, out = d.look(name), name in w.codex.signed_out
        if catalog:
            with suppress(ValueError):  # Un modelo que la cuenta no ofrece se queda a la vista y no deja empezar.
                self.choice = d._exact(catalog, self.choice)
        shape = w.projects.current, w.shorts.vertical
        if shape != self._format:  # Es otro proyecto o se eligió en la ventana Shorts.
            self._format = shape
            (self.vertical.select if shape[1] else self.vertical.deselect)()
        self._fill()
        allowed = d.outsiders
        if not allowed and self.driver.get() != self.OWN:  # Se quitó el permiso: vuelve a dirigir el de la app.
            self.driver.set(self.OWN)
        own = self.driver.get() == self.OWN
        look = (bool(w.info), w.projects.current is None, len(self.files), self.folder, bool(self.clips.get()), own, allowed,
                name, dict(self.choice), tuple(catalog), out, bool(d.checking), bool(d.signing), d.trouble)
        if look == self._drawn:
            return
        self._drawn = look
        grid_when(self.files_row, not w.info, **self.files_row.place_at)
        grid_when(self.folder_row, w.projects.current is None, **self.folder_row.place_at)
        self.files_text.configure(text=count(len(self.files), "archivo", "archivos") if self.files else
                                  "Todos los del episodio, en cualquier orden")
        self.folder_text.configure(text=Path(self.folder).name if self.folder else "Una carpeta vacía")
        for control in (self.vertical, *self.numbers.values()):
            enabled(control, bool(self.clips.get()))
        grid_when(self.driver_row, allowed, **self.driver_row.place_at)
        self.agents.set(ai_agents.NAMES[name])
        waiting = "Sin sesión" if out else "Cargando…"
        self.model.configure(values=list(catalog) or [self.choice["model"] or waiting])
        self.model.set(self.choice["model"] or waiting)
        self.effort.configure(values=catalog.get(self.choice["model"]) or [self.choice["effort"] or "Auto"])
        self.effort.set(self.choice["effort"] or "Auto")
        self.privacy.configure(text=privacy(name, "propio" if own else "externo"))
        self.go.configure(text="Cancelar" if d.checking else "Conectar y empezar" if out else "Empezar")
        if d.checking or d.trouble:
            self.say(d.message()[0].removeprefix("Agente · ") if d.checking else d.trouble)
        elif self._checked:  # Se canceló desde la franja.
            self.say("")
        self._checked = bool(d.checking)

    def _fill(self):
        """El ritmo y la duración mínima del episodio abierto. Lo que se cambia aquí se queda, salvo en otro proyecto."""
        w = self.d.w
        target = w.flow.doc and w.flow.doc["options"]["target_seconds"]
        found = (w.projects.current, episode_flow.PACES[w.flow.pace],
                 format_time(target).removeprefix("00:").removesuffix(".000") if target else "")
        if found == self._filled:
            return
        project, pace, least = self._filled or (None, self.pace.get(), "")
        self._filled = found
        other = project not in (None, found[0])  # Un encargo sin proyecto lo crea al empezar, y sigue siendo el mismo.
        if other or self.pace.get() == pace:
            self.pace.set(found[1])
        written = self.least.get()
        if written != found[2] and (other or written == least):  # Sin nada que cambiar, sigue a la vista el ejemplo.
            self.least.delete(0, "end")
            self.least.insert(0, found[2])

    def _draw_run(self):
        d, doc = self.d, self.d.doc
        visible = d.visible()
        look = d.message(), visible, self.actions.titles(visible), visible["undo"] and d.stuck, self._numbers()
        if look != self._drawn:
            self._drawn = look
            (text, color), visible, titles, stuck, figures = look
            self.status.configure(text=text.removeprefix("Agente · "), text_color=color)
            self.figures.configure(text=figures)
            self.actions.draw({**visible, "report": visible["report"] and self.page != "report"}, titles, stuck)
        path = doc and d.folder / ("informe.md" if self.page == "report" else agent_run.DIARY)
        try:
            stamp = path, path.stat().st_size if path else 0
        except OSError:
            stamp = path, 0
        if stamp != self._read:
            self._read = stamp
            self._write(path)

    def _numbers(self):
        doc = self.d.doc
        if not doc:
            return ""
        spent, caps = doc["spent"], doc["caps"]
        parts = [f"{ai_agents.NAMES[doc['agent']['agent']]} · {doc['agent']['model']}",
                 f"{count(spent['calls'], 'consulta usada', 'consultas usadas')} (máximo {caps['calls']})"]
        if doc["driver"] == "propio":
            parts.append(f"{count(spent['turns'], 'turno', 'turnos')} (máximo {caps['turns']})")
        return " · ".join(parts)

    def _write(self, path):
        """La bitácora, con lo último a la vista, o el informe desde el principio."""
        box, report = self.diary, self.page == "report"
        box.configure(state="normal")
        box.delete("1.0", "end")
        if report:
            with suppress(OSError):
                box.insert("1.0", re.sub(r"(?m)^#+ ", "", path.read_text("utf-8")))  # Las marcas de título son del archivo.
        elif path:
            for row in agent_run.tail(path.parent, 200):
                if text := phrase(row):
                    box.insert("end", row["at"][11:16] + "  ", "hour")
                    box.insert("end", text + "\n")
        box.configure(state="disabled")
        box.see("1.0" if report else "end")

    def _draw_others(self):
        on = self.d.outsiders
        if bool(self.outside.get()) != on:
            self.outside.select() if on else self.outside.deselect()
