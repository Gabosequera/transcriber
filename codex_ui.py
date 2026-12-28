"""Ventana de dirección editorial. Tk queda en el hilo principal."""

from __future__ import annotations

from contextlib import suppress
import copy
from datetime import datetime
import gc
import math
from pathlib import Path
import threading
import time
import uuid
from tkinter import filedialog

import customtkinter as ctk

import ai_agents
import app_paths
import claude_local
import codex_editor as edit
import codex_podcast as podcast
from agent_process import LoginRequired, Update
from angles_control import PACES
from codex_activity import PHASES, ActivityFeed
from codex_drafts import DraftStore
from codex_review_ui import DraftReview, destroy_view
from editorial_io import (
    atomic_write_json, atomic_write_text, digest_json, explain, format_time, make_folder, parse_time, read_json,
)
from editorial_layers import clock
import editorial_trims as trims
import premiere_json as cep
import timeline_ai
from voice_review import REJECT

ACCENT, MUTED, CARD = "#23835f", "#a2b2aa", "#202924"
LOADING = "Cargando…"
CONTEXT = {"Últimas 4": 4, "Últimas 12": 12, "Todo el chat": None, "Sin historial": 0}
UNTOUCHED = "Sin tocar pausas"
MEASURED = "pauses.json"
RECHECK = "Revisar de nuevo la continuidad de la propuesta"
DOUBLE_CLICK = 0.5  # s. Enviar y Cancelar son el mismo botón.


def stamp(path):
    try:
        stat = Path(path).stat()
        return stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None


def source_files(w):
    store = w.layers.store
    master = w._master_path()
    if not store or not master or not w.trims_path:
        raise ValueError("Primero procesa la voz o abre un proyecto.")
    return (
        store,
        master,
        stamp(master),
        stamp(w.trims_path),
        stamp(store.root / "views/voice-review.json"),
        stamp(Path(w.info["path"]).with_suffix(".marcas.json")),
    )


def signature(w):
    return (*source_files(w), digest_json(w.layers.all()), digest_json(w.trims))


def chat_origin(store):
    key = store.master.get("chat_origin")
    if isinstance(key, str) and len(key) == 64 and all(c in "0123456789abcdef" for c in key):
        return key
    return store.source_digest


def settings(store):
    return (
        app_paths.STATE_DIR
        / "codex"
        / (digest_json([str(store.root.resolve()), store.source_digest]) + ".json")
    )


def load(path, default):
    return read_json(path) if path.is_file() else default


def elected(prefs, last):
    """El agente del proyecto o, si nadie lo eligió, el último que se usó en este Mac."""
    # Con un modelo elegido y sin agente, el proyecto es de cuando solo había Codex.
    return ai_agents.known(prefs.get("agent") or (ai_agents.DEFAULT if prefs.get("model") else last))


def preferences(store, project):
    """(dónde se guardan, el agente, el modelo y las opciones). Otra transcripción sigue con lo último del proyecto."""
    path = settings(store)
    saved = load(path, {})
    if not project:
        return path, saved
    path = project.root / "AI" / (chat_origin(store) + ".json")
    if not path.is_file():
        rest = [p for p in path.parent.glob("*.json") if len(p.stem) == len(path.stem)]
        with suppress(OSError, ValueError):  # Un archivo dañado de otra transcripción no impide trabajar con esta.
            saved = read_json(max(rest, key=lambda p: p.stat().st_mtime)) if rest else saved
    return path, load(path, saved)


def new_chat_path(root):
    return root / (datetime.now().strftime("chat-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8] + ".json")


class Studio:
    def __init__(self, w):
        self.w = w
        self.win = None
        self.agent = ai_agents.DEFAULT
        self.catalogs = {}
        self.connecting = set()
        self.signed_out = set()
        self.sign_in = None
        self.busy = False
        self.pending = None
        self.auto = False
        self.store = None
        self.drafts = {}
        self.entries, self.typed = {}, ""  # `typed`: la duración mínima que ya consta.
        self.live = None
        self.pace = None
        self.sent = 0.0  # Cuándo empezó el último envío de la ventana.
        self.spoken = None, ""
        self.recognized = set()  # {(lo que se dice, huella)} de los borradores que no lo anotaban.
        self.review = DraftReview(self)

    @property
    def catalog(self):
        """Modelos del agente elegido. Está vacío hasta que conecta."""
        return self.catalogs.get(self.agent, {})

    @property
    def agent_name(self):
        return ai_agents.NAMES[self.agent]

    def choice(self):
        """Modelo y razonamiento guardados de cada agente. Los de Codex siguen donde estaban."""
        if self.agent == ai_agents.DEFAULT:
            return self.prefs
        return self.prefs.setdefault("agents", {}).setdefault(self.agent, {})

    def archive(self):
        w = self.w
        store = w.layers.store
        root = w.projects.current.root / "AI" if w.projects.current else store.root / ".transcriptor" / "codex"
        return DraftStore(root / "drafts" / chat_origin(store) / "podcast")

    def ready(self):
        w = self.w
        return bool(w.layers.store and w.trims is not None and not w.projects.pending
                    and w.layers.store.master.get("schema") != "editorial-layer-context/1")

    def _edition(self):
        w = self.w
        voices = w.voices.review.edits if w.voices.review else {}
        return w.layers.all(), w.trims, voices

    @property
    def speech(self):
        """Huella de lo dicho. Los borradores y sus ajustes señalan palabras de esta transcripción."""
        store = self.w.layers.store
        if self.spoken[0] is not store:
            self.spoken = store, podcast.speech(store.master)
        return self.spoken[1]

    @property
    def said(self):
        """Huella de lo que se dice, sin lo descartado. Es lo único que deja sin valor un borrador."""
        voices = self._edition()[2]
        return self.speech + "/" + digest_json(sorted(k for k, v in voices.items() if v == REJECT))

    def basis(self):
        """Cambiar de quién es un tramo no mueve ninguna palabra. De las voces solo cuenta lo que se descarta."""
        timeline, cuts, voices = self._edition()
        return podcast.basis(self.speech, timeline, cuts, {k: v for k, v in voices.items() if v == REJECT})

    def bases(self):
        store, (timeline, cuts, voices) = self.w.layers.store, self._edition()
        rejected = {k: v for k, v in voices.items() if v == REJECT}
        # Los borradores anteriores también anotaban de quién era cada tramo y en qué orden se crearon las zonas.
        current = {self.basis(), *(podcast.basis(self.speech, timeline, cuts, who, zones=zones)
                                   for who in (rejected, voices) for zones in podcast.zone_orders(timeline))}
        return {*current, *(old for key in current for old in podcast.inherited(store.root, key)),
                *podcast.old_bases(store.source_digest, timeline, cuts, voices, source_files(self.w)[2:])}

    def recognize(self, draft):
        """Un borrador que no anotaba qué se decía sigue valiendo tras una edición, aunque ahora no se pueda anotar."""
        root = self.w.layers.store.root
        self.recognized.add((self.said, draft["basis"]))
        try:
            podcast.carry(root, root, self.said, [draft["basis"]])
        except (AttributeError, OSError, TypeError, ValueError) as error:
            self.w._append_log(f"Borrador de Podcast · {explain(error)}")

    def carried(self):
        """Lo que una sesión nueva necesita para seguir aceptando los borradores de esta."""
        return (self.basis(), self.bases()) if self.ready() and self.w._master_path() else None

    def compatible(self, draft):
        """Se dice lo mismo que al pedir el borrador. Los recortes y las zonas de ahora se respetan al calcularlo.

        Los anteriores no lo anotaban: valen sobre aquello de lo que partieron o si ya se reconocieron. El que se movió
        con el episodio partió de otros tiempos, y ahí no vale."""
        said = self.said
        if "moved_from" in draft:
            return draft["said"] == said
        return (draft.get("said") == said or (said, draft["basis"]) in self.recognized
                or draft["basis"] in podcast.inherited(self.w.layers.store.root, said)
                or draft["basis"] == self.basis() or draft["basis"] in self.bases())

    def review_issue(self, index=None):
        self.open("Podcast")
        if self.win and not self.busy:
            self.review.show(index)

    def reset(self):
        if self.busy:
            # El pedido es del proyecto anterior. Su final llega igual, sin tocar el que se abre.
            self.w.cancel.set()
        if self.win:
            self.close(reset=True)
        self.store = None
        self.drafts.clear()
        self.review.clear()

    def close(self, *, reset=False):
        self.auto = False
        if self.busy and not reset:
            self.win.withdraw()
            self.w.editor.tl.focus_set()
            return
        if not self.busy:
            self.remember_draft()
        if self.catalog and self.choice().get("model") not in (None, *self.catalog):
            self.keep_model()  # La cuenta ya no lo ofrece y la ventana ha enseñado cuál ocupa su sitio.
        self.keep_minimum()
        self.entries = {}
        self.cancel_sign_in()
        self.review.hide(resume=not reset)
        if not reset:
            self.review.leave()
        destroy_view(self.win)
        self.live = None
        self.win = None
        self.w.editor.tl.focus_set()
        # Tk font destructors must run here, not in a later media or JSON worker.
        gc.collect()

    def show_activity(self, visible):
        self.review.hide()
        if visible:
            self.discussion.grid_forget()
            self.live.grid(row=5, column=0, sticky="nsew", padx=20, pady=5)
        else:
            if self.live:
                self.live.grid_forget()
            self.discussion.grid(row=5, column=0, sticky="nsew")
        self.live_button.configure(text="Ver chat" if visible else "Actividad")
        if self.live and not self.busy:
            # A previous report can be read without accidentally resending a hidden prompt.
            self.send_btn.configure(state="disabled" if visible or not self.catalog else "normal")

    def clear_activity(self):
        if self.live:
            self.show_activity(False)
            destroy_view(self.live)
            self.live = None
            self.live_button.pack_forget()

    def status(self, text, error=False):
        if self.win:
            self.message.configure(text=text[:185], text_color="#f1b770" if error else "#98daba")
        self.w.editor.status(text[:180])
        self.w._append_log(text)

    def quick(self):
        if self.busy:
            return
        if self.win:
            if self.mode.get() != "Zonas":
                self.select("Zonas")
            self.win.lift()
            if self.catalog:
                self.send()
            return
        self.auto = True
        self.open("Zonas")

    def _attach(self):
        """Preferencias y carpeta de chats de la sesión abierta, con ventana o sin ella."""
        w = self.w
        self.store = w.layers.store
        self.pref_path, self.prefs = preferences(self.store, w.projects.current)
        if w.projects.current:
            root = w.projects.current.root / "AI"
            self.base = (root / self.prefs.get("chat_dir", "chats")).resolve()
            if not self.base.is_relative_to(root):
                self.base = root / "chats"
        else:
            self.base = Path(self.prefs.get("folder") or self.store.root / ".transcriptor" / "codex")
        self.agent = elected(self.prefs, self.w.flow.remembered)

    def open(self, mode=None):
        w = self.w
        if not self.ready() or not w._master_path():
            w.editor.status("Primero procesa las pistas de voz.")
            return
        if self.busy and not self.win:
            w.editor.status(f"{self.agent_name} sigue trabajando. Puedes cancelar desde la barra superior.")
            return
        if self.win and self.store is not w.layers.store:
            self.reset()
        if self.win:
            self.win.deiconify()
            self.win.lift()
            if self.busy and self.live:
                self.show_activity(True)
            if mode and not self.busy:
                self.review.hide()
            if mode and mode != self.mode.get() and not self.busy:
                self.select(mode)
            return
        self._attach()
        win = self.win = ctk.CTkToplevel(w.f, fg_color="#111814")
        win.title("Edición con IA · Transcriptor")
        parent = w.f.winfo_toplevel()
        x = max(0, min(parent.winfo_rootx() + parent.winfo_width() - 610, win.winfo_screenwidth() - 610))
        y = max(30, min(parent.winfo_rooty() + 12, win.winfo_screenheight() - 691))
        win.geometry(f"610x660+{x}+{y}")
        win.minsize(570, 620)
        win.transient(w.f.winfo_toplevel())
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Command-Return>", lambda e: self.send_btn.invoke()
                 if not self.busy and not self.review.frame else "break")
        win.grid_columnconfigure(0, weight=1)
        win.grid_rowconfigure(3, weight=1)

        def row(i, parent=win):
            r = ctk.CTkFrame(parent, fg_color="transparent")
            r.grid(row=i, column=0, padx=20, pady=4, sticky="ew")
            return r

        def label(parent, text):
            return ctk.CTkLabel(parent, text=text, text_color=MUTED, font=ctk.CTkFont(size=12))

        def button(parent, text, fn, width=80):
            b = ctk.CTkButton(
                parent, text=text, width=width, fg_color=CARD, hover_color="#35473c", command=fn
            )
            b.pack(side="left", padx=(5, 0))
            return b

        def menu(parent, values, fn, width):
            m = ctk.CTkOptionMenu(
                parent,
                values=values,
                command=fn,
                width=width,
                fg_color=CARD,
                button_color="#35473c",
                dynamic_resizing=False,
            )
            m.pack(side="left", padx=(5, 8))
            return m

        top = row(0)
        ctk.CTkLabel(top, text="Editar con", font=ctk.CTkFont(size=20, weight="bold")).pack(
            side="left", pady=(8, 3)
        )
        self.agents = ctk.CTkSegmentedButton(
            top, values=list(ai_agents.NAMES.values()), height=30, selected_color=ACCENT,
            selected_hover_color="#2d9168", font=ctk.CTkFont(size=14, weight="bold"), command=self.set_agent,
        )
        self.agents.set(self.agent_name)
        self.agents.pack(side="left", padx=10, pady=(8, 3))
        self.connection = label(top, "")
        self.connection.pack(side="right", pady=(8, 3))
        self.live_button = ctk.CTkButton(
            top, text="Actividad", width=90, fg_color=CARD, hover_color="#35473c",
            command=lambda: self.show_activity(not self.live.winfo_manager()),
        )
        self.mode = ctk.CTkSegmentedButton(
            win,
            values=list(edit.MODES),
            height=33,
            selected_color=ACCENT,
            selected_hover_color="#2d9168",
            command=self.select,
        )
        self.mode.grid(row=1, column=0, sticky="ew", padx=20, pady=5)
        models = self.models = row(2)
        label(models, "Modelo").pack(side="left")
        self.model = menu(models, [LOADING], self.pick_model, 192)
        label(models, "Razonamiento").pack(side="left", padx=(6, 0))
        self.effort = menu(models, ["Auto"], self.keep_model, 137)
        # Ocupa el lugar de los modelos mientras no haya cuenta. También se ve desde Borradores.
        self.access = row(2)
        self.access_text = label(self.access, "")
        self.access_text.pack(side="left")
        self.access_btn = ctk.CTkButton(
            self.access, text="", width=150, height=30, fg_color=ACCENT, hover_color="#2d9168",
            command=self.toggle_sign_in,
        )
        self.access_btn.pack(side="right")
        composer = self.composer = ctk.CTkFrame(win, fg_color="transparent")
        composer.grid(row=3, column=0, sticky="nsew")
        composer.grid_columnconfigure(0, weight=1)
        composer.grid_rowconfigure(5, weight=1)
        self.fields = row(3, composer)
        self.discussion = ctk.CTkFrame(composer, fg_color="transparent")
        self.discussion.grid_columnconfigure(0, weight=1)
        self.discussion.grid_rowconfigure(5, weight=1)
        self.show_activity(False)
        chats = row(4, self.discussion)
        label(chats, "Chat").pack(side="left")
        self.chat = menu(chats, ["Nuevo"], self.read_chat, 166)
        self.new_chat = button(chats, "+ Nuevo", self.fresh, 72)
        label(chats, "Contexto").pack(side="left", padx=(12, 0))
        self.memory = menu(chats, list(CONTEXT), None, 123)
        self.memory.set(self.prefs.get("memory", "Últimas 4"))
        self.history = ctk.CTkTextbox(self.discussion, height=104, fg_color=CARD, wrap="word", font=ctk.CTkFont(size=13))
        self.history.grid(row=5, column=0, padx=20, pady=5, sticky="nsew")
        folder = row(6, self.discussion)
        self.folder_button = button(folder, "Carpeta…", self.folder)
        self.folder_text = label(folder, "")
        self.folder_text.pack(side="left", padx=8)
        prompt_row = row(7, self.discussion)
        self.feedback_label = label(prompt_row, "")
        self.feedback_label.pack(side="left")
        self.guide_frame = ctk.CTkFrame(prompt_row, fg_color="transparent")
        self.use_guide = ctk.CTkCheckBox(
            self.guide_frame,
            text="",
            checkbox_width=18,
            checkbox_height=18,
            fg_color=ACCENT,
            hover_color="#2d9168",
            command=self.remember_guide,
        )
        self.use_guide.pack(side="left", padx=(0, 6))
        self.guide_button = button(self.guide_frame, "Ver guía", self.show_guide, 76)
        self.feedback = ctk.CTkTextbox(self.discussion, height=70, wrap="word", border_width=1, border_color="#3c5347")
        self.feedback.grid(row=8, column=0, padx=20, sticky="ew")
        self.message = ctk.CTkLabel(
            composer,
            text="",
            text_color="#98daba",
            anchor="w",
            justify="left",
            wraplength=528,
            height=42,
            font=ctk.CTkFont(size=12),
        )
        self.message.grid(row=9, column=0, padx=20, pady=2, sticky="ew")
        actions = row(10, composer)
        self.export_btn = button(actions, "Premiere · JSON…", self.export, 130)
        self.refresh = button(actions, "Reconectar", self.connect, 90)
        self.versions = button(actions, "Borradores", self.review.show, 98)
        self.send_btn = ctk.CTkButton(
            actions,
            text="",
            width=175,
            height=36,
            fg_color=ACCENT,
            hover_color="#2d9168",
            command=self.send,
        )
        self.send_btn.pack(side="right")
        label(
            row(11, composer), "El agente recibe texto, voces, tiempos, zonas y decisiones. El audio permanece local."
        ).pack(pady=(0, 8))
        self.draft_key = None
        self.select(mode or self.prefs.get("mode", "Zonas"))
        if self.catalog:
            self.connected()
        else:
            self.connect()
        self.controls()
        win.after(120, lambda: win.lift() if self.win is win else None)

    def select(self, mode):
        self.review.hide()
        self.keep_minimum()
        self.mode.set(mode)
        self.versions.pack_forget()
        if mode == "Podcast":
            self.versions.pack(side="left", padx=(5, 0))
        for child in self.fields.winfo_children():
            child.destroy()
        self.entries = {}
        self.pace = None
        line = ctk.CTkFrame(self.fields, fg_color="transparent")
        line.pack(fill="x")

        def field(text, key, value):
            ctk.CTkLabel(line, text=text, text_color=MUTED).pack(side="left")
            entry = ctk.CTkEntry(line, width=78)
            entry.pack(side="left", padx=(6, 14))
            entry.insert(0, str(value))
            self.entries[key] = entry

        if mode == "Podcast":
            target = self.prefs.get("target_seconds") or self.w.trims.get("target_seconds")
            self.typed = "" if not target else format_time(target).removeprefix("00:").removesuffix(".000")
            field("Mín. min:seg", "target_seconds", self.typed)
            self.pass_name = ctk.CTkOptionMenu(line, values=list(edit.PASSES), width=142,
                                                dynamic_resizing=False, fg_color=CARD)
            self.pass_name.pack(side="left", padx=(0, 10))
            self.pass_name.set(self.prefs.get("editorial_pass", "General"))
            self.region_only = ctk.CTkCheckBox(line, text="Solo rango de Fuente", width=150,
                                                checkbox_width=18, checkbox_height=18)
            self.region_only.pack(side="left")
            self.entries["target_seconds"].configure(placeholder_text="45:00")
            if (self.store.root / "views" / MEASURED).is_file():
                self._pace_menu()
        elif mode == "Shorts":
            duration = self.store.master["media"]["duration"]
            opts = self.store.layers.get("codex-shorts", {}).get("limits", self.prefs.get("limits", {}))
            field(
                "Cantidad",
                "minimum_clips",
                opts.get("minimum_clips", max(1, min(100, math.ceil(duration / 400 - 0.02)))),
            )
            field("Mín. s", "min_clip_seconds", opts.get("min_clip_seconds", 40))
            field("Máx. s", "max_clip_seconds", opts.get("max_clip_seconds", 120))
        else:
            n = len(self.w.editor.reg.marcas) if self.w.editor.reg else 0
            ctk.CTkLabel(
                line,
                text=f"{n} zonas y marcas · Recibe sugerencias sin modificar los cortes.",
                text_color=MUTED,
            ).pack(side="left")
        self.guide = None
        self.guide_error = None
        if mode in edit.GUIDES:
            self.feedback_label.configure(text="Prompt extra (opcional)")
            self.guide_frame.pack(side="right")
            self.use_guide.configure(text=f"Usar {edit.GUIDES[mode]}")
            if self.prefs.get("guides", {}).get(mode, True):
                self.use_guide.select()
            else:
                self.use_guide.deselect()
            try:
                self.guide = edit.load_guide(mode)
            except ValueError as error:
                self.guide_error = str(error)
        else:
            self.guide_frame.pack_forget()
            self.feedback_label.configure(
                text="Instrucción o corrección · También se incluyen las zonas del timeline"
            )
        self.guide_status()
        self.list_chats()
        self.controls()

    def marked(self):
        """[inicio, fin] del rango marcado, en segundos de Fuente también en la vista con cortes, o None."""
        w = self.w
        if w.montage.mode != "source" or not w.editor.loop:
            return None
        return list(w.program.captured().get("loop") or w.editor.loop)

    def _pace_menu(self):
        """Solo con las pausas ya medidas. Con un ritmo, la propuesta también decide qué hacer con cada una."""
        line = ctk.CTkFrame(self.fields, fg_color="transparent")
        line.pack(fill="x", pady=(6, 0))
        ctk.CTkLabel(line, text="Pausas medidas", text_color=MUTED).pack(side="left")
        self.pace = ctk.CTkOptionMenu(line, values=[UNTOUCHED, *PACES.values()], width=160,
                                      dynamic_resizing=False, fg_color=CARD)
        self.pace.pack(side="left", padx=(6, 10))
        flow = self.w.flow
        pace = flow.pace if flow.doc else self.prefs.get("pauses", "balanced")
        self.pace.set(PACES.get(pace, UNTOUCHED))
        ctk.CTkLabel(line, text="Ritmo con el que se acortan", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).pack(side="left")

    def guide_status(self):
        text = "La última versión del timeline se incluye incluso en chats nuevos."
        enabled = self.mode.get() in edit.GUIDES and self.use_guide.get()
        if enabled and self.guide_error:
            self.message.configure(text=self.guide_error, text_color="#f1b770")
            return
        if enabled:
            text = "Tu prompt tiene prioridad sobre la guía dentro de los límites elegidos."
        elif self.mode.get() in edit.GUIDES:
            text = "Se enviarán el timeline y tus indicaciones sin la guía editorial."
        self.message.configure(text=text, text_color="#98daba")

    def remember_guide(self):
        self.prefs.setdefault("guides", {})[self.mode.get()] = bool(self.use_guide.get())
        self.guide_status()
        try:
            atomic_write_json(self.pref_path, self.prefs)
        except OSError:
            self.status("No se pudo guardar la preferencia de guía. Se aplicará a este envío.", True)

    def show_guide(self):
        preview = ctk.CTkToplevel(self.win, fg_color="#111814")
        preview.title(f"Guía editorial · {self.guide.name}")
        preview.geometry("680x540")
        preview.transient(self.win)
        preview.bind("<Escape>", lambda e: destroy_view(preview))
        preview.protocol("WM_DELETE_WINDOW", lambda: destroy_view(preview))
        body = ctk.CTkTextbox(preview, wrap="word", fg_color=CARD, font=ctk.CTkFont(size=14))
        body.pack(fill="both", expand=True, padx=16, pady=16)
        body.insert("1.0", self.guide.text)
        body.configure(state="disabled")
        ctk.CTkButton(preview, text="Cerrar", fg_color=ACCENT, command=lambda: destroy_view(preview)).pack(
            anchor="e", padx=16, pady=(0, 16)
        )
        preview.grab_set()

    def _chats(self, mode):
        """(carpeta, {nombre: archivo}, el que estaba en uso) de un modo."""
        root = self.base / chat_origin(self.store) / mode.lower()
        paths = {"Nuevo": None}
        # Al volver a transcribir, lo hablado en el proyecto sigue siendo la conversación.
        folders = self.base.glob("*/" + mode.lower()) if self.w.projects.current else [root]
        for path in sorted((p for folder in folders for p in folder.glob("chat-*.json")), key=lambda p: p.name, reverse=True):
            if not path.is_symlink() and len(path.stem) == 29:
                name = (
                    path.stem[11:13]
                    + "/"
                    + path.stem[9:11]
                    + " · "
                    + path.stem[14:16]
                    + ":"
                    + path.stem[16:18]
                    + " · "
                    + path.stem[-4:]
                )
                paths[name] = path
        last = self.prefs.get("active", {}).get(mode)
        fallback = next((k for k, v in paths.items() if v), "Nuevo") if self.w.projects.current else "Nuevo"
        return root, paths, next((k for k, v in paths.items() if v and v.name == last), fallback)

    def _turns(self, path, mode):
        chat = read_json(path)
        if chat["source"] != path.parent.parent.name or chat["mode"] != mode:
            raise ValueError("El chat no corresponde al proyecto.")
        return chat["turns"]

    def _chat(self, mode):
        """(carpeta, archivo, turnos, huella) del chat en uso. Con la ventana en ese modo, el que se ve en ella."""
        if self.win and self.mode.get() == mode:
            return self.root, self.path, self.turns, self.chat_stamp
        root, paths, name = self._chats(mode)
        path, turns = paths[name], []
        try:
            turns = self._turns(path, mode) if path else []
        except (KeyError, OSError, TypeError, ValueError):
            path = None
        return root, path, turns, stamp(path) if path else None

    def list_chats(self):
        self.root, self.paths, name = self._chats(self.mode.get())
        display = str(self.base)
        self.folder_text.configure(text=(display if len(display) < 58 else "…" + display[-57:]))
        self.chat.configure(values=list(self.paths))
        self.read_chat(name)

    def remember_draft(self):
        if self.draft_key:
            self.drafts[self.draft_key] = self.feedback.get("1.0", "end-1c")

    def read_chat(self, key):
        if self.pending is None:
            self.clear_activity()
        self.remember_draft()
        self.chat.set(key)
        self.path = self.paths[key]
        self.turns = []
        self.history.configure(state="normal")
        self.history.delete("1.0", "end")
        try:
            if self.path:
                self.turns = self._turns(self.path, self.mode.get())
            for t in self.turns:
                guide_label = " · " + (t["guide"] or "Sin guía") if "guide" in t else ""
                self.history.insert(
                    "end",
                    f"YO   ·   {t['time']}{guide_label}\n{t['feedback'] or 'Interpretar timeline'}\n\n"
                    f"{ai_agents.name(t).upper()}   ·   {t['model']} / {t['effort']}\n{t['summary']}\n\n",
                )
            if not self.turns:
                self.history.insert(
                    "end",
                    "Chat nuevo · "
                    + self.mode.get()
                    + "\n\n"
                    + {
                        "Zonas": "Arrastra en el carril ámbar y deja tus comentarios. Aquí verás las respuestas.",
                        "Podcast": "Define la duración mínima. Recibirás qué quitar y una revisión de la continuidad.",
                        "Shorts": "Esta es la búsqueda anterior. Para sacar los shorts del episodio, usa la ventana Shorts: "
                                  "pestaña IA → Shorts.",
                    }[self.mode.get()],
                )
        except (KeyError, OSError, TypeError, ValueError):
            self.path, self.turns = None, []
            self.chat.set("Nuevo")
            self.history.insert("end", "Chat incompatible. Se usará un chat nuevo.")
        self.chat_stamp = stamp(self.path) if self.path else None
        self.draft_key = (self.root, self.path)
        self.feedback.delete("1.0", "end")
        self.feedback.insert("1.0", self.drafts.get(self.draft_key, ""))
        self.history.see("end")
        self.history.configure(state="disabled")

    def fresh(self):
        self.read_chat("Nuevo")
        self.feedback.delete("1.0", "end")

    def folder(self):
        choice = filedialog.askdirectory(
            parent=self.win, initialdir=self.base if self.base.is_dir() else self.store.root
        )
        if choice:
            if self.w.projects.current:
                root = self.w.projects.current.root / "AI"
                if not Path(choice).resolve().is_relative_to(root):
                    self.status("Elige una carpeta dentro de AI para conservar los chats al duplicar.", True)
                    return
                self.base = Path(choice).resolve()
                self.prefs["chat_dir"] = str(self.base.relative_to(root))
                atomic_write_json(self.pref_path, self.prefs)
            else:
                self.base = Path(choice).resolve() / ".transcriptor" / "codex"
            self.list_chats()

    def _minimum(self):
        value = self.entries["target_seconds"].get().strip().replace(",", ".")
        try:
            t = parse_time(value) if ":" in value else float(value) * 60
            if not 0 < t <= self.store.master["media"]["duration"]:
                raise ValueError()
        except ValueError:
            raise ValueError("Indica el mínimo en min:seg dentro de la duración de la fuente.") from None
        return t

    def options(self):
        mode = self.mode.get()
        if mode == "Podcast":
            opts = {"target_seconds": self._minimum(), "editorial_pass": self.pass_name.get()}
            if self.pace:
                # Si el episodio va así, otra propuesta general devuelve las pausas que quitó la anterior.
                untouched = bool(self.w.flow.doc) and self.w.flow.pace == "none" and opts["editorial_pass"] == "General"
                opts["pauses"] = next((k for k, v in PACES.items() if v == self.pace.get()), "none" if untouched else "")
            if self.region_only.get():
                area = self.marked()
                if not area:
                    raise ValueError("En Fuente arrastra un rango en la regla antes de enviar.")
                opts["region"] = area
            return opts
        if mode == "Shorts":
            vals = {k: int(e.get()) for k, e in self.entries.items()}
            if not (
                1 <= vals["minimum_clips"] <= 100
                and 0 < vals["min_clip_seconds"] <= vals["max_clip_seconds"]
                and vals["min_clip_seconds"] <= self.store.master["media"]["duration"]
            ):
                raise ValueError("Comprueba la cantidad y la duración de los shorts frente a la fuente.")
            return vals
        return {}

    def controls(self):
        if not self.win:
            return
        state = "disabled" if self.busy else "normal"
        agent, name = self.agent, self.agent_name
        text, color = "Sin conexión", "#f1b770"
        if self.busy:
            text, color = "●  En curso", "#72d7ac"
        elif self.catalog:
            text, color = f"●  {ai_agents.ACCOUNTS[agent]} conectado", "#72d7ac"
        elif self.sign_in:
            text = "Esperando acceso"
        elif agent in self.connecting:
            text, color = "Conectando…", MUTED
        elif agent in self.signed_out:
            text = "Sin sesión"
        self.connection.configure(text=text, text_color=color)
        if self.sign_in or agent in self.signed_out:
            self.models.grid_remove()
            self.access.grid()
            self.access_text.configure(
                text="Aprueba el acceso en el navegador y vuelve aquí." if self.sign_in
                else f"Usa tu suscripción de {ai_agents.ACCOUNTS[agent]} desde Transcriptor.")
            self.access_btn.configure(
                text="Cancelar" if self.sign_in else f"Iniciar sesión en {ai_agents.ACCOUNTS[agent]}")
        else:
            self.access.grid_remove()
            self.models.grid()
        for widget in (
            self.agents,
            self.mode,
            self.model,
            self.effort,
            self.memory,
            self.folder_button,
            self.chat,
            self.new_chat,
            self.refresh,
            self.use_guide,
            self.feedback,
            *self.entries.values(),
        ):
            widget.configure(state=state)
        if self.mode.get() == "Podcast":
            self.pass_name.configure(state=state)
            self.region_only.configure(state=state)
            if self.pace:
                self.pace.configure(state=state)
        self.guide_button.configure(state="normal" if self.guide else "disabled")
        self.export_btn.configure(state=state if self.mode.get() != "Zonas" else "disabled")
        self.versions.configure(state=state)
        self.send_btn.configure(
            text="Cancelar" if self.busy else f"Enviar a {name}  ⌘↵",
            state="normal" if self.busy or self.catalog else "disabled",
        )

    def set_agent(self, name):
        """El conmutador de la ventana."""
        agent = next(key for key, value in ai_agents.NAMES.items() if value == name)
        if agent == self.agent or self.busy:
            return
        try:
            self.use(agent)
        except OSError:
            self.status("No se pudo guardar el agente elegido. Se usará en esta ventana.", True)

    def use(self, agent):
        """Elige el agente del proyecto, con la ventana abierta o cerrada, y lo guarda. Lanza ValueError si no se puede
        y OSError si no se guardó.

        Conserva el chat, el borrador abierto y las opciones del modo."""
        if agent not in ai_agents.TRANSPORTS:
            raise ValueError("Elige Codex o Claude.")
        if self.busy:
            raise ValueError("Espera a que termine el trabajo en curso.")
        if not self.ready():
            raise ValueError("Primero procesa las pistas de voz o abre un proyecto.")
        if not self.win:
            self._attach()
        elif self.store is not self.w.layers.store:
            raise ValueError("Vuelve a abrir la conversación.")
        changed = agent != self.agent
        if self.win and changed:
            self.cancel_sign_in()
        self.agent = self.prefs["agent"] = agent  # Se anota aunque ya fuera ese: puede que nadie lo hubiera elegido.
        if self.win and changed:
            self.auto = False
            self.agents.set(self.agent_name)
            self.guide_status()
            if self.catalog:
                self.connected()
            else:
                self.connect()
            self.review.renamed()
        atomic_write_json(self.pref_path, self.prefs)

    def connect(self, *, cancel=None):
        """Con `cancel`, antes de pedir los modelos espera a que apruebes el acceso en el navegador."""
        agent = self.agent
        if agent in self.connecting:
            self.controls()
            return
        self.connecting.add(agent)
        self.signed_out.discard(agent)
        self.catalogs.pop(agent, None)
        self.sign_in = cancel
        for menu, text in ((self.model, LOADING), (self.effort, "Auto")):
            menu.configure(values=[text])
            menu.set(text)
        self.controls()

        def work():
            transport = ai_agents.TRANSPORTS[agent]
            try:
                if cancel:
                    transport.login(cancel)
                result = {"catalog": transport.models()}
            except Exception as error:
                result = {"error": str(error), "signed_out": isinstance(error, LoginRequired)}
            self.w.events.put(dict(tipo="codex_models", agent=agent, **result))

        threading.Thread(target=work, daemon=True).start()

    def toggle_sign_in(self):
        if self.sign_in:
            self.cancel_sign_in()
        else:
            self.connect(cancel=threading.Event())

    def cancel_sign_in(self):
        if self.sign_in:
            self.sign_in.set()
            self.sign_in = None

    def models_ready(self, event):
        agent = event["agent"]
        self.connecting.discard(agent)
        self.catalogs[agent] = event.get("catalog", {})
        (self.signed_out.add if event.get("signed_out") else self.signed_out.discard)(agent)
        if agent == self.agent:
            self.sign_in = None
        if not self.win or agent != self.agent:
            return
        if self.catalog:
            self.guide_status()
            self.connected()
            return
        self.auto = False
        self.controls()
        self.status(event["error"], True)
        if self.review.frame:
            self.review.notify(event["error"])

    def connected(self):
        self.model.configure(values=list(self.catalog))
        model = self.choice().get("model")
        if model and model not in self.catalog:
            self.message.configure(text="Tu modelo anterior no aparece en la cuenta. Revisa la selección.")
        self.model.set(model if model in self.catalog else next(iter(self.catalog)))
        self.set_model(self.model.get())
        self.controls()
        if self.auto:
            self.auto = False
            if (
                self.mode.get() == "Zonas"
                and self.prefs.get("zones_enabled")
                and not self.feedback.get("1.0", "end-1c").strip()
                and model == self.model.get()
                and self.effort.get() == self.choice().get("effort")
            ):
                self.send()

    def set_model(self, model):
        if model not in self.catalog:
            return
        levels = self.catalog[model]
        self.effort.configure(values=levels)
        saved = self.choice()
        previous = saved.get("effort") if model == saved.get("model") else None
        self.effort.set(previous if previous in levels else levels[0])

    def pick_model(self, model):
        self.set_model(model)
        self.keep_model()

    def keep_model(self, _level=None):
        """Lo elegido en la ventana vale sin enviar nada: «Preparar episodio» pide los cortes con ello."""
        if self.model.get() in self.catalog:
            self.choice().update(model=self.model.get(), effort=self.effort.get())
            self._keep()

    def keep_minimum(self):
        """También la duración mínima, si se ha escrito otra y cabe en el episodio."""
        entry = self.entries.get("target_seconds")
        if entry and entry.get() != self.typed:
            with suppress(ValueError):
                self.prefs["target_seconds"], self.typed = self._minimum(), entry.get()
                self._keep()

    def _keep(self):
        try:
            atomic_write_json(self.pref_path, self.prefs)
        except OSError:
            self.status("No se pudo guardar lo elegido. Se usará en esta ventana.", True)

    def current_master(self):
        # When a project folder is moved, use the verified active sequence for CEP
        # while preserving the original master digest used by chats and layers.
        master = self.w.voices.master
        if self.w.projects.current:
            return {**master, "media": {**master["media"], "path": self.w.info["path"]}}
        return master

    def send(self, *, repair=None):
        """Lo que hay en la ventana. Los demás pedidos entran por `propose`, `recheck` y `revise`."""
        if self.busy:
            # El segundo clic de un doble clic llega cuando el botón ya dice Cancelar.
            if time.monotonic() - self.sent > DOUBLE_CLICK:
                self.w.activity.request_cancel()
            return
        try:
            self._free()
            if not self.catalog:
                raise ValueError(f"Conecta {self.agent_name} antes de enviar.")
            mode = self.mode.get()
            parent = repair["parent"] if repair else None
            if mode == "Zonas" and not (self.w.editor.reg and self.w.editor.reg.marcas):
                raise ValueError("Primero arrastra una región en el carril Zonas IA.")
            feedback = self.feedback.get("1.0", "end-1c").strip()
            if repair:
                feedback = repair.get("feedback") or RECHECK
            self._launch(
                mode, parent["turn"]["options"] if parent else self.options(), agent=self.agent,
                model=self.model.get(), effort=self.effort.get(), feedback=feedback,
                guided=parent["turn"].get("guide") if parent else self.use_guide.get(),
                memory=self.memory.get(), repair=repair, typed=not repair,
            )
            self.sent = time.monotonic()
        except Exception as error:
            if repair:
                self.review.notify(explain(error))
            else:
                self.status(explain(error), True)

    def propose(self, options, *, agent, model, effort, pauses=None, findings=None, instruction="", on_done,
                origin="persona"):
        """Pide una propuesta de Podcast sin abrir la ventana, por el mismo camino que `send`.

        on_done(borrador | None, error | None) se llama una sola vez en Tk, también si no puede empezar, si falta
        la cuenta o si se cancela. Con los dos, el borrador es lo que dio tiempo a guardar antes de cancelar.
        `findings` es lo que señalaron otros lectores. Con `origin="agente"` no toca el chat ni las preferencias de
        la persona, y si no puede empezar lanza ValueError en el acto, igual que los tres siguientes."""
        self._order(on_done, origin, lambda: self._launch(
            "Podcast", self._podcast_options(options, pauses), agent=agent, model=model, effort=effort,
            feedback=instruction.strip(), pauses=pauses, findings=findings, on_done=on_done, origin=origin))

    def recheck(self, draft, on_done, *, choice=None, origin="persona"):
        """Repite solo la revisión de continuidad, con quien hizo esa versión o con el agente, modelo y razonamiento de `choice`."""
        self._order(on_done, origin, lambda: self._continue(draft, on_done, RECHECK, choice, origin, recheck=True))

    def revise(self, draft, feedback, on_done, *, choice=None, origin="persona"):
        """Pide una corrección con texto. El agente puede tocar cualquier recorte, menos lo que ajustó el usuario."""
        def start():
            text = feedback.strip()
            if not text:
                raise ValueError("Escribe qué quieres cambiar en la propuesta.")
            self._continue(draft, on_done, text, choice, origin, feedback=text, target="all")

        self._order(on_done, origin, start)

    def amend(self, draft, answer, on_done, *, choice=None, origin="agente"):
        """Guarda otra versión con la respuesta de quien dirige. Solo se consulta la continuidad, si cambia lo que se dice."""
        self._order(on_done, origin, lambda: self._continue(draft, on_done, "", choice, origin, answer=answer,
                                                            target="all"))

    def _order(self, on_done, origin, start):
        """Un pedido de la persona que no puede empezar termina por el mismo sitio que los demás."""
        try:
            self._free()
            start()
        except (OSError, ValueError) as error:
            if origin == "agente":  # Esperar al evento le costaría un turno.
                raise ValueError(explain(error)) from error
            self.w.events.put({"tipo": "codex_done", "refused": on_done, "error": explain(error)})

    def _continue(self, draft, on_done, request, choice, origin, **repair):
        turn = draft["turn"]
        self._launch(
            "Podcast", turn["options"], feedback=request, guided=turn.get("guide"), on_done=on_done, origin=origin,
            repair={"parent": draft, "edits": self.review.edits_for(draft), **repair},
            **(choice or {"agent": ai_agents.known(turn.get("agent")), "model": turn["model"], "effort": turn["effort"]}),
        )

    def _podcast_options(self, options, pauses):
        """Comprueba lo que en la ventana garantizan sus controles."""
        options = {"editorial_pass": "General", **options}
        total, target = self.w.layers.store.master["media"]["duration"], options.get("target_seconds")
        if type(target) not in (int, float) or not 0 < target <= total:
            raise ValueError("Indica una duración mínima en segundos que quepa en el episodio.")
        if options["editorial_pass"] not in edit.PASSES:
            raise ValueError("Esa pasada no existe. Elige " + ", ".join(edit.PASSES) + ".")
        if options.get("pauses") and options["pauses"] not in (*PACES, "none"):
            raise ValueError("Ese ritmo no existe. Elige " + ", ".join((*PACES, "none")) + ".")
        if pauses:
            options["pauses"] = options.get("pauses") or pauses["pace"]
        return options

    def _free(self):
        w = self.w
        if self.busy or w.processing or (w.worker and w.worker.is_alive()):
            raise ValueError("Espera a que termine el trabajo en curso.")
        if not self.ready() or not w._master_path():
            raise ValueError("Primero procesa las pistas de voz o abre un proyecto.")
        if self.win and self.store is not w.layers.store:
            raise ValueError("Vuelve a abrir la conversación.")

    @staticmethod
    def _offered(catalog, agent, model, effort):
        """El nombre exacto con el que la cuenta ofrece ese modelo, que puede llevar fecha o [1m]."""
        exact = claude_local.variant(catalog, model)
        if effort not in catalog.get(exact, []):
            raise ValueError(f"Tu cuenta de {ai_agents.NAMES[agent]} no ofrece {model} con razonamiento {effort}. "
                             "Elige otro modelo.")
        return exact

    def _launch(self, mode, options, *, agent, model, effort, feedback, guided=True, memory=None, repair=None,
                pauses=None, findings=None, on_done=None, typed=False, origin="persona"):
        """El único camino de un pedido. Lanza ValueError si no puede empezar. Si empieza, acaba en `_finish`.

        Con `typed`, lo que se envía es el texto de la ventana, y se borra al enviarlo. Lo que pide el agente no lleva
        el chat de la persona ni cambia lo que ella tiene elegido."""
        w = self.w
        self._free()
        if agent not in ai_agents.TRANSPORTS:
            raise ValueError("Elige Codex o Claude.")
        parent, mine = repair["parent"] if repair else None, origin == "persona"
        if not self.win:
            self._attach()
        elif self.mode.get() != mode:
            self.select(mode)
        if mine and self.agent != agent:
            self.agent = agent
            if self.win:
                self.agents.set(self.agent_name)
        name, known = ai_agents.NAMES[agent], self.catalogs.get(agent)
        if known:
            model = self._offered(known, agent, model, effort)
        # Una guía ilegible solo impide el pedido si se iba a usar.
        guided = guided and (parent or self.prefs.get("guides", {}).get(mode, True))
        guide = edit.load_guide(mode) if mode in edit.GUIDES and guided else None
        memory = memory or self.prefs.get("memory", "Últimas 4")
        n = CONTEXT[memory]
        root, active, turns, seen = self._chat(mode)
        history = [] if not mine else turns if n is None else turns[-n:] if n else []
        path = active or new_chat_path(root)
        if any(p.is_symlink() for p in (path.parent, path.parent.parent, self.base, self.base.parent)):
            raise ValueError("Selecciona una carpeta local sin enlaces simbólicos para los chats.")
        make_folder(path.parent, 0o700)
        if mine and not repair and stamp(path) != seen:
            raise ValueError("Otra ventana cambió el chat. Vuelve a seleccionarlo.")
        if mine and (self.win or not repair):
            self._remember(mode, options, memory, model, effort)
        store = self.store.detached()
        store.master = self.current_master()
        timeline, cuts = copy.deepcopy(w.layers.all()), copy.deepcopy(w.trims)
        turn = {
            "time": datetime.now().strftime("%d/%m %H:%M"),
            "agent": agent,
            "model": model,
            "effort": effort,
            "feedback": feedback,
            "options": options,
        }
        if mode in edit.GUIDES:
            turn["guide"] = guide.name if guide else None
        if not mine:
            turn["origin"] = origin
        request = None
        if mode == "Podcast":
            metadata = {
                "turn": turn, "basis": self.basis(), "said": self.said,
                "chat": parent["chat"] if parent else path.name,
                "chat_stamp": parent["chat_stamp"] if parent else seen,
            }
            bases = self.bases()
            if parent and self.compatible(parent):
                bases.add(parent["basis"])
            request = podcast.Request(self.archive(), metadata, bases=frozenset(bases), pauses=pauses, findings=findings,
                                      **(repair or {}))
        self.pending = {
            "signature": None if request else signature(w),
            "mode": mode,
            "path": path,
            "stamp": seen,
            "turns": turns[:],
            "turn": turn,
            "repair": repair,
            "on_done": on_done,
            "typed": typed,
            "origin": origin,
        }
        measured = self.store.root / "views" / MEASURED
        self.busy = True
        if typed:
            self.drafts.pop(self.draft_key, None)
        self._show_live(mode, options, name)

        def progress(update):
            w.events.put({"tipo": "codex_progress", "update": update, "when": time.monotonic()})

        def work():
            try:
                if not known:
                    catalog = ai_agents.TRANSPORTS[agent].models()
                    w.events.put({"tipo": "codex_models", "agent": agent, "catalog": catalog})
                    turn["model"] = self._offered(catalog, agent, model, effort)
                if request:
                    if options.get("pauses") in PACES and not parent and not request.pauses:
                        import pause_analysis

                        request.pauses = pause_analysis.load(measured, store.master)
                        if not request.pauses:
                            progress(Update("revision", "Las voces o el audio han cambiado desde que se midieron las "
                                                        "pausas. Esta propuesta no las toca."))
                    draft = request.run(store, timeline, cuts, history, path.parent, w.cancel, progress, guide)
                    event = {"proposal": draft}
                else:
                    doc, summary, count = edit.interpret(
                        store, timeline, cuts, mode, options, history, feedback,
                        path.parent, turn["model"], effort, w.cancel, progress, guide=guide, agent=agent,
                    )
                    event = {"doc": doc, "summary": summary, "count": count}
            except Exception as error:
                event = {"error": explain(error), "signed_out": isinstance(error, LoginRequired)}
            w.events.put(dict(tipo="codex_done", **event))

        # Changing versions and replacing ActivityFeed can leave cyclic Tk references.
        gc.collect()
        w._background(work, label="codex")
        self.tick()

    def _remember(self, mode, options, memory, model, effort):
        if self.w.projects.current:
            self.prefs.pop("folder", None)
        else:
            self.prefs["folder"] = str(self.base)
        self.prefs.update(mode=mode, agent=self.agent, memory=memory)
        self.choice().update(model=model, effort=effort)
        if mode == "Zonas":
            self.prefs["zones_enabled"] = True
        if mode == "Podcast":
            self.prefs.update({k: v for k, v in options.items() if k != "region"})
        if mode == "Shorts":
            self.prefs.update(limits=options)
        atomic_write_json(self.pref_path, self.prefs)

    def _show_live(self, mode, options, name):
        if not self.win:
            return
        self.review.hide()
        self.clear_activity()
        self.live = ActivityFeed(self, mode, options, name)
        self.live_button.pack(side="right", padx=12, pady=(8, 3))
        self.show_activity(True)
        self.controls()

    def tick(self):
        if self.busy and self.live:
            self.live.tick()

    def event(self, event):
        if event["tipo"] == "codex_models":
            self.models_ready(event)
        elif event["tipo"] == "codex_progress":
            if self.busy and not self.w.cancel.is_set():
                self._progress(event["update"], event["when"])
        elif "refused" in event:
            self.status(event["error"], True)
            event["refused"](None, event["error"])
        else:
            self._finish(event)

    def _progress(self, update, when):
        if self.live:
            self.live.append(update, when)
        elif update.kind in PHASES:
            name, text = ai_agents.NAMES[self.pending["turn"]["agent"]], update.text.partition("\n")[0]
            self.w.pipeline_title.configure(text=f"{name} · {PHASES[update.kind]}")
            self.w.editor.status(f"{name} · {text}")
            self.w._append_log(f"{name} · {text}")

    def _finish(self, event):
        """Por aquí pasa el final de cualquier pedido, salga bien, falle o se cancele."""
        w, pending = self.w, self.pending
        agent, draft, error = pending["turn"]["agent"], None, None
        self.busy = False
        if event.get("signed_out"):
            # La sesión caducó durante el pedido. El acceso vuelve a ofrecerse en la misma ventana.
            self.catalogs.pop(agent, None)
            self.signed_out.add(agent)
        self.controls()
        try:
            with w.layers.history.by(pending["origin"]):  # Llega en un evento posterior a la orden.
                draft = self._deliver(event, pending)
                if draft and pending["typed"]:
                    w.flow.sent(pending["turn"]["options"])
            if draft and w.cancel.is_set():
                error = "Revisión cancelada. El borrador está guardado."
        except Exception as problem:
            error = explain(problem) or "El pedido no terminó."
            if self.live:
                self.live.append(Update("error", error), time.monotonic())
                self.show_activity(False)
            label = "Revisión cancelada" if w.cancel.is_set() else "Error · Ver registro"
            w.pipeline_title.configure(text=f"{ai_agents.NAMES[agent]} · {label}", text_color="#f1b770")
            self.status(error, True)
            if self.win and pending["repair"]:
                self.review.show()
                self.review.notify(error)
        finally:
            self.pending = None
            w._background_done()
        if pending["on_done"]:
            pending["on_done"](draft, error)

    def _deliver(self, event, pending):
        """Enseña el borrador, o guarda en su carril lo que respondió el agente."""
        w = self.w
        if self.store is None or self.store is not w.layers.store:
            raise ValueError("Cambió el proyecto durante el pedido. La respuesta no se aplica aquí.")
        if "proposal" in event:
            draft = event["proposal"]
            if self.win and pending["typed"] and draft["status"] in ("warning", "approved"):
                self.feedback.delete("1.0", "end")
            self.review.receive(draft)
            return draft
        if w.cancel.is_set():
            raise InterruptedError("Revisión cancelada.")
        if "error" in event:
            raise ValueError(event["error"])
        mode, path = pending["mode"], pending["path"]
        if pending["signature"] != signature(w) or stamp(path) != pending["stamp"]:
            raise ValueError("Cambió el proyecto o el chat. Se descartó la respuesta antigua.")
        doc = event["doc"]
        w.layers.transact(
            "propuesta de " + ai_agents.name(pending["turn"]), ["layer:" + doc["layer_id"]], lambda: self.store.save(doc)
        )
        report = f"{len([i for i in doc['items'] if i['state'] != 'disabled'])} propuestas activas"
        if mode == "Shorts":
            active = [i for i in doc["items"] if i["state"] != "disabled"]
            lengths = [sum(r["t_fin"] - r["t_ini"] for r in item["ranges"]) for item in active]
            report = f"{len(active)} de {doc['limits']['minimum_clips']} shorts · " + ", ".join(
                f"{x:.2f} s" for x in lengths[:6]
            )
        w.layers._after_write()
        self._record(pending, event["summary"], report)
        return None

    def _record(self, pending, summary, report, lasts="", cut=True):
        """Lo anota en el chat y dice qué ha pasado. Al aplicar un borrador, `lasts` es lo que dura el episodio y `cut`,
        si tiene algún corte: la persona puede haberlos conservado todos."""
        mode, path = pending["mode"], pending["path"]
        name = ai_agents.name(pending["turn"])
        done = "Cortes aplicados" if cut else "Sin cortes"
        self.w.pipeline_title.configure(text=f"{done} · {lasts}" if lasts else f"{name} · {report}", text_color="#98daba")
        if self.live:
            self.live.append(Update("success", "Timeline actualizado · " + report), time.monotonic())
            self.show_activity(False)
        turn = dict(pending["turn"], summary=summary + "\n" + report)
        try:
            if stamp(path) != pending["stamp"] or path.is_symlink():
                raise ValueError("Cambió la conversación.")
            atomic_write_json(path, {"source": path.parent.parent.name, "mode": mode, "turns": pending["turns"] + [turn]})
            self.prefs.setdefault("active", {})[mode] = path.name
            atomic_write_json(self.pref_path, self.prefs)
            if self.win:
                if mode != "Podcast":
                    self.feedback.delete("1.0", "end")
                self.list_chats()
            self.status(f"{done} · el episodio dura {lasts}. {'Míralo en Con cortes. ' * cut}⌘Z lo deshace." if lasts else
                        f"{name} · {report}. Revisa el timeline. ⌘Z deshace esta ronda.")
        except (OSError, ValueError):
            self.status("Timeline actualizado. No se pudo guardar el historial del chat.", True)

    def record_podcast(self, draft, doc):
        # Only append to the original chat when it is still the selected revision.
        if not self.win:
            self._attach()
        root, path, turns, now = self._chat("Podcast")
        saved = tuple(draft["chat_stamp"]) if draft["chat_stamp"] else None
        same = path and path.name == draft["chat"] and now == saved
        length = podcast.duration(doc)
        report = "Duración final · " + format_time(length).removeprefix("00:")
        self.prefs["target_seconds"] = doc["target_seconds"]  # Aplicar una versión anterior vuelve a la suya.
        if self.win and self.mode.get() == "Podcast":
            target = self.entries["target_seconds"]
            target.delete(0, "end")
            target.insert(0, format_time(doc["target_seconds"]).removeprefix("00:").removesuffix(".000"))
        summary = podcast.saved_result(draft)["summary"]
        if draft.get("reply"):
            summary += "\nÚltima revisión · " + draft["reply"]
        # Mientras se anota, sigue siendo este pedido: su actividad se puede volver a leer.
        self.pending = {
            "turn": draft["turn"], "mode": "Podcast", "turns": turns if same else [],
            "path": path if same else new_chat_path(root), "stamp": saved if same else None,
        }
        try:
            self._record(self.pending, summary, report, clock(int(length))[:-2], any(c["enabled"] for c in doc["cuts"]))
        finally:
            self.pending = None

    def write_cuts(self, doc):
        """Guarda los recortes por su camino. Quien llama lo envuelve en una transacción del historial."""
        w = self.w
        trims.save_document(w.trims_path, doc)
        w.trims = doc
        w._review_stale = True
        w._reindex_trims()
        w._refresh_trims_status()

    def _commit_cuts(self, doc, label):
        self.w.layers.transact(label, ["trims"], lambda: self.write_cuts(doc))

    def export_timeline(self):
        w = self.w
        if not w.projects.ready():
            return
        folder = w.projects.exports("IA") or Path(w.info["path"]).parent
        try:
            make_folder(folder)
        except OSError:
            folder = Path.home()
        filename = filedialog.asksaveasfilename(
            parent=w.f.winfo_toplevel(), title="Exportar timeline de fuente para IA",
            initialdir=folder, initialfile="Timeline-IA.md", defaultextension=".md",
            filetypes=[("Markdown", "*.md")],
        )
        if not filename:
            return
        if Path(filename).suffix.lower() != ".md":
            self.status("Guarda el timeline para IA como archivo .md.", True)
            return
        self._timeline_file(destination=Path(filename))

    def import_timeline(self, proposal):
        self._timeline_file(proposal=proposal)

    def _timeline_file(self, *, destination=None, proposal=None):
        w = self.w
        if not w.projects.ready():
            return
        try:
            before = None if destination else signature(w)
            store = copy.copy(w.layers.store)
            store.master = w.voices.master
            trims_path = w.trims_path
            zones = next((layer["items"] for layer in w.layers.all() if layer["layer_id"] == "autor"), [])
            zones, cuts = copy.deepcopy((zones, w.trims))
        except (ValueError, OSError) as error:
            self.status(explain(error), True)
            return

        def work():
            timeline = timeline_ai.Timeline(store, zones, cuts)
            if destination:
                if w.cancel.is_set():
                    raise InterruptedError("Exportación cancelada.")
                atomic_write_text(destination, timeline.markdown())
                w.events.put({"tipo": "ai_timeline_done", "path": destination})
            else:
                doc = timeline.propose(proposal)
                saved = trims.load_document(trims_path)
                if (saved is not None and saved != timeline.cuts) or (saved is None and cuts["revision"]):
                    raise ValueError("Otro editor cambió los recortes. Abre el proyecto de nuevo antes de importar.")
                w.events.put({"tipo": "ai_timeline_done", "doc": doc,
                              "signature": before, "count": len(proposal["cuts"])})

        w._background(work, label="export:timeline-ai" if destination else "import:timeline-ai")

    def timeline_done(self, event):
        w = self.w
        w._background_done()
        if "path" in event:
            self.status(f"Timeline para IA guardado · {event['path']}")
            return
        try:
            if w.cancel.is_set():
                self.status("Importación cancelada.")
                return
            if event["signature"] != signature(w):
                raise ValueError("El proyecto cambió durante la importación. Vuelve a exportar el timeline.")
            w._last_import_error = None
            if not event["count"]:
                self.status("La respuesta no propone recortes.")
                return
            self._commit_cuts(event["doc"], "Importar timeline para IA")
            w.layers._after_write()
            self.status(f"Timeline IA · Revisar · {event['count']} recortes desactivados. "
                        "Selecciona uno y pulsa E para aceptarlo.")
        except (OSError, ValueError) as error:
            self.status(explain(error), True)

    def export(self):
        try:
            if (
                self.store is not self.w.layers.store
                or self.busy
                or (self.w.worker and self.w.worker.is_alive())
            ):
                raise ValueError("Espera a que termine la operación o vuelve a abrir la conversación.")
            mode, master = self.mode.get(), self.current_master()
            opts = self.options()
            if mode == "Podcast":
                plan = cep.podcast(master, self.w.trims, opts["target_seconds"])
                suffix = ".cuts.json"
            else:
                layer = self.store.layers.get("codex-shorts")
                if (
                    not layer
                    or layer.get("deleted")
                    or layer.get("source_master_digest") != self.store.source_digest
                ):
                    raise ValueError("Faltan shorts de este proyecto.")
                plan = cep.shorts(master, layer, opts)
                suffix = ".shorts.json"
            path = filedialog.asksaveasfilename(
                parent=self.win,
                title="Exportar para Premiere",
                initialdir=str(self.w.projects.exports("Premiere") or self.store.root.parent),
                initialfile=Path(plan["source_name"]).stem + suffix,
                defaultextension=".json",
                filetypes=[("JSON", "*.json")],
            )
            if not path:
                return
            path = Path(path).resolve()
            if (
                path.suffix.lower() != ".json"
                or path.is_relative_to(self.store.root.resolve())
                or path.name.endswith((".marcas.json", ".editorial.master.json", ".proposed.json"))
                or path == Path(master["media"]["path"]).resolve()
                or path == app_paths.CONFIG_FILE.resolve()
            ):
                raise ValueError(
                    "Guarda un JSON fuera de la carpeta editorial y de los documentos del proyecto."
                )
            atomic_write_json(path, plan)
            rows = (self.w.info or {}).get("sequence", {}).get("tracks", [])
            note = lost = ""
            # Uno corto pegado a otro viaja dentro de él. Solo falta el que está suelto.
            sent = trims.merge_intervals((c["start"], c["end"]) for c in plan.get("cuts", ()))
            active = trims.enabled_intervals(self.w.trims) if mode == "Podcast" else []
            short = sum(not edit.intersects(sent, *cut) for cut in active)
            if short:
                lost = f" sin {short} corte{'s' * (short > 1)} de menos de dos fotogramas, que el panel no admite,"
            if any(r.get("offset") or r.get("scale", 1) != 1 for r in rows):
                note = " · Usa la misma sincronía en Premiere. El JSON contiene los cortes en tiempo de secuencia."
            self.status(f"JSON de {mode} guardado{lost} en {path}{note}")
        except Exception as error:
            self.status(explain(error), True)
