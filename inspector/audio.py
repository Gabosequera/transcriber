"""Analysis options and voice selection summary. Processing stays in the workspace."""

import customtkinter as ctk

import diarization
import hardware
from toolbar_ui import Tooltip

from .components import (
    Disclosure,
    button,
    check,
    enabled,
    grid_when,
    heading,
    lead,
    menu,
    note,
)
from .theme import BODY, GAP, INSET, MUTED, TEXT


class AudioView:
    def __init__(self, w, page):
        self.w = w
        body = page.content
        self.title = heading(body, "Transcripción")
        self.title.grid(row=0, column=0, sticky="ew", padx=INSET, pady=(12, 4))
        self.summary = note(body, "")
        self.summary.grid(row=1, column=0, sticky="ew", padx=INSET, pady=(0, 12))

        self.settings = Disclosure(body, "Opciones de análisis", expanded=True)
        options = self.settings.body
        w.model_menu = menu(options, hardware.WHISPER_MODELS, width=144)
        w.model_menu.set(hardware.whisper_model())
        ctk.CTkLabel(options, text="Whisper", text_color=TEXT).grid(row=0, column=0, sticky="w")
        w.model_menu.grid(row=0, column=1, sticky="e", pady=(0, 8))
        w.step_checks = {}
        separate = diarization.preferred_model() == diarization.SHERPA
        for row, (key, label) in enumerate(
            (
                ("align", "Alinear palabras · MMS"),
                ("diarization", "Separar hablantes"),
                ("prosody", "Intensidad y emoción"),
                ("laughter", "Detectar risas"),
            ),
            1,
        ):
            control = check(options, label)
            if key != "diarization" or separate:
                control.select()
            control.grid(row=row, column=0, columnspan=2, sticky="ew", pady=2)
            w.step_checks[key] = control

        self.advanced = Disclosure(body, "Identificación de voces")
        speakers = self.advanced.body
        ctk.CTkLabel(speakers, text="Hablantes por pista").grid(row=0, column=0, sticky="w")
        w.speaker_count_menu = menu(speakers, ["Auto", *map(str, range(1, 9))], width=76)
        w.speaker_count_menu.grid(row=0, column=1, sticky="e")
        note(speakers, "Cambia el motor en Ajustes → Diarización local.").grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0)
        )

        self.stages = Disclosure(body, "Etapas del proceso")
        w.stage_labels = {}
        steps = (
            ("extract", "Preparar pistas"),
            ("whisper", "Whisper"),
            ("align", "Alineación"),
            ("diarization", "Hablantes"),
            ("prosody", "Prosodia"),
            ("laughter", "Risas"),
            ("master", "Proyecto editorial"),
        )
        for i, (key, label) in enumerate(steps):
            for j, text in enumerate((label, "—")):
                state = ctk.CTkLabel(
                    self.stages.body, text=text, text_color=MUTED, height=24, font=ctk.CTkFont(size=BODY)
                )
                state.grid(row=i, column=j, sticky="e" if j else "w")
            w.stage_labels[key] = state

        self.project = Disclosure(body, "Proyecto y ubicación")
        self.project.grid(row=5, column=0, sticky="ew", padx=INSET, pady=(0, GAP))
        folder = self.project.body
        w.output_entry = ctk.CTkEntry(folder, placeholder_text="Carpeta del proyecto")
        w.output_entry.grid(row=0, column=0, sticky="ew")
        Tooltip(w.output_entry, w.output_entry.get)
        w.output_button = button(folder, "Elegir carpeta…", w._pick_output)
        w.output_button.grid(row=1, column=0, sticky="ew", pady=GAP)
        w.open_project_button = button(
            folder,
            "Abrir proyecto editorial…",
            w._open_project,
            tip="Carga un máster editorial por su ruta.",
        )
        w.open_project_button.grid(row=2, column=0, sticky="ew")

        w.run_button = button(
            page,
            "Procesar pistas",
            w._process_tracks,
            primary=True,
            tip="Transcribe las pistas VOZ. Si ya hay algo hecho, puedes aprovecharlo.",
        )
        self.processed = False

    def refresh(self):
        from automatico_ui import unprepared

        w = self.w
        selected = [t["idx"] for t in w.track_widgets if t["selected"].get()]
        focused = sum(idx in w.mics.enabled for idx in selected)
        child = w._is_child()
        processed = bool(w.result)
        if processed != self.processed:
            self.processed = processed
            self.settings.set_open(not processed)
        title = "Transcripción disponible" if processed else "Transcripción"
        text = f"{len(selected)} de {len(w.track_widgets)} pistas de voz · {focused} con aislamiento"
        if child:
            text = "Este proyecto hereda las voces y la transcripción del original."
        elif not w.info:
            text = "Importa audio o video para elegir las pistas de voz."
        elif not w.track_widgets:
            text = "Añade una pista de audio para transcribir."
        elif not selected:
            text = "Marca VOZ en al menos una pista del timeline."
        elif focused and len(selected) < 2:
            text = "Marca otra pista VOZ o desactiva el aislamiento en Micrófonos."
        if self.title.cget("text") != title:
            self.title.configure(text=title)
        if self.summary.cget("text") != text:
            self.summary.configure(text=text)
        for row, section in enumerate((self.settings, self.advanced, self.stages), 2):
            grid_when(section, not child, row=row, column=0, sticky="ew", padx=INSET)
        grid_when(
            w.run_button,
            not (child or w.processing),
            row=1,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=INSET,
            pady=12,
        )
        done = w.transcribed
        action = {"done": "Volver a transcribir…", "partial": "Reanudar", None: "Procesar pistas"}[done]
        if w.run_button.cget("text") != action:
            w.run_button.configure(text=action)
        valid = selected and (not focused or len(selected) >= 2)
        ready = bool(w.info and valid and not child and not w.processing)
        enabled(w.run_button, ready)
        # Hecho ya, repetirlo no es el paso siguiente. Y mientras el azul lo lleve «Preparar episodio», transcribe él.
        lead(w.run_button, ready and done != "done" and not unprepared(w))
