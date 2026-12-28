"""Coordinación del editor multipista, proyectos y trabajos de Automático."""
from __future__ import annotations

import copy
import queue
import sys
import threading
import time
import tkinter
from bisect import bisect_right
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

import codex_podcast
import dialogs
import editorial_chunks
import editorial_layers
import editorial_pipeline
import editorial_trims
import hardware
import media_sequence
import medios
import podcast_export
import timeline_ai
from editorial_io import explain, format_time, keep_aside, parse_time, read_json
from editor_medios import EditorMedios
from inspector.activity import Activity
from inspector.components import enabled, lead
from inspector.panel import Inspector
from inspector.state import Availability
from inspector.theme import ACCENT, ACCENT_HOVER, BG, BORDER, ERROR, MUTED, SUCCESS, SURFACE, SURFACE_RAISED, TEXT, WARNING


class ChunkReviewDialog(ctk.CTkToplevel):
    def __init__(self, parent, master_path: Path, on_saved=None, *, master=None, document=None):
        super().__init__(parent)
        self.master_path = master_path
        self.root_path = master_path.parent
        self.on_saved = on_saved
        self.editorial_master = master if master is not None else read_json(master_path)
        self.document = document if document is not None else read_json(self.root_path / "views" / "chunks.json")
        self.rows: list[dict] = []
        self.title("Revisar bloques")
        self.geometry("920x520")
        self.minsize(760, 420)
        self.configure(fg_color=BG)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text="Chunks macro", text_color=TEXT,
                     font=ctk.CTkFont(size=20, weight="bold")).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(header, text="Los límites son continuos y cubren toda la timeline.",
                     text_color=MUTED).grid(row=1, column=0, sticky="w")
        planner = self.document.get("planner", "desconocido")
        ctk.CTkLabel(header, text=f"Planificador: {planner}", text_color=ACCENT,
                     font=ctk.CTkFont(size=10, weight="bold")).grid(
                         row=2, column=0, sticky="w", pady=(3, 0))

        body = ctk.CTkScrollableFrame(self, fg_color=SURFACE, border_width=1,
                                      border_color=BORDER)
        body.grid(row=1, column=0, sticky="nsew", padx=18, pady=8)
        body.grid_columnconfigure(1, weight=1)
        for column, label in enumerate(("ID", "Título", "Inicio", "Final", "Confianza")):
            ctk.CTkLabel(body, text=label.upper(), text_color=MUTED,
                         font=ctk.CTkFont(size=10, weight="bold")).grid(
                             row=0, column=column, sticky="w", padx=8, pady=(8, 5))
        for index, chunk in enumerate(self.document["chunks"], 1):
            grid_row = index * 2 - 1
            ctk.CTkLabel(body, text=chunk["chunk_id"], text_color=TEXT).grid(
                row=grid_row, column=0, sticky="w", padx=8, pady=6)
            title = ctk.CTkEntry(body)
            title.insert(0, chunk["title"])
            title.grid(row=grid_row, column=1, sticky="ew", padx=8, pady=6)
            start = ctk.CTkEntry(body, width=128)
            start.insert(0, format_time(chunk["t_ini"]))
            start.grid(row=grid_row, column=2, padx=8, pady=6)
            end = ctk.CTkEntry(body, width=128)
            end.insert(0, format_time(chunk["t_fin"]))
            end.grid(row=grid_row, column=3, padx=8, pady=6)
            confidence = ctk.CTkEntry(body, width=72)
            confidence.insert(0, str(chunk.get("confidence", 0.0)))
            confidence.grid(row=grid_row, column=4, padx=8, pady=6)
            if index == 1:
                start.configure(state="disabled")
            if index == len(self.document["chunks"]):
                end.configure(state="disabled")
            self.rows.append({"title": title, "start": start, "end": end,
                              "confidence": confidence})

            explanation = " · ".join(filter(None, (chunk.get("summary"),
                chunk.get("end_reason"), " / ".join(chunk.get("warnings") or []))))
            if explanation:
                ctk.CTkLabel(body, text=explanation, text_color=MUTED, wraplength=780,
                             anchor="w", justify="left").grid(
                                 row=grid_row + 1, column=0, columnspan=5,
                                 sticky="ew", padx=8, pady=(0, 8))

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=18, pady=(8, 16))
        footer.grid_columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(footer, text="", text_color="#e6b85c")
        self.status.grid(row=0, column=0, sticky="w")
        ctk.CTkButton(footer, text="Cancelar", width=92, fg_color=SURFACE_RAISED,
                      hover_color="#2a322d", command=self.destroy).grid(row=0, column=1, padx=6)
        self.save_button = ctk.CTkButton(footer, text="Guardar límites", width=132, fg_color=ACCENT,
                                         hover_color=ACCENT_HOVER, command=self._save)
        self.save_button.grid(row=0, column=2, padx=(6, 0))
        self.transient(parent.winfo_toplevel())
        self.grab_set()

    def _save(self):
        try:
            chunks = []
            previous_end = 0.0
            duration = float(self.editorial_master["media"]["duration"])
            for index, (chunk, row) in enumerate(zip(self.document["chunks"], self.rows)):
                start = 0.0 if index == 0 else parse_time(row["start"].get())
                end = duration if index == len(self.rows) - 1 else parse_time(row["end"].get())
                if index and abs(start - previous_end) > 0.011:
                    raise ValueError(f"{chunk['chunk_id']}: el inicio debe coincidir con el final anterior")
                copy = {**chunk, "title": row["title"].get().strip() or chunk["chunk_id"],
                        "t_ini": start, "t_fin": end,
                        "confidence": float(row["confidence"].get())}
                chunks.append(copy)
                previous_end = end
            document = {**self.document, "planner": "manual-review", "chunks": chunks}
        except Exception as error:
            self.status.configure(text=str(error))
            return
        self.save_button.configure(state="disabled")
        self.status.configure(text="Validando y guardando…")
        result = queue.Queue()
        def work():
            try:
                with editorial_pipeline._RunLock(self.root_path / ".work"):
                    current_master = read_json(self.master_path)
                    saved = editorial_chunks.snap_plan_to_safe_boundaries(document, current_master)
                    editorial_chunks.apply_plan(self.root_path, self.master_path, saved,
                                                 persist_selection=True)
                result.put(None)
            except Exception as error:
                result.put(explain(error))
        def poll():
            try:
                error = result.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            if error:
                self.status.configure(text=error)
                self.save_button.configure(state="normal")
            else:
                if self.on_saved:
                    self.on_saved()
                self.destroy()
        threading.Thread(target=work, daemon=True).start()
        self.after(100, poll)


class ResumeDialog(ctk.CTkToplevel):
    """Ya hay algo transcrito: `resume` aprovecha lo que vale, `rebuild` empieza de cero y None no hace nada."""

    def __init__(self, parent, complete):
        super().__init__(parent)
        self.choice = None
        heading, text, resume, rebuild = (
            ("El episodio ya está transcrito",
             "Puedes repetir solo lo que haya cambiado o transcribirlo todo otra vez.",
             "Solo lo que cambió", "Todo otra vez") if complete else
            ("La transcripción se quedó a medias", "Puedes seguir donde se quedó o empezar de cero.",
             "Seguir", "Empezar de cero"))
        self.title("Transcripción")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        ctk.CTkLabel(self, text=heading, text_color=TEXT, font=ctk.CTkFont(size=16, weight="bold"),
                     anchor="w").pack(fill="x", padx=20, pady=(18, 4))
        ctk.CTkLabel(self, text=text, text_color=MUTED, wraplength=500, justify="left",
                     anchor="w").pack(fill="x", padx=20)
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=(14, 18))
        for label, choice, color, hover in ((resume, "resume", ACCENT, ACCENT_HOVER),
                                            (rebuild, "rebuild", "#7a3b3b", "#8f4646"),
                                            ("Cancelar", None, SURFACE_RAISED, BORDER)):
            ctk.CTkButton(buttons, text=label, height=34, width=160, fg_color=color, hover_color=hover,
                          command=lambda c=choice: self._pick(c)).pack(side="left", padx=(0, 8))
        self.protocol("WM_DELETE_WINDOW", lambda: self._pick(None))
        self.bind("<Escape>", lambda _e: self._pick(None))
        self.transient(parent.winfo_toplevel())

    def _pick(self, choice):
        self.choice = choice
        self.destroy()

    def ask(self):
        self.update_idletasks()
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.choice


def read_master(path):
    """La transcripción guardada. Si no se puede leer, dice cómo rehacerla."""
    try:
        return read_json(path)
    except ValueError as error:
        raise ValueError("La transcripción guardada está dañada. Pulsa «Procesar pistas» en Audio: "
                         "aprovecha lo ya hecho y conserva los cortes.") from error


def unprepared(w):
    """«Preparar episodio» es lo que toca. Un medio antiguo no está en un proyecto, y el agente lo pide por su cuenta."""
    return w.flow.doc is None and not w.agent.working and bool(w.projects.current or not w.info)


def after_words(w):
    """Qué toca tras transcribir a mano. «Preparar episodio» ya no mueve lo transcrito, y las cámaras tampoco."""
    if not unprepared(w):
        return ""
    rows = media_sequence.tracks(w.info)
    loose = ("program" not in w.info.get("sequence", {}) and len({row["path"] for row in rows}) > 1
             and any(row["kind"] == "video" for row in rows) and all(media_sequence.timing(row) == (0, 1) for row in rows))
    return ((" Si las cámaras no van a la vez, pulsa Sincronizar." if loose else "")
            + " Para proponer los cortes, pulsa Preparar episodio.")


class AutomaticWorkspace:
    """Importación, selección multipista, ejecución del perfil editorial, bloques y recortes."""

    def __init__(self, parent):
        from editorial_layers_ui import LayersController
        from editorial_montaje_ui import MontageController
        from codex_ui import Studio
        from voice_review_ui import VoiceLanes
        self.voices = VoiceLanes(self)
        self.codex = Studio(self)
        self.transcript = None
        self.layers = LayersController(self)
        self.montage = MontageController(self)
        self._last_layers_stamp = None
        self._last_topics_stamp = None
        self.info = None
        self.fingerprint = None
        self.track_widgets: list[dict] = []
        self.events: queue.Queue = queue.Queue()
        self.listeners = {}       # prefijo de «tipo» («flow:», «shorts:») → quien atiende sus eventos. «*» los ve todos
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.result: dict | None = None
        self.plan: dict | None = None
        self._last_plan_stamp = None
        self._last_trims_stamp = None
        self._last_montage_stamp = None
        self._poll_counter = 0
        self.review_dialog = None
        # ---- recortes (carril interactivo; documento views/trims.json) ----
        self.trims: dict | None = None
        self.trims_path: Path | None = None
        self.sel_cut: dict | None = None
        self._drag_cut: dict | None = None
        self._trim_starts: list[float] = []
        self._trim_pme: list[float] = []
        self._boundary_index: editorial_trims.BoundaryIndex | None = None
        self._skip_intervals: list[tuple[float, float]] = []
        self._last_skip: tuple[int, float] | None = None
        self._review_stale = False
        self._tt_items: list = []
        self.processing = False
        self._last_import_error = None
        self._cycle_text = None
        self._export_child = None
        self._pending_child_master = None
        self._worker_label = None
        self._cycle_state = None

        self.f = ctk.CTkFrame(parent, fg_color=BG, corner_radius=0)
        self.f.grid_columnconfigure(0, weight=1)
        self.f.grid_rowconfigure(2, weight=1)  # La fila 1 es la franja de «Preparar episodio».
        from voice_ui import Microphones
        self.mics = Microphones(self)
        from sequence_ui import Sources
        self.sources = Sources(self)
        from timeline_sync import TimelineSync
        self.timing = TimelineSync(self)
        self._build_project_bar()
        self._build_workspace()
        from angles_control import Angles
        self.angles = Angles(self)
        from project_ui import Projects
        self.projects = Projects(self)
        from shorts_ui import Shorts
        self.shorts = Shorts(self)
        from episode_flow_ui import Flow
        self.flow = Flow(self)
        from agent_ui import Director
        self.agent = Director(self)
        self.activity = Activity(self, self.f.winfo_toplevel().activity_slot)
        self._set_processing(False)
        self.editor.clip_timing = self.timing
        self.editor.on_tracks_ready = self.sources.finish
        self.editor.on_track_layout = self.sources.rail
        from workspace_controls import install_inspector_shortcut, install_scroll, install_window_keys
        install_inspector_shortcut(self)
        install_window_keys(self)
        install_scroll(self)
        self._pump_timer = self.f.after(100, self._pump)

    def _build_project_bar(self):
        bar = ctk.CTkFrame(self.f, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(5, 6))
        bar.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(bar, fg_color="transparent")
        head.grid(row=0, column=0, rowspan=2, sticky="ew")
        head.grid_columnconfigure(0, weight=1)
        from workspace_controls import popup_project_menu
        self.project_title = ctk.CTkButton(
            head, text="Nuevo proyecto  ▾", text_color=TEXT, anchor="w", width=0,
            fg_color="transparent", hover_color=SURFACE_RAISED, corner_radius=4,
            command=lambda: popup_project_menu(self),
            height=20, font=ctk.CTkFont(size=14, weight="bold"))
        self.project_title.grid(row=0, column=0, sticky="w")
        self._project_name, self._title_room = "Nuevo proyecto", 0
        tkinter.Frame.bind(head, "<Configure>", self._fit_title, add=True)
        self.project_status = ctk.CTkLabel(
            head, text="EDICIÓN POR TRANSCRIPCIÓN", height=14, text_color=MUTED, anchor="w",
            font=ctk.CTkFont(size=10, weight="bold"))
        self.project_status.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        self.prepare_button = ctk.CTkButton(head, text="Preparar episodio", height=28, width=132,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, command=lambda: self.flow.prepare())
        self.prepare_button.grid(row=0, column=1, rowspan=2, padx=(8, 0))
        self.import_button = ctk.CTkButton(
            bar, text="＋ Importar", width=106, height=28, fg_color=SURFACE_RAISED,
            hover_color=BORDER, command=self._pick_media)
        self.import_button.grid(row=0, column=6, rowspan=2, sticky="e")
        self.tracks_button = ctk.CTkButton(bar, text="Pistas", height=28, width=108,
            fg_color=SURFACE_RAISED, hover_color=BORDER, command=self.sources.manage)
        self.tracks_button.grid(row=0, column=5, rowspan=2, padx=(0, 6))
        self.sync_button = ctk.CTkButton(bar, text="Sincronizar", height=28, width=104,
            fg_color=SURFACE_RAISED, hover_color=BORDER,
            command=self.timing.auto, state="disabled")
        self.sync_button.grid(row=0, column=4, rowspan=2, padx=(0,6))
        self.angles_button = ctk.CTkButton(bar, text="Cámaras", height=28, width=84,
            fg_color=SURFACE_RAISED, hover_color=BORDER, command=lambda: self.angles.open())
        self.inspector_button = ctk.CTkButton(
            bar, text="Inspector", height=28, width=92, hover_color=BORDER,
            command=lambda: self.inspector.toggle())
        self.inspector_button.grid(row=0, column=7, rowspan=2, padx=(12, 0))
        self.mics.launcher = ctk.CTkButton(bar, text="Micrófonos", height=28, width=112,
            fg_color=SURFACE_RAISED, hover_color=BORDER, command=self.mics.open)
        self.mics.launcher.grid(row=0, column=1, rowspan=2, padx=(8, 0))
        self.live_button = ctk.CTkButton(bar, text="vMix", height=28, width=62,
            fg_color=SURFACE_RAISED, hover_color=BORDER, command=self.mics.open_live)
        self.live_button.grid(row=0, column=2, rowspan=2, padx=(8, 8))
        import keymap
        import toolbar_ui
        toolbar_ui.Tooltip(self.project_title, lambda: (f"{self._project_name}\n" if self.info or self.projects.current else "")
                           + "Crear, abrir, guardar o recuperar un proyecto.")
        toolbar_ui.Tooltip(self.prepare_button, lambda: self.flow.explain())
        toolbar_ui.Tooltip(self.sync_button, lambda: "Alinea las cámaras por sonido con las voces transcritas, que no se mueven."
                           if self.sources.cameras.available else
                           "Alinea las pistas por sonido usando la cámara en monitor o el primer audio.")
        toolbar_ui.Tooltip(self.tracks_button, "Añade, ordena y quita pistas. Pulsa el inicio para ajustar la sincronía.")
        toolbar_ui.Tooltip(self.import_button, "Añade archivos al timeline. Usa ⌘ o Mayús para seleccionar varios.")
        toolbar_ui.Tooltip(self.mics.launcher, "Sincroniza archivos y elige qué voces aislar por pista.")
        toolbar_ui.Tooltip(self.inspector_button, lambda: keymap.tooltip_text("view.inspector"))
        toolbar_ui.Tooltip(self.live_button, "Dirige las cámaras en vivo con vMix.")
        toolbar_ui.Tooltip(self.angles_button, "Elige qué voces salen en cada cámara. La app cambia de plano según quién habla.")

    def _build_workspace(self):
        from editorial_layers_ui import LayerDetailBar
        body = ctk.CTkFrame(self.f, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=7, pady=(0, 6))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.body = body

        self.editor = EditorMedios(body, ancho_ctl=248,
                                   controles_pista_extra=self._build_track_controls,
                                   on_video_cargado=self._on_media_loaded,
                                   carriles_extra=self._cut_lanes,
                                   on_playhead=self._on_playhead,
                                   acciones_extra=self._action, marcas_en_capas=True)
        self.editor.f.grid(row=0, column=0, sticky="nsew")
        self._lines, self._line_starts = [], []
        self._line_index = self._welcomed = None
        self.editor.audio_preview = self._draw_audio
        self.editor.canvas.configure(bg="#0b0d10")
        self.editor.status("Pulsa Preparar episodio para empezar.")  # Manual usa el mismo editor y no tiene ese botón.
        # las marcas que escribe el editor (M, I/O, X, prompt, arrastre) entran al
        # historial de deshacer del proyecto (diseño §4)
        self.editor.transaccion = self.layers.transact_marks
        # Segunda fila de herramientas bajo el transporte.
        # Selección / Corte con tooltip (atajo vigente), botones de edición y capas
        import toolbar_ui
        import keymap
        self.tool_bar = ctk.CTkSegmentedButton(
            self.editor.fr_tools, values=["Selección", "Corte", "Mano"], height=28,
            font=ctk.CTkFont(size=11), command=self._tool_picked)
        self.tool_bar.configure(selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                unselected_color=SURFACE_RAISED, unselected_hover_color=BORDER)
        self.tool_bar.set("Selección")
        self.tool_bar.grid(row=0, column=0, padx=(0, 8))
        toolbar_ui.Tooltip(self.tool_bar, lambda: "Herramientas: " + keymap.tooltip_text("tools.select")
                           + "  ·  " + keymap.tooltip_text("tools.cut") + "  ·  " + keymap.tooltip_text("tools.hand"))
        self.layers.on_tool_change = lambda tool: self.tool_bar.set(
            {"select": "Selección", "cut": "Corte", "hand": "Mano"}[tool])
        self.tool_buttons = {}
        for col, (glyph, action) in enumerate((("↶", "edit.undo"), ("↷", "edit.redo"),
                                                ("✂", "edit.split"), ("⇤", "edit.trim_start"),
                                                ("⇥", "edit.trim_end"), ("✓", "edit.accept"),
                                                ("◉", "edit.activate"), ("⊘", "edit.toggle"),
                                                ("⌫", "edit.delete"),
                                                ("＋", "layers.new_lane")), start=1):
            button = toolbar_ui.tool_button(self.editor.fr_tools, glyph, action, self.editor.ejecutar, width=30)
            button.grid(row=0, column=col, padx=1)
            button.configure(fg_color=SURFACE_RAISED, hover_color=BORDER, corner_radius=4)
            self.tool_buttons[action] = button
        self.add_track_buttons = []
        for i,(label,kind) in enumerate((("＋ Audio","audio"),("＋ Video","video"))):
            btn=ctk.CTkButton(self.editor.fr_tools,text=label,width=74,height=28,corner_radius=4,
                fg_color=SURFACE_RAISED, text_color=TEXT,
                hover_color=BORDER, command=self.sources.pick_audio if kind == "audio" else self.sources.add_pictures)
            self.add_track_buttons.append(btn)
            btn.grid(row=0,column=11+i,padx=(8 if not i else 3,0))
            toolbar_ui.Tooltip(btn, "Añadir una o más pistas de audio desde archivos." if kind == "audio" else
                lambda: "Añade cámaras y sincronízalas con el episodio, sin mover la transcripción ni los recortes."
                if self.sources.cameras.available else "Añadir una o más pistas de video desde archivos.")
        for button in (*self.editor.botones.values(),self.editor.btn_menu,self.editor.btn_rate):
            button.configure(fg_color=SURFACE_RAISED, hover_color=BORDER,corner_radius=4)
        self.editor.btn_play.configure(fg_color=ACCENT,hover_color=ACCENT_HOVER,corner_radius=4)
        self.editor.lbl_t.configure(text_color="#90beff",font=ctk.CTkFont(family="Menlo",size=13,weight="bold"))
        # conmutadores Original | Con cortes y Fuente | Montaje en la columna libre del transporte
        views = ctk.CTkFrame(self.editor.fr_transporte, fg_color="transparent")
        views.grid(row=0, column=4, padx=(8, 4))
        from program_view import ProgramView
        self.program = ProgramView(self)
        self.program.build(views).grid(row=0, column=0, padx=(0, 8))
        self.mode_bar = ctk.CTkSegmentedButton(views, values=["Fuente", "Montaje"],
                                               height=28, font=ctk.CTkFont(size=11),
                                               command=self._mode_picked)
        self.mode_bar.configure(selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                unselected_color=SURFACE_RAISED, unselected_hover_color=BORDER)
        self.mode_bar.set("Fuente")
        self.mode_bar.grid(row=0, column=1)
        toolbar_ui.Tooltip(self.mode_bar, lambda: "Fuente: el medio con sus capas y recortes. Montaje: la "
                           "secuencia de clips (V1 abajo, V2 encima). " + keymap.tooltip_text("view.mode_montage"))
        # el menú contextual del editor (click derecho y ⋮) muestra primero el item
        # bajo el cursor y después todas las acciones que este dueño atiende
        self.editor.menu_extra = self._menu_items
        self.editor.acciones_soportadas = self._supported_actions
        # detalle del item de capa bajo el mouse / seleccionado: barra de altura FIJA
        # en la fila libre del editor (entre el timeline y el status) — nada de
        # escribirlo en el status, cuyo wrap movía timeline y preview con cada hover
        self.layers.detail = LayerDetailBar(self.editor.f, row=4, colors=dict(
            bg=BG, surface=SURFACE, raised=SURFACE_RAISED, border=BORDER, muted=MUTED,
            text=TEXT, text_soft="#c6cec9"))
        # hover = tooltip + barra de detalle · salir del timeline vuelve a la selección
        # · click derecho = menú · click en MARCAS deselecciona
        self.editor.tl.bind("<Motion>", self._hover, add=True)
        self.editor.tl.bind("<Leave>", self._leave, add=True)

        self.inspector = Inspector(self)

    def _tool_picked(self, label):
        self.layers.set_tool({"Selección": "select", "Corte": "cut", "Mano": "hand"}[label])
        self.editor.tl.focus_set()

    # ---- modo Fuente | Montaje (plan §7.2) ----
    def _mode_picked(self, label):
        self.set_mode("montage" if label == "Montaje" else "source")
        self.editor.tl.focus_set()

    def set_mode(self, mode):
        if mode == "montage" and not self.layers.store:
            self._append_log("Para el montaje hace falta la metadata del medio.")
            self.mode_bar.set("Fuente")
            return
        self.montage.set_mode(mode)
        self.mode_bar.set("Montaje" if self.montage.mode == "montage" else "Fuente")
        self.layers.leave()

    def montage_changed(self):
        """Propaga el estado de la secuencia y los controles que dependen de ella."""
        import editorial_montaje
        doc = self.montage.doc
        summary = editorial_montaje.stats(doc) if doc else None
        self.inspector.editing.show_montage(doc, summary)
        self.inspector.refresh(self._availability(summary))
        self.angles.edited()

    def _availability(self, summary):
        tracks = (self.info or {}).get("sequence", {}).get("tracks", [])
        store = self.layers.store
        return Availability(
            busy=self.processing, media=bool(self.info), processed=bool(self.result),
            child=self._is_child(), plan=bool(self.plan), layers=store is not None,
            conversation=bool(store and store.master.get("conversation")),
            trims_loaded=self.codex.ready(), active_cuts=bool(self._skip_intervals),
            montage=bool(summary and summary["total_seconds"]),
            montage_view=self.montage.mode == "montage", copy=self._export_format() == "copy",
            synchronized=any(media_sequence.timing(t) != (0, 1) for t in tracks),
        )

    def _action(self, action, e=None):
        """`acciones_extra` del editor: el modo decide quién atiende primero."""
        if action == "view.transcript":
            self.view_button.invoke()
            return True
        if action == "view.mode_montage":
            self.set_mode("source" if self.montage.mode == "montage" else "montage")
            return True
        if action.startswith("montage.") or self.montage.mode == "montage":
            try:
                if self.montage.action(action, e):
                    return True
            except Exception as error:
                self.editor.status(f"⚠ {error}")
                return True
            if self.montage.mode == "montage":
                return False                  # transporte, zoom…: el editor
        if self.timing.action(action) or self.angles.lane.action(action):
            return True
        return self.layers.action(action, e)

    def _hover(self, e):
        if self.montage.mode == "montage":
            self.montage.hover(e)
        elif not (self.angles.lane.hover(e) or self.voices.hover(e)):
            self.layers.hover(e)

    def _leave(self, e=None):
        if self.montage.mode == "montage":
            self.montage.leave(e)
        else:
            self.angles.lane.leave()
            self.layers.leave(e)

    def _menu_items(self, e, menu):
        if self.montage.mode == "montage":
            return self.montage.menu_items(e, menu)
        return self.voices.menu(e, menu) or self.angles.lane.menu(e, menu) or self.layers.menu_items(e, menu)

    def _supported_actions(self):
        actions = self.montage.supported_actions() | {"view.transcript", "view.program"}
        if self.montage.mode == "montage":
            return actions
        return self.layers.supported_actions() | actions

    # ---- formato de salida ----
    def _export_format(self, *, blocks=False) -> str:
        """El que eligió la persona. Si no ha elegido, con varios micros se juntan las voces en una pista, para que se
        oigan todas fuera de la app. Los bloques no, porque se exportan para seguir editándolos."""
        chosen = podcast_export.chosen_format(hardware.load().get("export_format"))
        several = len((self.info or {}).get("pistas", ())) > 1
        return chosen or ("share" if several and not blocks else podcast_export.DEFAULT_FORMAT)

    def _format_changed(self, label):
        fmt = next(key for key, spec in podcast_export.FORMATS.items() if spec["label"] == label)
        hardware.set_(export_format=podcast_export.CHOSEN_DEFAULT if fmt == podcast_export.DEFAULT_FORMAT else fmt)
        self.montage_changed()

    AI_OPTIONS = {
        "full": ("Revisión completa (temas + recortes)", "_prepare_editorial"),
        "topics": ("Solo temas", "_prepare_topics"),
        "trims": ("Solo recortes", "_prepare_review"),
        "deep": ("Recortes profundos", "_prepare_review_deep"),
        "montage": ("Montaje por temas", "_prepare_montage"),
    }

    def _target_minutes(self) -> float:
        try:
            minutes = float(self.montage_minutes.get().strip().replace(",", "."))
        except (ValueError, AttributeError):
            minutes = 15.0
        if minutes <= 0:
            raise ValueError("la duración objetivo debe ser positiva (minutos)")
        return minutes

    def _prepare_montage(self):
        """«Preparar para la AI → Montaje por temas» (plan §8): el pedido de la Tarea 5
        sobre el medio abierto (normalmente el hijo recortado) con la capa de temas."""
        import editorial_montaje
        master = self._master_path()
        if not self.layers.store or not master:
            self._append_log("Para el montaje hace falta la metadata del medio.")
            return
        try:
            minutes = self._target_minutes()
        except ValueError as error:
            messagebox.showwarning("Duración objetivo", str(error))
            return
        hardware.set_(montage_target_minutes=minutes)
        store = self.layers.store
        topics = editorial_montaje.topics_layer_of(store.visible())
        if topics is None:
            self._append_log("Aviso: no hay capa «Temas y subtemas»; la AI trabajará solo con el transcript. "
                             "Lo ideal es pedir antes «Solo temas».")
        snapshot = self.layers.snapshot()
        doc = copy.deepcopy(self.montage.own)  # El del usuario, aunque se esté viendo un short.
        data = store.master

        def work():
            request = editorial_montaje.prepare(master.parent, data, snapshot, doc,
                                                target_seconds=minutes * 60, topics_layer=topics)
            self.events.put({"tipo": "review_written", "request": master.parent / "views" / "montaje-agent-request.md",
                             "hint": (f"Pide a la AI la Tarea 5 de la skill (pasada {request['pass_required']}, "
                                      f"objetivo {minutes:.0f} min); montaje.proposed.json se importa solo.")})
        self._last_montage_stamp = None
        self._background(work, label="prepare:montage")

    def _import_montage(self, path):
        import editorial_montaje
        master = self._master_path()
        if not self.layers.store or not master:
            return
        self._mark_imported(path, "_last_montage_stamp")
        snapshot = self.layers.snapshot()
        store = self.layers.store
        topics = editorial_montaje.topics_layer_of(store.visible())
        before = {"montaje": self.layers._doc_snapshot("montaje")}
        doc = copy.deepcopy(self.montage.own)  # El del usuario, aunque se esté viendo un short.
        try:
            proposal = read_json(path)
        except (OSError, ValueError) as error:
            self._append_log(f"montaje.proposed.json ilegible: {error}")
            return

        def work():
            kept = keep_aside(self.montage.path) if self.montage.damaged else ""
            merged, validated, message = editorial_montaje.import_proposal(
                master.parent, store.master, snapshot, doc, proposal, topics_layer=topics)
            if kept:
                message += f" El montaje anterior no se pudo leer y se conserva aparte · {kept}"
            self.events.put({"tipo": "montage_imported", "before": before, "message": message,
                             "master": str(master)})
        self._background(work, label="import:montage")

    def _ai_option(self, key):
        if self.processing or (self.worker and self.worker.is_alive()):
            self._append_log("Espera a que termine la operación en curso.")
            return
        label, handler = self.AI_OPTIONS[key]
        self._append_log(f"Preparar para la AI → {label}")
        getattr(self, handler)()

    def _is_child(self) -> bool:
        store = self.layers.store
        return bool(store and store.master.get("derivation"))

    def _refresh_cycle_label(self):
        """Etiqueta bajo el botón principal: en qué punto del ciclo con la AI estamos
        (`editorial_cycle.status`, puro). Barata: se llama en cada sondeo."""
        master = self._master_path() if self.result else None
        if not master:
            text = "Sin pedido preparado."
        else:
            import editorial_cycle
            digest = None
            if self.layers.store:
                try:
                    digest = editorial_layers.snapshot_value(
                        self.layers.store.master, self.layers.all(),
                        master_digest=self.layers.store.source_digest)["source_layers_digest"]
                except Exception:
                    digest = None
            state = editorial_cycle.status(master.parent / "views", layers_digest=digest,
                                           last_error=self._last_import_error)
            text = state["text"]
            self._cycle_state = state
        if master and self.result and self._cycle_state.get("stage") in ("none", "zones_done"):
            text = "Podcast permite exportar su propuesta a Premiere desde la conversación."
        if text != self._cycle_text:
            self._cycle_text = text
            self.cycle_label.configure(text=text, text_color=WARNING if "viejo" in text else MUTED)

    def set_default_model(self, value: str):
        """Sigue al modelo por defecto de Ajustes (sin tocar una corrida en curso)."""
        if value in hardware.WHISPER_MODELS and not (self.worker and self.worker.is_alive()):
            self.model_menu.set(value)

    def _run_options(self) -> dict:
        return {"model": self.model_menu.get(),
                "num_speakers": self.speaker_count_menu.get(),
                "steps": {key: bool(check.get()) for key, check in self.step_checks.items()}}

    def _build_track_controls(self, row, track, index):
        selected = ctk.CTkCheckBox(row, text="VOZ", width=53, height=26,
            checkbox_width=16,checkbox_height=16,corner_radius=4,fg_color=ACCENT,
            hover_color=ACCENT_HOVER,font=ctk.CTkFont(size=11,weight="bold"),command=self.mics.refresh)
        if index < 2:
            selected.select()
        selected.grid(row=0, column=3, padx=(3, 0), pady=(self.editor.lane_height // 2 - 13, 0))
        name=ctk.CTkFrame(row,fg_color="transparent")
        name.grid(row=0,column=0,padx=(0,3),pady=(self.editor.lane_height//2-13,0))
        ctk.CTkLabel(name,text=f"A{index+1}",text_color="#7edaba",width=25,height=26,
                     font=ctk.CTkFont(size=11,weight="bold")).pack(side="left")
        label = ctk.CTkEntry(name, width=85, height=26,fg_color="#282f38",border_width=0,
                             corner_radius=4,font=ctk.CTkFont(size=12),
                             placeholder_text=track.get("titulo") or f"Voz {index + 1}")
        title = track.get("titulo")
        if not title and self.info and not self.info["video"] and len(self.info["pistas"]) == 1:
            title = Path(self.info["path"]).stem
        if title:
            label.insert(0, title)
        label.pack(side="left")
        for keys in ("<Return>", "<Escape>"):  # Al acabar de escribir, las teclas vuelven al timeline.
            label.bind(keys, lambda _e: self.editor.tl.focus_set())
        self.track_widgets.append({"idx": track["idx"], "selected": selected, "label": label})
        self.mics.refresh()

    def _pick_media(self):
        self.sources.pick()

    def _session_dir(self):
        # Managed projects show their root to the user. Processing belongs to the active sequence.
        if self.projects.current:
            return str(Path(self.info["path"]).parent)
        return self.output_entry.get().strip()

    def _display_project(self, title, folder):
        self._project_name = title
        self._name_project()
        self.output_entry.configure(state="normal")
        self.output_entry.delete(0, "end")
        self.output_entry.insert(0, str(folder))
        if self.projects.current:
            self.output_entry.configure(state="disabled")

    def _fit_title(self, event):
        """Solo si cambia el sitio: lo que mide el nombre no lo cambia, así que escribirlo no provoca otra vuelta."""
        if event.width != self._title_room:
            self._title_room = event.width
            self._name_project()

    def _name_project(self):
        """El nombre del proyecto, recortado a lo que deja la barra para que el ▾ se vea siempre."""
        measure, scale = self.project_title.cget("font").measure, ctk.ScalingTracker.get_widget_scaling(self.f)
        room = (self._title_room - self.prepare_button.winfo_reqwidth()) / scale - 8 if self._title_room > 1 else 240
        self.project_title.configure(
            text=editorial_layers.elide(measure, self._project_name, room - measure("  ▾") - 16) + "  ▾")

    def _pick_output(self):
        if self.projects.current:
            return self.projects.save_as()
        if not self.info:
            return self.projects.new()
        start = self.output_entry.get().strip() or None
        path = dialogs.open_dir("Carpeta del proyecto", start=start, remember="editorial_output")
        self._legacy_chosen = bool(path)
        if path:
            self.output_entry.delete(0, "end")
            self.output_entry.insert(0, path)

    def _reset_workspace(self, info, fingerprint):
        if self.transcript:
            self.transcript.close()
        self.codex.reset()
        self.shorts.reset()
        self.voices.load(None)
        self.montage.reset()
        self.angles.reset()
        self.mode_bar.set("Fuente")
        self.layers.store = None
        self.layers.clear_selection()
        self.layers.history.clear()
        self.layers.lane_order = []
        self._lines, self._line_starts = [], []
        self._line_index = None
        self.layers.sync_detail()
        self._last_layers_stamp = None
        self._last_topics_stamp = None
        self.info, self.fingerprint = info, fingerprint
        self.result = None
        self.plan = None
        self._last_plan_stamp = None
        self._last_trims_stamp = None
        self._last_montage_stamp = None
        self.track_widgets = []
        self.mics.reset()
        self.trims = None
        self.trims_path = None
        self.sel_cut = None
        self._drag_cut = None
        self._boundary_index = None
        self._review_stale = False
        self._reindex_trims()
        self._refresh_trims_status()

    def _on_media_loaded(self, info, fingerprint):
        if not info.get("_waveforms"):
            self.projects.activate(None)
        self._reset_workspace(info, fingerprint)
        source = Path(info["path"])
        for label in self.stage_labels.values():
            label.configure(text="—", text_color=MUTED)
        self.progress.set(0)
        title = source.parent.name.removesuffix(" - Pistas") + " · " + source.stem if info.get("sequence") else source.stem
        if self.projects.current:
            title = self.projects.current.root.name
        self.project_status.configure(text=f"{editorial_layers.clock(info['duracion'])}  ·  "
                                      + ("1 pista de audio" if len(info["pistas"]) == 1 else f"{len(info['pistas'])} pistas de audio"))
        default = source.parent if self.projects.current else source.parent / source.stem
        self._display_project(title, self.projects.current.root if self.projects.current else default)
        # Las marcas y los pedidos manuales existen aun antes de transcribir.
        try:
            self.layers.store = editorial_layers.LayerStore(default / "editorial",
                editorial_layers.media_context(info, fingerprint))
            if info.get("sequence"):
                self.layers.lane_order = editorial_layers.load_lane_order(self.layers.store.root)
                self.montage.load(default / "editorial" / "Secuencia.editorial.master.json", self.layers.store.master)
                trims_path = self.layers.store.root / "views" / "trims.json"
                self.trims = editorial_trims.load_document(trims_path, fingerprint=fingerprint,
                                                         duration=info["duracion"])
                if self.trims is not None:
                    self.trims_path = trims_path
                    self._reindex_trims()
                    self._refresh_trims_status()
        except (ValueError, OSError, KeyError, TypeError) as error:
            self._append_log(f"No se pudieron abrir las capas previas: {error}")
        if info.get("sequence"):
            try:
                self.angles.load(default / "editorial", info)
            except (ValueError, OSError) as error:
                self._append_log(f"No se pudieron abrir las cámaras elegidas: {error}")
        self.editor.refrescar_layout()
        self.layers.sync_detail()
        self.pipeline_title.configure(text=("Selecciona las pistas de voz" if info["pistas"]
                                           else "Añade audio para transcribir"))
        self._last_import_error = None
        self._export_child = None
        self.inspector.export.show_result(False)
        self._refresh_plan_buttons()
        generation = self.editor._gen
        if self.projects.current:
            # One session per composition. Never scan the parent of the original.
            master = self._master_path()
            if master:
                self.events.put({"tipo":"discovered","generation":generation,
                                 "candidates":[{"path":str(master)}],"warnings":[]})
            return
        def discover():
            import editorial_catalog
            try:
                candidates, warnings = editorial_catalog.discover(
                    source, fingerprint, root=default if info.get("sequence") else None)
                self.events.put({"tipo":"discovered","generation":generation,
                                 "candidates":candidates,"warnings":warnings})
            except Exception as error:
                self.events.put({"tipo":"log","message":f"Descubrimiento: {error}"})
        threading.Thread(target=discover,daemon=True,name="catalog-discovery").start()

    def _selected_tracks(self) -> list[dict]:
        selected = []
        for widget in self.track_widgets:
            if not widget["selected"].get():
                continue
            label = widget["label"].get().strip() or f"Voz {len(selected) + 1}"
            selected.append({"stream_index": widget["idx"], "label": label, **self.mics.options(widget["idx"])})
        if len(selected) == 1:
            selected[0]["focus"] = False  # Un micro solo no tiene con quién compararse.
        return selected

    def _set_processing(self, active: bool):
        if self.processing != active:
            self.processing = active
            self.activity.set_busy(active)
        self.inspector.editing.set_busy(active)
        count = len((self.info or {}).get("pistas", [])) + len(self.sources.videos())
        enabled(self.sync_button, count > 1 and not active)
        self.sources.name_pictures()
        if active:
            self.mics.close()
        enabled(self.output_entry, not (active or self.projects.current))
        # Mientras cambian las pistas no se guardan ediciones, y lo escrito aquí desaparecería al abrir la versión nueva.
        self.editor.bloquear_nota(active and self.sources.loading)
        self.output_button.configure(text="Guardar como…" if self.projects.current else "Elegir carpeta…")
        for control in (self.prepare_button, self.import_button, self.tracks_button, *self.add_track_buttons,
                        self.mics.launcher, self.output_button, self.open_project_button,
                        self.model_menu, self.speaker_count_menu, *self.step_checks.values()):
            enabled(control, not active)
        for track in self.track_widgets:
            enabled(track["selected"], not active)
            enabled(track["label"], not active)
        self.montage_changed()
        if not active:
            self._refresh_cycle_label()

    def _background_done(self):
        self._set_processing(False)

    def _process_tracks(self):
        """«Procesar pistas»: pregunta lo que falte y lanza la transcripción."""
        if self.processing:
            return
        try:
            self._voices_to_process()
            if not self.projects.current and not self.result:
                self._pick_output()
                if not getattr(self, "_legacy_chosen", False):
                    return
            done = self._session_dir() and editorial_pipeline.completed_work(self._session_dir())
            complete = self.transcribed == "done"
            choice = ResumeDialog(self.f, complete).ask() if done or complete else "resume"
            if choice:
                self.process(rebuild=choice == "rebuild")
        except ValueError as error:
            messagebox.showwarning("Procesar pistas", str(error))

    @property
    def transcribed(self):
        """`done` si todos los micros VOZ tienen palabras, `partial` si se quedó a medias o falta alguno, None si no se
        ha empezado."""
        if self.result:
            tracks = self.layers.store.master.get("tracks", {}) if self.layers.store else {}
            ready = {track["stream_index"] for track in tracks.values()}  # Vacío mientras se abre la transcripción.
            return "done" if not ready or {t["stream_index"] for t in self._selected_tracks()} <= ready else "partial"
        root = self.info and self._session_dir()
        started = root and any((Path(root) / "editorial" / ".work" / "manifests").glob("*.json"))
        return "partial" if started and not self._master_path() else None

    def _voices_to_process(self) -> list[dict]:
        if not self.info:
            raise ValueError("Importa un video o audio primero.")
        if self.layers.store and self.layers.store.master.get("derivation"):
            raise ValueError("Este video ya trae su transcripción. No hace falta procesar las pistas.")
        tracks = self._selected_tracks()
        if not tracks:
            raise ValueError("Marca al menos una pista como VOZ.")
        return tracks

    def process(self, *, rebuild=False):
        """Transcribe las pistas marcadas como VOZ, sin preguntar. Retoma lo hecho salvo con `rebuild`.

        El final llega por `ui_done` o `ui_error`."""
        if self.processing or (self.worker and self.worker.is_alive()):
            raise ValueError("Espera a que termine la operación actual.")
        tracks = self._voices_to_process()
        self.projects.keep()
        project_dir = self._session_dir()
        if not project_dir:
            raise ValueError("Elige una carpeta para el proyecto.")
        options = self._run_options()
        done = editorial_pipeline.completed_work(project_dir)
        spec = {"source": self.info["path"], "project_dir": project_dir,
                "project_name": (Path(self.result["master"]).name.removesuffix(".editorial.master.json")
                                 if self.result else Path(self.info["path"]).stem), "tracks": tracks,
                "transcription": {"model": options["model"], "language": "es", "device": "auto"},
                "steps": options["steps"], "rebuild": rebuild, "voice_embeddings": self.mics.embeddings,
                "diarization": {"num_speakers": options["num_speakers"]},
                "chunking": {"mode": "external"}}
        self.cancel = threading.Event()
        self.progress.set(0)
        # La transcripción y los bloques de antes siguen valiendo hasta que haya otros: se puede cancelar o fallar.
        self._worker_label = "pipeline"
        self._set_processing(True)
        for label in self.stage_labels.values():
            label.configure(text="—", text_color=MUTED)
        self._append_log("\n══════════ Nueva corrida editorial ══════════")
        skipped = [key for key, on in options["steps"].items() if not on]
        self._append_log(f"Modelo Whisper: {options['model']}"
                         + (f" · pasos omitidos: {', '.join(skipped)}" if skipped else "")
                         + (" · reescribiendo desde cero" if rebuild else
                            " · retomando lo ya hecho" if done else ""))

        def work():
            try:
                result = editorial_pipeline.run(
                    spec, event_cb=lambda event: self.events.put(event), cancel=self.cancel)
                self.events.put({"tipo": "ui_done", "result": result})
            except Exception as error:
                self.events.put({"tipo": "ui_error", "error": explain(error)})

        self.worker = threading.Thread(target=work, daemon=True, name="editorial-pipeline")
        self.worker.start()

    @staticmethod
    def _stage_group(step: str) -> str:
        for prefix, group in (("focus", "extract"), ("verify", "align"),
                              ("extract_", "extract"), ("whisper_", "whisper"),
                              ("align_", "align"), ("transcribe_", "align"),
                              ("diarize_", "diarization"),
                              ("prosody_", "prosody"), ("laughter_", "laughter")):
            if step.startswith(prefix):
                return group
        return "master"

    def _append_log(self, message: str):
        self.log.configure(state="normal")
        self.log.insert("end", message.rstrip() + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 2000:
            self.log.delete("1.0", "500.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _say(self, message):
        """En el registro y en la barra de estado, para que ahí no quede lo que contó el trabajo anterior."""
        self._append_log(message)
        self.editor.status(message)

    def _pump(self):
        try:
            self._drain()
            lead(self.prepare_button, not self.processing and unprepared(self))  # Después, el azul lo lleva la franja.
            if not self.info and self._welcomed != (said := self._welcome()):
                self._welcomed = said
                self.editor._redibujar()
        finally:  # Si falla la respuesta a un aviso, por ejemplo con el disco lleno, los demás siguen llegando.
            self._pump_timer = self.f.after(100, self._pump)

    def _drain(self):
        for _ in range(200):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                if watch := self.listeners.get("*"):  # Antes de atenderlo: después ya no se sabe de quién era el trabajo.
                    watch(event)
                kind = event.get("tipo")
                if (prefix := kind.partition(":")[0]) in self.listeners:
                    self.listeners[prefix](event)
                elif kind in ("codex_models", "codex_progress", "codex_done"):
                    self.codex.event(event)
                elif kind == "log":
                    self._append_log(event.get("message", ""))
                    self.flow.observe(event)
                elif kind == "overall":
                    self.activity.update_progress(event.get("fraction", 0.0))
                    self.flow.observe(event)
                elif kind == "step":
                    step = event.get("step", "")
                    group = self._stage_group(step)
                    if event.get("status") == "running":
                        self.pipeline_title.configure(text={"focus": "Comparando micrófonos…",
                            "verify": "Verificando palabras…"}.get(step, event.get("label") or "Procesando pistas…"))
                    status = event.get("status")
                    text, color = ({"running": ("En curso", WARNING),
                                    "ok": ("Listo", SUCCESS),
                                    "reused": ("Reutilizado", SUCCESS),
                                    "skipped": ("Omitido", MUTED)}.get(
                                        status, (str(status).upper(), MUTED)))
                    self.stage_labels[group].configure(text=text, text_color=color)
                    self.flow.observe(event)
                elif kind == "already_synced":
                    self.sources.loading=False
                    self._set_processing(False)
                    label="Revisar · "+", ".join(event["skipped"]) if event["skipped"] else "Pistas ya sincronizadas"
                    self.pipeline_title.configure(text=label[:37])
                    self.editor.status(label)
                    self._append_log(label)
                    self.flow.observe(event)
                elif kind == "timing_ready":
                    self.sources.reposition(event)
                elif kind == "media_ready":
                    self.sources.receive(event)
                elif kind == "ui_done":
                    self.result = event["result"]
                    self._set_processing(False)
                    self.progress.set(1)
                    self.pipeline_title.configure(text="Transcripción lista")
                    planner = self.result.get("chunk_planner", "desconocido")
                    planner_status = ("CODEX GLOBAL" if planner == "codex-global-semantic/1"
                                      else "FALLBACK LOCAL" if planner == "local-fallback/1"
                                      else planner.upper())
                    self._append_log(f"Plan editorial · {planner_status}")
                    self._load_saved_plan()
                    self._refresh_plan_buttons()
                    self._load_trims_async()
                    self._append_log(f"Listo: {self.result['master']}")
                    self.editor.status("Transcripción lista." + after_words(self))
                    self.flow.observe(event)
                elif kind == "review_ready":
                    self._background_done()
                    self.review_dialog = ChunkReviewDialog(self.f, event["path"],
                        on_saved=self._plan_reviewed, master=event["master"], document=self.plan)
                elif kind == "plan_loaded":
                    plan_before = event.get("plan_before")
                    self.plan = event["plan"]
                    if event.get("history"):   # importar una propuesta se puede deshacer
                        self.layers.history.record(event["history"], {"plan": plan_before},
                                                   {"plan": self.plan},
                                                   {"plan": self.layers._doc_revision("plan")})
                    self._review_stale = bool(self.trims and self.trims["cuts"])
                    self._last_import_error = None
                    self.editor.refrescar_layout()
                    self._background_done()
                    self._refresh_trims_status()
                    self._say(f"Propuesta lista: {len(self.plan['chunks'])} bloques. Revisa el carril de colores antes de aceptar.")
                elif kind == "edits_load_failed":
                    if event["master"] == str(self._master_path()):
                        self._append_log("Recortes · " + event["error"])
                        self.projects.pending = None
                        self.activity.error(False)
                        self.editor.status("No se pudieron cargar las ediciones. Revisa el registro o recupera una versión.")
                        self.flow.observe(event)
                elif kind == "trims_loaded":
                    self._on_trims_loaded(event)
                    if event.get("quiet") and event.get("master") == str(self._master_path()):
                        opening = self._opening
                        self.projects.restore()
                        lost = self.voices.review and (self.voices.review.error or self.voices.waiting())
                        # Que el borrador sigue ahí no tapa el aviso de lo que no se pudo leer o conservar.
                        self.codex.review.restore(announce=opening and not (
                            self.angles.damaged or self.montage.damaged or lost))
                        self.shorts.load()
                        self._refresh_plan_buttons()
                        self.flow.observe(event)
                elif kind == "layers_loaded":
                    if str(self._master_path()) == event["master"]:
                        if self.transcript:
                            self.transcript.close()
                        self.codex.reset()
                        self.shorts.reset()
                        self.layers.store = event["store"]
                        if not self.projects.current:
                            self.mics.restore(self.layers.store)
                        self.voices.load(event["voices"])
                        self.layers.lane_order = editorial_layers.load_lane_order(event["store"].root)
                        self.layers.history.clear()          # historial por medio cargado
                        try:
                            self.montage.load(event["master"], event["store"].master)
                        except (ValueError, OSError) as error:
                            self._append_log(f"Montaje: {error}")
                            self.f.after(1, self.editor.status, "No se pudo leer el montaje guardado. Si haces otro, "
                                         "ese archivo se conserva aparte.")
                        self.editor.refrescar_layout()
                        self._refresh_plan_buttons()
                elif kind in ("layers_imported", "topics_imported"):
                    # Publish validated layer changes on Tk, never mutate a live lane
                    # while the pointer is hit-testing the previous layout.
                    if event["original"] is not self.layers.store:
                        self._background_done()
                        self._say("El proyecto se volvió a cargar mientras se importaba. Importa la respuesta otra vez.")
                        continue
                    self.layers.store.layers = event["updated"].layers
                    self.layers.store.stamps = event["updated"].stamps
                    self.layers.leave()
                    if kind == "topics_imported":
                        self._last_import_error = None
                        self._background_done()
                        if event.get("pass") == 2:
                            self._record_layers(event.get("before") or {}, "importar temas de la AI")
                        self.editor.refrescar_layout()
                        self._say(event["message"])
                        self._refresh_cycle_label()
                        continue
                    self._last_import_error = None
                    self._background_done()
                    self._record_layers(event.get("before") or {}, "importar propuesta de capa")
                    self.layers.snapshot()
                    self.editor.refrescar_layout()
                    self.editor.status("Respuesta de la IA importada · Revisa los nuevos tramos en el timeline.")
                    self._append_log("Propuesta de capa importada. Revisa sus tramos en el timeline.")
                elif kind == "montage_imported":
                    self._last_import_error = None
                    self._background_done()
                    if str(self._master_path()) == event.get("master") and self.layers.store:
                        self.montage.load(event["master"], self.layers.store.master)
                        self._record_layers(event.get("before") or {}, "importar montaje de la AI")
                        self.montage._after_write()
                    self._say(event["message"])
                    self._refresh_cycle_label()
                elif kind == "review_written":
                    self._review_stale = False
                    self._background_done()
                    self._refresh_trims_status()
                    self._append_log("Revisión para la AI lista: " + str(event["request"]))
                    self._say(event.get("hint") or
                              "Pide a la AI la Tarea 2 de la skill transcriptor; su "
                              "trims.proposed.json se importa solo al aparecer.")
                    self._refresh_cycle_label()
                elif kind == "ai_timeline_done":
                    self.codex.timeline_done(event)
                elif kind == "timeline_done":
                    self._set_processing(False)
                    self.pipeline_title.configure(text="Secuencia editable exportada")
                    self._append_log(f"Timeline editable · {event['path']}")
                    said, names = f"Timeline exportado · {event['path'].name}", [f"«{n}»" for n in event["missing"]]
                    if names:  # El archivo vale: los enlaza donde estaban.
                        said += (". Falta el original " if len(names) == 1 else ". Faltan los originales ") + ", ".join(
                            names[:3]) + (f" y {len(names) - 3} más" if len(names) > 3 else "") + "."
                    self.editor.status(said)
                    self.flow.observe(event)
                elif kind == "export_done":
                    self._background_done()
                    self.inspector.export.show_result(False)
                    self._export_child = None
                    self.progress.set(1)
                    title = "Ya estaba exportado" if event.get("repeated") else (
                        "Montaje exportado" if event.get("montage") else "Archivos exportados")
                    self._append_log(f"{title}: {event['path']}")
                    self.pipeline_title.configure(text=title)
                    self.editor.status(f"{title} · {Path(event['path']).name}")
                    if event.get("trimmed"):
                        self._offer_open_export(Path(event["path"]))
                elif kind == "project_loaded":
                    if event.get("generation",self.editor._gen) != self.editor._gen:
                        continue
                    self.result = event["result"]
                    self.plan = event["plan"]
                    self._set_processing(False)
                    tracks = {track["stream_index"]: track for track in event["tracks"]}
                    for widget in ([] if self.projects.current else self.track_widgets):
                        track = tracks.get(widget["idx"])
                        widget["selected"].select() if track else widget["selected"].deselect()
                        if track:
                            widget["label"].delete(0, "end")
                            widget["label"].insert(0, track["label"])
                    if not self.projects.current:
                        self.output_entry.delete(0, "end")
                        self.output_entry.insert(0, str(Path(self.result["master"]).parent.parent))
                    self.editor.refrescar_layout()
                    self._load_trims_async(event.get("data"))
                    self._refresh_plan_buttons()
                    self.pipeline_title.configure(text=event.get("title", "Proyecto abierto"))
                    self.progress.set(1)
                    for stage in ("extract", "whisper", "master"):
                        self.stage_labels[stage].configure(text="Cargado", text_color=SUCCESS)
                    self._append_log("Metadata recuperada sin inferencia: " + str(self.result['master']))
                    if event.get("derived"):
                        self._append_log("Video recortado (proyecto hijo): la metadata y las capas "
                                         "vienen del padre; «Procesar pistas» y «Exportar bloques» "
                                         "no aplican aquí.")
                elif kind == "discovered":
                    if event["generation"] != self.editor._gen or self.result:
                        continue
                    for warning in event["warnings"][:8]:
                        self._append_log(warning)
                    pending = getattr(self, "_pending_child_master", None)
                    self._pending_child_master = None
                    if len(event["candidates"]) == 1:
                        self._load_project(event["candidates"][0]["path"])
                    elif event["candidates"]:
                        self._choose_discovered(event["candidates"])
                    elif pending and Path(pending).is_file():
                        # «Abrir el video recortado» sin catálogo: el master que escribió la exportación
                        self._load_project(str(pending))
                elif kind == "ui_error":
                    self.projects.pending = None
                    import_failed = self.sources.loading
                    if import_failed:
                        self.sources.loading = False
                        self.sources.queue.clear()
                    cancelled = self.cancel.is_set()
                    self._set_processing(False)
                    self.activity.error(cancelled)
                    for label in self.stage_labels.values():  # La etapa a medias ya no está en curso.
                        if label.cget("text") == "En curso":
                            label.configure(text="Cancelado" if cancelled else "Error",
                                            text_color=MUTED if cancelled else ERROR)
                    self._append_log(("Cancelado: " if cancelled else "ERROR: ") + event["error"])
                    self.editor.status("Operación cancelada." if cancelled else event["error"])
                    if not cancelled and str(self._worker_label or "").startswith("import"):
                        self._last_import_error = event["error"]
                    self._refresh_cycle_label()
                    self.flow.observe(event)
                    if event.get("title"):
                        self.f.after(1, lambda e=event: messagebox.showerror(e["title"], e["error"]))
            except Exception:  # El que falla se anota. Los demás avisos siguen llegando.
                self.f._root().report_callback_exception(*sys.exc_info())
        if self.codex.busy:
            self.codex.tick()
        self._poll_counter += 1
        if (self._poll_counter % 20 == 0 and self.result and self.trims is not None
                and not (self.worker and self.worker.is_alive())
                and not (self.review_dialog and self.review_dialog.winfo_exists())):
            views = Path(self.result["master"]).parent / "views"
            self._poll_proposal(views / "cuts.proposed.json", "_last_plan_stamp",
                                lambda path: self._import_plan(path, reuse_proposal=True))
            self._poll_proposal(views / "trims.proposed.json", "_last_trims_stamp",
                                self._import_trims)
            self._poll_proposal(views / "layers.proposed.json", "_last_layers_stamp", self._import_layers)
            self._poll_proposal(views / "topics.proposed.json", "_last_topics_stamp", self._import_topics)
            self._poll_proposal(views / "montaje.proposed.json", "_last_montage_stamp", self._import_montage)
            self._refresh_cycle_label()

    def _poll_proposal(self, path: Path, attribute: str, action):
        """La AI escribe su JSON fuera de la app: se importa solo cuando aparece o cambia."""
        if self.processing or (self.worker and self.worker.is_alive()):
            return
        stamp = self._stamp_of(path)
        if stamp is not None and stamp != getattr(self, attribute):
            setattr(self, attribute, stamp)
            action(path)

    @staticmethod
    def _stamp_of(path: Path):
        try:
            stat = Path(path).stat()
        except OSError:
            return None
        return (str(path), stat.st_mtime_ns, stat.st_size)

    def _mark_imported(self, path, attribute: str):
        """Un archivo importado a mano (o por un test) no debe volver a importarse en el
        sondeo siguiente: se sella con el mismo stamp que usa `_poll_proposal`."""
        stamp = self._stamp_of(Path(path))
        if stamp is not None:
            setattr(self, attribute, stamp)

    def _master_path(self) -> Path | None:
        if self.result:
            return Path(self.result["master"])
        if not self.info:
            return None
        root = Path(self._session_dir()) / "editorial"
        candidates = list(root.glob("*.editorial.master.json")) if root.is_dir() else []
        return candidates[0] if len(candidates) == 1 else None

    def _show_text(self, title: str, path: Path):
        if not path.is_file():
            messagebox.showerror("No disponible", f"No existe {path}")
            return
        window = ctk.CTkToplevel(self.f)
        window.title(title)
        window.geometry("900x650")
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(0, weight=1)
        textbox = ctk.CTkTextbox(window, wrap="word")
        textbox.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        textbox.insert("1.0", path.read_text(encoding="utf-8"))
        textbox.configure(state="disabled")

    def _show_conversation(self):
        if self.transcript:
            self.transcript.focus()
        elif self._lines and self.layers.store:
            from transcript_ui import Transcript
            self.transcript = Transcript(self)
        elif self.voices.review and self.voices.review.edits:
            self.editor.status("No quedan intervenciones activas. Restaura la detección desde el carril de voz.")
        elif self.result:
            self._conversation_file()
        else:
            self.editor.status("Procesa las voces para buscar en la transcripción.")

    def _conversation_file(self):
        master = self._master_path()
        if master:
            self._show_text("Conversación global", master.parent / "views" / "conversation.md")

    def _review_chunks(self):
        master = self._master_path()
        if master:
            self._background(lambda: self.events.put({"tipo": "review_ready", "path": master,
                                                      "master": read_json(master)}), label="review")

    def _import_external_json(self):
        """El esquema de la respuesta decide el flujo de importación."""
        master = self._master_path()
        if not master:
            return
        path = dialogs.open_file("Importar propuesta de la IA",
                                 [("JSON", ["*.json"]), ("Todos", ["*"])],
                                 remember="editorial_chunks")
        if not path:
            return
        try:
            proposal = read_json(path)
            schema = proposal.get("schema")
        except Exception as error:
            messagebox.showerror("JSON inválido", explain(error))
            return
        if schema == timeline_ai.SCHEMA:
            self.codex.import_timeline(proposal)
        elif schema == editorial_trims.SCHEMA_PROPOSAL:
            self._import_trims(Path(path))
        elif schema == "editorial-layers-proposal/1":
            self._import_layers(Path(path))
        elif schema == "editorial-topics-proposal/1":
            self._import_topics(Path(path))
        elif schema == "editorial-montage-proposal/1":
            self._import_montage(Path(path))
        else:
            self._import_plan(Path(path))

    def _refresh_plan_buttons(self):
        self.montage_changed()
        self._refresh_cycle_label()

    def _background(self, work, *, label):
        if self.processing or (self.worker and self.worker.is_alive()):
            return
        self.cancel = threading.Event()
        self._worker_label = label
        self._set_processing(True)
        if not self.info:  # Abajo aún pone cómo empezar.
            self.editor.status(self.pipeline_title.cget("text"))
        def guarded():
            try:
                work()
            except podcast_export.AlreadyExported as found:
                self.events.put({"tipo": "export_done", "path": str(found.path), "trimmed": label != "export:blocks",
                                 "repeated": True})
            except Exception as error:
                self.events.put({"tipo": "ui_error", "error": explain(error)})
        self.worker = threading.Thread(target=guarded, daemon=True)
        self.worker.start()

    def _import_plan(self, path, *, reuse_proposal=False):
        master = self._master_path()
        if master:
            self._mark_imported(path, "_last_plan_stamp")
            plan_before = copy.deepcopy(self.plan)
            def work():
                plan = editorial_pipeline.apply_agent_chunks(master, path, reuse_proposal=reuse_proposal)
                self.events.put({"tipo": "plan_loaded", "plan": plan, "history": "importar bloques",
                                 "plan_before": plan_before})
            self._background(work, label="import:plan")

    def _plan_reviewed(self):
        """«Revisar bloques» guardó el plan: recargarlo y registrarlo en el historial."""
        before = copy.deepcopy(self.plan)
        self._load_saved_plan()
        after = self.plan
        if after is not None and before != after:
            self.layers.history.record("revisar bloques", {"plan": before}, {"plan": after},
                                       {"plan": self.layers._doc_revision("plan")})

    def _load_saved_plan(self):
        master = self._master_path()
        path = master.parent / "views" / "chunks.json" if master else None
        try:
            self.plan = read_json(path) if path and path.is_file() else None
        except (ValueError, OSError) as error:
            self.plan = None
            self._append_log(f"No se pudo cargar la propuesta: {error}")
        self.editor.refrescar_layout()
        self._refresh_plan_buttons()

    def _open_project(self):
        path = dialogs.open_file("Master editorial del proyecto", [("JSON", ["*.json"])],
                                 remember="editorial_project")
        if not path:
            return
        self._load_project(path)

    def _choose_discovered(self, candidates):
        window=ctk.CTkToplevel(self.f)
        window.title("Varias versiones de metadata para este clip")
        window.geometry("750x300")
        for candidate in candidates:
            def choose(c=candidate):
                window.destroy()
                self._load_project(c['path'])
            ctk.CTkButton(window,text=candidate['name']+' · '+candidate['path'],command=choose).pack(
                fill="x",padx=12,pady=6)

    @property
    def _opening(self):
        """Se abre un proyecto. Añadir, mover o deshacer pistas también recarga todo, y ahí manda lo que dice ese cambio."""
        return self.projects.pending is not None or not self.projects.current

    def _load_project(self, path):
        # El medio debe estar cargado: la comparación por fingerprint permite mover
        # carpetas entre Windows y Linux sin confiar en rutas absolutas antiguas.
        if not self.info:
            messagebox.showwarning("Falta el medio", "Importa primero el video de este proyecto.")
            return
        source = self.info["path"]
        if self.projects.current and Path(path).resolve().parent != Path(source).parent / "editorial":
            messagebox.showwarning("Otro proyecto", "Abre el proyecto que contiene este máster desde Archivo.")
            return
        generation=self.editor._gen
        projects = self.projects
        title = (self.pipeline_title.cget("text") if not self._opening else
                 "Proyecto recuperado" if projects.current and projects.recovered else "Proyecto abierto")
        def work():
            master = read_master(path)
            if master.get("schema") != "editorial-master/1":
                raise ValueError("El archivo no es un master editorial.")
            if not podcast_export.source_matches(master, source, medios.inspeccionar(source)):
                raise ValueError("El proyecto pertenece a otro video.")
            saved = Path(path).parent / "views" / "chunks.json"
            plan = editorial_chunks.validate_plan(read_json(saved), master) if saved.is_file() else None
            self.events.put({"tipo": "project_loaded", "plan": plan,
                             "generation":generation, "derived": bool(master.get("derivation")),
                             "tracks": list(master["tracks"].values()), "data": master, "title": title,
                             "result": {"master": path, "source": source, "chunk_planner": "external"}})
        self._background(work, label="load:project")

    def _accept_cuts(self):
        if self.processing or self._is_child() or not self.plan or not self.info or not self.result:
            return
        master, plan, source = self._master_path(), self.plan, self.info["path"]
        if not self.projects.ready() or not self.projects.flush():
            return
        fmt = self._export_format(blocks=True)
        output = self.projects.exports('Render') or dialogs.open_dir("Carpeta para los videos cortados", remember="podcast_exports")
        if not output:
            return
        self.progress.set(0)
        shots = self.angles.frozen(())  # The blocks keep everything, also what the trims remove.
        def work():
            with editorial_pipeline._RunLock(master.parent / ".work"):
                destination = podcast_export.export_plan(master, plan, source, output, fmt=fmt, shots=shots,
                    cancel=self.cancel, progress_cb=lambda fraction: self.events.put(
                        {"tipo": "overall", "fraction": fraction}),
                    log_cb=lambda message: self.events.put({"tipo": "log", "message": message}))
            self.events.put({"tipo": "export_done", "path": str(destination)})
        self._background(work, label="export:blocks")

    # ================================================================ recortes ----
    def _trims_file(self) -> Path | None:
        master = self._master_path()
        return master.parent / "views" / "trims.json" if master else None

    def _load_trims_async(self, loaded=None):
        """Carga silenciosa (sin bloquear la UI): el master es grande; el documento de
        recortes se valida contra la identidad del medio y se arma el índice de bordes."""
        master = self._master_path()
        if not master:
            return
        path = master.parent / "views" / "trims.json"

        def work():
            try:
                data = loaded or read_master(master)
                duration = float(data["media"]["duration"])
                fingerprint = data["media"].get("fingerprint") or {}
                document = editorial_trims.load_document(path, fingerprint=fingerprint,
                                                         duration=duration)
                if document is None:
                    document = editorial_trims.new_document(fingerprint, duration)
                index = editorial_trims.BoundaryIndex(data)
                import editorial_layers
                store = editorial_layers.LayerStore(master.parent, data)
                from voice_review import Review
                self.events.put({"tipo": "layers_loaded", "master": str(master), "store": store,
                                 "voices": Review(master.parent, data)})
                self.events.put({"tipo": "trims_loaded", "master": str(master), "path": str(path),
                                 "doc": document, "index": index, "quiet": True})
            except Exception as error:
                self.events.put({"tipo": "edits_load_failed", "master": str(master), "error": explain(error)})
        threading.Thread(target=work, daemon=True, name="trims-load").start()

    def _record_layers(self, before: dict, label: str):
        """Registra en el historial las capas que una importación (worker) tocó:
        `before` = snapshots tomados en el hilo de UI antes de lanzar el trabajo."""
        controller = self.layers
        if not controller.store or not before:
            return
        after = {doc: controller._doc_snapshot(doc) for doc in before}
        controller.history.record(label, before, after,
                                  {doc: controller._doc_revision(doc) for doc in before})

    def _on_trims_loaded(self, event: dict):
        master = self._master_path()
        if not master or event.get("master") != str(master):
            return                             # llegó tarde: ya se abrió otro proyecto
        incoming = event["doc"]
        if (self.trims is not None and self.trims_path == Path(event["path"])
                and int(incoming.get("revision") or 0) < int(self.trims.get("revision") or 0)):
            # El worker leyó el documento y el timeline lo editó ANTES de que este evento
            # se procesara (la cola se vacía cada 100 ms): el vivo es más nuevo, no se pisa.
            if not event.get("quiet"):
                self._background_done()
            return
        trims_before = event.get("trims_before")
        self.trims = incoming
        if event.get("history") and trims_before is not None:
            self.layers.history.record(event["history"], {"trims": trims_before}, {"trims": self.trims},
                                       {"trims": self.layers._doc_revision("trims")})
        if str(event.get("history") or "").startswith("importar"):
            self._last_import_error = None
        self.trims_path = Path(event["path"])
        if event.get("index") is not None:
            self._boundary_index = event["index"]
        self.sel_cut = None
        self._drag_cut = None
        if "review_stale" in event:
            self._review_stale = bool(event["review_stale"])
        self._reindex_trims()
        self._refresh_trims_status()
        self.editor.refrescar_layout()
        if not event.get("quiet"):
            self._background_done()
        else:
            self._refresh_plan_buttons()
        if event.get("message"):
            self._say(event["message"])

    def _reindex_trims(self):
        cuts = self.trims["cuts"] if self.trims else []
        self._trim_starts = [cut["t_ini"] for cut in cuts]
        prefix = []
        maximum = float("-inf")
        for cut in cuts:
            maximum = max(maximum, cut["t_fin"])
            prefix.append(maximum)
        self._trim_pme = prefix
        self._skip_intervals = editorial_trims.enabled_intervals(self.trims)
        self._last_skip = None
        self.angles.edited()  # También rehace Con cortes y la lista «Por revisar».

    def _refresh_trims_status(self):
        # Solo envejece la revisión que se pidió fuera de la app: la de este archivo.
        stale = self._review_stale and bool(self.trims_path) and (
            self.trims_path.parent / "trim-agent-request.md").is_file()
        self.inspector.editing.show_trims(editorial_trims.stats(self.trims), stale)

    def _commit_trims(self, *, message: str | None = None):
        """Persiste tras cada mutación del usuario (JSON chico, escritura atómica)."""
        if self.trims is None or self.trims_path is None:
            return
        editorial_trims.sort_cuts(self.trims)
        try:
            editorial_trims.save_document(self.trims_path, self.trims)
        except Exception as error:
            self.editor.status(f"✗ no pude guardar los recortes: {error}")
        self._review_stale = True
        self._reindex_trims()
        self._refresh_trims_status()
        self._refresh_plan_buttons()
        self.editor._dibujar_timeline()
        if message:
            self.editor.status(message)

    def _silence_params(self) -> dict:
        min_gap = float(self.min_gap_entry.get().strip().replace(",", "."))
        margin = float(self.margin_entry.get().strip().replace(",", "."))
        if min_gap <= 0 or margin < 0:
            raise ValueError("el hueco mínimo debe ser positivo y el margen no negativo")
        return {"min_gap": min_gap, "keep_before": margin, "keep_after": margin}

    def _analyze_silences(self):
        master = self._master_path()
        if not master or not self.info:
            return
        try:
            params = self._silence_params()
        except ValueError as error:
            messagebox.showwarning("Parámetros", f"Revisa mín/margen: {error}")
            return
        path = master.parent / "views" / "trims.json"
        protected = [(r["t_ini"], r["t_fin"]) for zone in codex_podcast.author_zones(self.layers.all())
                     if zone["state"] == "accepted" for r in zone["ranges"]]
        chosen = self._selected_tracks()
        self.progress.set(0)
        self._append_log(f"Analizando huecos sin voz (mín {params['min_gap']:.1f}s, "
                         f"margen {params['keep_before']:.1f}s)…")

        def work():
            data = read_json(master)
            duration = float(data["media"]["duration"])
            fingerprint = data["media"].get("fingerprint") or {}
            document = editorial_trims.load_document(path, fingerprint=fingerprint, duration=duration)
            if document is None:
                document = editorial_trims.new_document(fingerprint, duration)
            audio = {track_id: master.parent / "tracks" / track_id / "audio.flac"
                     for track_id in data["tracks"]}
            if data.get("derivation") or data.get("retimed_from"):
                from editorial_projects import ensure_track_audio
                audio = ensure_track_audio(master, self.info["path"], cancel=self.cancel)
            analysis = editorial_trims.analyze_silences(
                data, audio_paths=audio, params=params, cancel=self.cancel,
                progress_cb=lambda fraction: self.events.put({"tipo": "overall", "fraction": fraction}),
                log_cb=lambda message: self.events.put({"tipo": "log", "message": message}))
            trims_before = copy.deepcopy(document)
            editorial_trims.apply_silence_analysis(document, analysis, protected)
            known = trims_before.get("silence")
            same = known and known["params"] == document["silence"]["params"] and document["cuts"] == trims_before["cuts"]
            if same:
                document = trims_before  # El mismo análisis otra vez, como con un doble clic. No hay nada que deshacer.
            else:
                editorial_trims.save_document(path, document)
            index = editorial_trims.BoundaryIndex(data)
            cuts = [cut for cut in document["cuts"] if cut["origin"] == "silence"]
            active = sum(cut["enabled"] for cut in cuts)
            known = {track.get("stream_index") for track in data["tracks"].values()}
            unheard = [track["label"] for track in chosen if track["stream_index"] not in known]
            self.events.put({"tipo": "trims_loaded", "master": str(master), "path": str(path),
                             "doc": document, "index": index, "quiet": False, "review_stale": True,
                             "history": "analizar silencios", "trims_before": trims_before,
                             "message": f"Silencios: {len(cuts)} recortes, " + (
                                 f"{active} activos y ya fuera del programa."
                                 + ("" if same else " ⌘Z los deshace.") if active else "ninguno activo.")
                             + (f" Sin contar {', '.join(unheard)}: falta transcribir." if unheard else "")})
        self._background(work, label="silence")

    def _import_trims(self, path):
        master = self._master_path()
        if not master:
            return
        self._mark_imported(path, "_last_trims_stamp")
        trims_path = master.parent / "views" / "trims.json"
        plan = self.plan

        def work():
            from editorial_layers_ui import lane_title

            data = read_json(master)
            trims_before = editorial_trims.load_document(
                trims_path, fingerprint=data["media"].get("fingerprint"),
                duration=float(data["media"]["duration"]))
            document, proposal = editorial_trims.import_proposal(
                trims_path, path, data, plan, fingerprint=data["media"].get("fingerprint"))
            index = editorial_trims.BoundaryIndex(data)
            flagged = sum(1 for cut in proposal["cuts"] if cut["warnings"])
            lane = next((l for l in editorial_trims.lanes(document) if l["lane_id"] == proposal.get("lane")),
                        None)
            where = f"en el carril «{lane_title(lane)}»" if lane else "en violeta"
            self.events.put({"tipo": "trims_loaded", "master": str(master), "path": str(trims_path),
                             "doc": document, "index": index, "quiet": False,
                             "history": "importar recortes de la AI", "trims_before": trims_before,
                             "message": (f"Propuesta de la AI ({proposal['planner']}"
                                         + (", modo profundo" if proposal.get("mode") == "deep" else "")
                                         + f"): {len(proposal['cuts'])} recortes de contenido"
                                         + (f", {flagged} con avisos" if flagged else "")
                                         + f". Aparecen {where}; revísalos antes de exportar.")})
        self._background(work, label="import:trims")

    def _prepare_review(self, mode="content"):
        """«Preparar para la AI → Solo recortes» (o «Recortes profundos», `mode="deep"`):
        el paquete de la Tarea 2. En modo profundo el pedido lleva `mode: deep` y
        `lane: ai-deep`, y la app declara el carril «Cortes profundos (AI)» al importar."""
        master = self._master_path()
        if not master or self.trims is None:
            self._append_log("Para pedir recortes hace falta la metadata y el documento de recortes "
                             "(Analizar silencios lo crea).")
            return
        plan, document = self.plan, self.trims
        digest = self.layers.snapshot()["source_layers_digest"] if self.layers.store else None
        deep = mode == "deep"

        def work():
            data = read_json(master)
            paths = editorial_trims.write_review_package(master.parent, data, plan, document,
                                                         mode=mode, layers_digest=digest)
            self.events.put({"tipo": "review_written", "request": paths["request"],
                             "hint": ("Pide a la AI la «Tarea 2 · modo profundo» de la skill; sus "
                                      "recortes irán al carril «Cortes profundos (AI)»." if deep else
                                      "Pide a la AI la Tarea 2 de la skill transcriptor; su "
                                      "trims.proposed.json se importa solo al aparecer.")})
        self._background(work, label="prepare:trims")

    def _prepare_review_deep(self):
        self._prepare_review(mode="deep")

    def _export_trims(self):
        if self.processing or not self.info or not self.result or self.trims is None:
            return
        fmt = self._export_format()
        if fmt == "copy":
            messagebox.showinfo("Copia exacta", "La copia sin recodificar no puede aplicar recortes: "
                                "elige otro formato de salida, o usa «Aceptar y exportar cortes» "
                                "para partir en bloques sin recortar.")
            return
        if not self.projects.ready() or not self.projects.flush():
            return
        if self.codex.review.pending:
            draft = self.projects.ask_draft(video=True)
            if not draft:
                return
            if draft == "apply":
                try:
                    self.codex.review.accept(ask=False)
                except ValueError as error:
                    messagebox.showerror("Exportar con recortes", str(error))
                    return
        if not editorial_trims.stats(self.trims)["enabled"]:
            messagebox.showinfo("Sin recortes activos", "Activa o crea al menos un recorte.")
            return
        master, plan, trims, source = self._master_path(), self.plan, self.trims, self.info["path"]
        output = self.projects.exports('Render') or dialogs.open_dir("Carpeta para los videos recortados", remember="podcast_exports")
        if not output:
            return
        # las capas visibles del padre (temas, pedidos, capas de la AI) viajan al hijo
        # remapeadas a su reloj; los recortes no (ya quedan aplicados)
        layers = self.layers.store.visible() if self.layers.store else None
        lane_order = list(self.layers.lane_order)
        shots = self.angles.frozen(self._skip_intervals)
        self.progress.set(0)
        summary = editorial_trims.stats(trims)
        self._append_log(f"Cortando {summary['enabled']} recortes "
                         f"({format_time(summary['removed_seconds'])}) "
                         + (f"en {len(plan['chunks'])} bloques…" if plan else "sobre el video completo…")
                         + (f" · {len(layers)} capa(s) viajan al hijo"
                            if layers and not podcast_export.mixes(fmt, self.info) else ""))

        def work():
            with editorial_pipeline._RunLock(master.parent / ".work"):
                destination = podcast_export.export_plan(
                    master, plan, source, output, trims=trims, fmt=fmt, layers=layers,
                    lane_order=lane_order, shots=shots, cancel=self.cancel,
                    progress_cb=lambda fraction: self.events.put({"tipo": "overall", "fraction": fraction}),
                    log_cb=lambda message: self.events.put({"tipo": "log", "message": message}))
            self.events.put({"tipo": "export_done", "path": str(destination), "trimmed": True})
        self._background(work, label="export:trims")

    def _offer_open_export(self, destination: Path):
        """Tras «Exportar con recortes»: si salió UN archivo, el botón «Abrir el video
        recortado» lo importa como medio y carga su proyecto hijo (por huella; si el
        descubrimiento no lo encuentra, por la ruta del master que escribió la exportación)."""
        self._export_child = None
        self.inspector.export.show_result(False)
        try:
            manifest = read_json(Path(destination) / "exports.json")
        except (OSError, ValueError):
            return
        files = [f for f in manifest.get("files") or [] if f.get("file")]
        if len(files) != 1:
            if len(files) > 1:
                self._append_log(f"{len(files)} videos exportados" + (
                    ": importa el que quieras seguir editando (la app encuentra su proyecto hijo sola)."
                    if files[0].get("project_master") else "."))
            return
        video = Path(destination) / files[0]["file"]
        child_master = Path(destination) / files[0]["project_master"] if files[0].get("project_master") else None
        self._export_child = (video, child_master)
        self.inspector.export.show_result(True)
        self._append_log("Pulsa «Abrir archivo exportado» en Salida para "
                         + ("seguir sobre el video corto. Se heredaron los temas y las capas." if child_master
                            else "verlo fuera de la app."))

    def _open_exported_child(self):
        pending = getattr(self, "_export_child", None)
        if not pending:
            return
        video, child_master = pending
        if not video.is_file():
            messagebox.showerror("No existe", f"No encuentro {video}")
            return
        if child_master is None:  # No hay nada que seguir editando. Cargarlo aquí dejaría el proyecto.
            if not dialogs.launch(video):
                self.editor.status(f"No se pudo abrir {video.name}. Está en {video.parent}.")
            return
        if not self.projects.ready() or not self.projects.flush():
            return
        self._pending_child_master = child_master
        self.inspector.export.show_result(False)
        self.editor.cargar(str(video))

    # ---- carriles: bloques (read-only) + recortes (interactivo); en modo Montaje, las
    # pistas de video del montaje ----
    def _cut_lanes(self):
        if self.montage.mode == "montage":
            return self.montage.lanes()
        return (self.codex.review.lane.lanes() + self.voices.lanes() + self.layers.lanes()
                + self.angles.lane.lanes() + self.sources.lanes())

    def _export_montage(self):
        """«Exportar montaje»: un solo video con los clips activos en su orden."""
        import editorial_montaje
        doc = self.montage.doc
        if self.processing:
            return
        if not self.info or not doc or not editorial_montaje.stats(doc)["enabled"]:
            messagebox.showinfo("Sin clips", "El montaje no tiene clips activos.")
            return
        fmt = self._export_format()
        if fmt == "copy":
            messagebox.showinfo("Copia exacta", "Unir tramos exige recodificar: elige otro formato de salida.")
            return
        if not self.projects.ready() or not self.projects.flush():
            return
        master = self._master_path() if self.result else None
        source = self.info["path"]
        work_dir = (master.parent if master else self.layers.store.root) / ".work"
        output = self.projects.exports('Render') or dialogs.open_dir("Carpeta para el montaje", remember="podcast_exports")
        if not output:
            return
        layers = self.layers.store.visible() if self.layers.store else None
        lane_order = list(self.layers.lane_order)
        frozen = copy.deepcopy(doc)
        shots = self.angles.frozen(self.angles.unused(doc))
        marks = copy.deepcopy(self.editor.reg.marcas) if self.editor.reg else []
        self.progress.set(0)
        summary = editorial_montaje.stats(doc)
        self._append_log(f"Montaje: {summary['enabled']} clips, {format_time(summary['program_seconds'])}…")

        def work():
            with editorial_pipeline._RunLock(work_dir):
                destination = podcast_export.export_montage(
                    master, frozen, source, output, fmt=fmt, layers=layers, lane_order=lane_order, marks=marks,
                    shots=shots,
                    cancel=self.cancel,
                    progress_cb=lambda fraction: self.events.put({"tipo": "overall", "fraction": fraction}),
                    log_cb=lambda message: self.events.put({"tipo": "log", "message": message}))
            self.events.put({"tipo": "export_done", "path": str(destination), "trimmed": True,
                             "montage": True})
        self._background(work, label="export:montage")

    def _import_layers(self, path):
        if not self.layers.store:
            return
        self._mark_imported(path, "_last_layers_stamp")
        snapshot = self.layers.snapshot()
        try:
            proposal = read_json(path)
            if not isinstance(proposal, dict):
                raise ValueError("Se esperaba un objeto JSON de capas.")
            ids = [layer["layer_id"] for layer in editorial_layers.proposal_layers(proposal)]
        except (OSError, ValueError, KeyError, TypeError) as error:
            self._last_import_error = f"Respuesta de capas inválida · {explain(error)}"
            self.editor.status(self._last_import_error)
            return
        if editorial_layers.zone_response_imported(self.layers.store, proposal):
            return
        before = {f"layer:{identifier}": self.layers._doc_snapshot(f"layer:{identifier}") for identifier in ids}
        original = self.layers.store
        updated = original.detached()
        def work():
            editorial_layers.merge_response(updated, proposal, snapshot)
            self.events.put({"tipo": "layers_imported", "before": before,
                             "original":original, "updated":updated})
        self._background(work, label="import:layers")

    def _prepare_zones(self):
        if not self.layers.store or not self._master_path() or self.trims is None:
            self.editor.status("Primero procesa las pistas de voz o abre un proyecto.")
            return
        try:
            path = editorial_layers.write_zone_request(self.layers.store, self.layers.snapshot())
            self.f.clipboard_clear()
            self.f.clipboard_append(f"Revisa mis zonas siguiendo el pedido local de {path.resolve()}")
            self._last_import_error = None
            self._refresh_cycle_label()
        except (ValueError, OSError) as error:
            self.editor.status(explain(error))
            return
        self.editor.status("Pedido copiado · Pégalo en tu agente para revisar tus zonas. La respuesta aparecerá en otro carril.")
        self._append_log(f"Pedido de zonas listo · {path}")

    def _audio_index(self, t):
        source, _ = self.editor._src_of(t)
        if source is None or not self._lines:
            return None
        return max(0, bisect_right(self._line_starts, source) - 1)

    def _draw_audio(self):
        """Show the current speaker and transcript in the otherwise empty video monitor."""
        canvas = self.editor.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 100 or height < 50:
            return
        cy = height / 2
        self._line_index = self._audio_index(self.editor.t_play)
        if self._line_index is None:
            if self._lines:
                return
            if self.info:
                self._draw_notice("Audio listo para revisar",
                                  "Pulsa Espacio para escuchar o procesa las pistas para ver el texto.")
            else:
                self._draw_notice(*self._welcome())
            return
        i = self._line_index
        line = self._lines[i]
        master = self.voices.master
        track = master["tracks"][line["track_id"]]["label"]
        speaker = master.get("speakers", {}).get(line.get("speaker_id"), {}).get("label")
        if line.get("unidentified"):
            speaker = "Sin identificar"
        caption = f"{track}  /  {speaker}" if speaker and speaker != track else track
        timecode = editorial_layers.clock(line["t_ini"]) + " – " + editorial_layers.clock(line["t_fin"])
        canvas.create_text(24, 22, anchor="w", text=caption, fill="#69d7a6", font=("TkDefaultFont", 13, "bold"))
        canvas.create_text(width-24, 22, anchor="e", text=timecode, fill="#a5b8ac", font=("TkFixedFont", 11))
        canvas.create_line(24, 42, width-24, 42, fill="#26382f")
        if height < 80:
            return
        text = canvas.create_text(24, cy+5, anchor="w", width=width-54, fill=TEXT,
                                  font=("TkDefaultFont", 18, "bold"), text=line["text"])
        bbox = canvas.bbox(text)
        if bbox and bbox[1] < 48:
            canvas.itemconfigure(text, font=("TkDefaultFont", 13))
            canvas.coords(text, 24, 52)
            canvas.itemconfigure(text, anchor="nw")
        elif i+1 < len(self._lines) and bbox and bbox[3] < height - 56:
            following = self._lines[i+1]
            hint = editorial_layers.clock(following["t_ini"]) + "    " + following["text"]
            from tkinter.font import Font
            font = Font(family="TkDefaultFont", size=12)
            canvas.create_text(24, height-26, anchor="w", fill="#9bab9f",
                               font=("TkDefaultFont", 12), text=editorial_layers.elide(font.measure, hint, width-54))

    def _welcome(self):
        """Lo que dice el monitor sin nada abierto: lo que está en marcha o, si no hay nada, por dónde empezar."""
        if self.processing:
            return (self.pipeline_title.cget("text"),)  # «Preparando micros y cámaras…», «Abriendo proyecto…».
        if self.agent.working:
            return "El agente se ocupa del episodio", "La franja de arriba cuenta por dónde va."
        return ("Empieza por Preparar episodio",
                "Elige de una vez todos los micros y las cámaras. La app los sincroniza, los transcribe y propone los "
                "cortes. Tú decides.",
                *(["Si prefieres que lo haga todo un agente, pulsa Agente."] if sys.platform == "darwin" else []))

    def _draw_notice(self, heading, *lines):
        """Un título y sus líneas en el centro del monitor. Si es bajo, sobra antes el dibujo que el texto."""
        canvas = self.editor.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        for waves, size, gap, shown in ((64, 12, 10, lines), (0, 12, 10, lines), (0, 11, 5, lines), (0, 11, 5, lines[:1]),
                                        (0, 11, 5, ())):
            canvas.delete("notice")
            y = waves
            for text, points, weight, color in ((heading, 19, "bold", TEXT), *((line, size, "normal", "#aabbb1")
                                                                               for line in shown)):
                item = canvas.create_text(width / 2, y, anchor="n", text=text, width=min(560, width - 44), fill=color,
                                          justify="center", font=("TkDefaultFont", points, weight), tags="notice")
                y = canvas.bbox(item)[3] + gap
            if y - gap <= height - 16:
                break
        if waves:
            for i, amplitude in enumerate((4, 9, 16, 8, 20, 27, 12, 18, 7, 11, 4)):
                x = width / 2 + (i - 5) * 7
                canvas.create_line(x, 27 - amplitude, x, 27 + amplitude, width=4, fill=ACCENT, capstyle="round",
                                   tags="notice")
        canvas.move("notice", 0, (height - (y - gap)) / 2)

    def _prepare_topics(self):
        """«Preparar para la AI → Solo temas»: Tarea 3 (ámbito = bloque seleccionado)."""
        if not self.layers.store or not self._master_path():
            self._append_log("Para analizar temas, abre o genera primero la metadata del medio.")
            return
        import editorial_topics
        scope = None
        if self.layers.selected and self.layers.selected[0] == "bloques" and self.layers.selected[1]:
            _, item = self.layers.find(*self.layers.selected[:2])
            scope = item["ranges"][0]
        snapshot = self.layers.snapshot()
        editorial_topics.prepare(self.layers.store.root,self.layers.store.master,snapshot,scope=scope)
        self._last_topics_stamp = None
        self._say("Tarea 3 lista: views/topics-agent-request.md. "
                  + ("Ámbito: bloque seleccionado." if scope else "Ámbito: medio completo.")
                  + " Pide a la AI ambas pasadas; la app valida el mapa entre ellas.")
        self._refresh_cycle_label()

    def _prepare_editorial(self):
        """«Preparar para la AI» (por defecto): temas (pasada 1) + paquete de revisión
        de recortes + views/editorial-agent-request.md con el orden de la Tarea 4."""
        master = self._master_path()
        if not self.layers.store or not master:
            self._append_log("Para preparar la revisión hace falta la metadata del medio.")
            return
        if self.trims is None:
            self._append_log("Todavía no hay documento de recortes: pulsa Analizar silencios primero "
                             "(o usa «Solo temas»).")
            return
        import editorial_topics
        snapshot = self.layers.snapshot()
        root = self.layers.store.root
        request = editorial_topics.prepare(root, self.layers.store.master, snapshot)
        self._last_topics_stamp = None
        plan, document = self.plan, self.trims
        digest = snapshot["source_layers_digest"]

        def work():
            data = read_json(master)
            editorial_trims.write_review_package(root, data, plan, document, layers_digest=digest)
            path = editorial_trims.write_editorial_request(root, data, plan, document, request)
            self.events.put({"tipo": "review_written", "request": path,
                             "hint": "Pide a la AI la Tarea 4 de la skill transcriptor (temas en dos "
                                     "pasadas y después recortes); cada respuesta se importa sola."})
        self._background(work, label="prepare:editorial")

    def _import_topics(self, path):
        if not self.layers.store:
            return
        import editorial_topics
        self._mark_imported(path, "_last_topics_stamp")
        snapshot = self.layers.snapshot()
        store = self.layers.store
        before = {}
        try:
            request = read_json(store.root / "views" / "topics-request.json")
            doc = "layer:" + (request.get("layer_id") or "")
            before = {doc: self.layers._doc_snapshot(doc)} if request.get("layer_id") else {}
        except (OSError, ValueError):
            pass
        updated = store.detached()
        def work():
            result = editorial_topics.import_proposal(updated, read_json(path), snapshot)
            self.events.put({"tipo":"topics_imported", "before": before,
                             "original":store, "updated":updated, **result})
        self._background(work, label="import:topics")

    def _on_playhead(self, t: float):
        """Reproducción con «saltar recortes»: al entrar en un recorte activo se re-arranca la
        sesión al final del recorte (una vez por recorte; el re-arranque tarda unos cientos
        de ms — es una ayuda de revisión, no el render)."""
        if self.transcript:
            self.transcript.update(t)
        self.angles.on_playhead(t)
        if self._lines and not self.info.get("video"):
            if self._audio_index(t) != self._line_index:
                self.editor._redibujar()
        if not self._skip_intervals or not self.skip_check.get() or self.montage.mode == "montage":
            return
        if self.editor.mapa_tiempo is not None:  # Con cortes ya no los reproduce, y `t` no es de Fuente.
            return
        if self.editor._reverse or not self.editor._playback_activo() or self.editor._warmup is not None:
            return
        starts = [start for start, _ in self._skip_intervals]
        index = bisect_right(starts, t) - 1
        if index < 0:
            return
        start, end = self._skip_intervals[index]
        if not (start <= t < end):
            return
        now = time.monotonic()
        if self._last_skip and self._last_skip[0] == index and now - self._last_skip[1] < 1.5:
            return
        self._last_skip = (index, now)
        self.editor._play(reiniciar=True, desde=min(end + 0.02, float(self.info["duracion"])))

    def activar(self):
        self.editor.activar()

    def desactivar(self):
        self.editor.desactivar()

    def cerrar(self):
        self.f.after_cancel(self._pump_timer)
        self.f.after_cancel(self.projects.timer)
        self.agent.close()
        self.flow.close()
        self.projects.flush(automatic=True)
        self.cancel.set()
        self.codex.cancel_sign_in()
        self.shorts.cancel_sign_in()
        self.mics.shutdown()
        self.editor.cerrar()
        if self.projects.current and not (self.worker and self.worker.is_alive()):
            self.projects.current.release()
