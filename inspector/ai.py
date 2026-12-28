"""Launch Studio without duplicating its chat, mode-specific drafts or preferences."""

import customtkinter as ctk

import hardware
from toolbar_ui import Tooltip

from .components import (
    Disclosure,
    button,
    enabled,
    grid_when,
    heading,
    lead,
    note,
)
from .theme import GAP, INSET


class AIView:
    def __init__(self, w, page):
        self.w = w
        heading(page, "Codex y Claude").grid(row=0, column=0, sticky="ew", padx=INSET, pady=(12, 4))
        self.hint = note(page, "")
        self.hint.grid(row=1, column=0, sticky="ew", padx=INSET, pady=(0, 12))
        w.ai_button = button(
            page,
            "Abrir conversación",
            w.codex.open,
            primary=True,
            tip="Retoma el último modo y su historial. Abrir la ventana no envía solicitudes.",
        )
        w.ai_button.grid(row=2, column=0, sticky="ew", padx=INSET)
        modes = ctk.CTkFrame(page, fg_color="transparent")
        modes.grid(row=3, column=0, sticky="ew", padx=INSET, pady=GAP)
        modes.grid_columnconfigure((0, 1, 2), weight=1, uniform="mode")
        w.direct_buttons = []
        for i, mode in enumerate(("Zonas", "Podcast", "Shorts")):
            shorts = mode == "Shorts"
            btn = button(
                modes,
                mode,
                (lambda: w.shorts.open()) if shorts else (lambda m=mode: w.codex.open(m)),
                tip="Busca shorts en el episodio ya cortado y los reúne para revisarlos y exportarlos." if shorts
                else f"Abre {mode} para revisar las instrucciones antes de enviar.",
            )
            btn.grid(row=0, column=i, sticky="ew", padx=2)
            w.direct_buttons.append(btn)
        w.zone_button = button(
            page,
            "Enviar zonas",
            w.codex.quick,
            tip="Puede enviar de inmediato con el agente y el modelo guardados y consumir uso de tu cuenta.",
        )
        w.cycle_label = note(page, "Sin pedido preparado.")
        self.draft = button(
            page, "Revisar borrador de Podcast", w.codex.review_issue,
            tip="Ver los cortes, corregir un aviso o aplicar la propuesta guardada.",
        )

        self.files = Disclosure(page, "Pasar archivos a otra IA")
        self.files.grid(row=7, column=0, sticky="ew", padx=INSET, pady=(4, 12))
        body = self.files.body
        w.timeline_ai_button = button(
            body,
            "Exportar timeline para IA…",
            w.codex.export_timeline,
            tip="Guarda la fuente completa en Markdown con voces, tiempos, zonas y recortes.",
        )
        w.agent_button = button(
            body,
            "Importar respuesta JSON…",
            w._import_external_json,
            tip="Los recortes de respuesta al Markdown se importan desactivados para revisión.",
        )
        self.copy = button(body, "Copiar zonas", w._prepare_zones)
        self.options = button(
            body,
            "Preparar pedido…",
            self._menu,
            tip="Revisión completa, temas, recortes, recortes profundos o montaje por temas.",
        )
        for i, btn in enumerate((w.timeline_ai_button, w.agent_button, self.copy, self.options)):
            btn.grid(row=i, column=0, sticky="ew", pady=(0, 4))
        minutes = ctk.CTkFrame(body, fg_color="transparent")
        minutes.grid(row=4, column=0, sticky="ew", pady=4)
        minutes.grid_columnconfigure(0, weight=1)
        note(minutes, "Montaje por temas (min)").grid(row=0, column=0, sticky="ew")
        w.montage_minutes = ctk.CTkEntry(minutes, width=60)
        w.montage_minutes.insert(0, f"{float(hardware.load().get('montage_target_minutes') or 15):g}")
        w.montage_minutes.grid(row=0, column=1)
        Tooltip(w.montage_minutes, "Duración objetivo solo para el pedido de montaje por temas (±15 %).")

    def _menu(self):
        import tkinter as tk

        menu = tk.Menu(self.options, tearoff=False)
        for key, (label, _) in self.w.AI_OPTIONS.items():
            menu.add_command(label=label, command=lambda k=key: self.w._ai_option(k))
        anchor = self.options
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()
            menu.destroy()

    def refresh(self, state):
        w = self.w
        watching = w.codex.busy and w.codex.win is not None
        label = "Ver actividad" if watching else "Abrir conversación"
        if w.ai_button.cget("text") != label:
            w.ai_button.configure(text=label)
        enabled(w.ai_button, state.codex or watching)
        lead(w.ai_button, watching)
        *modes, shorts = w.direct_buttons
        for btn in (*modes, w.zone_button):
            enabled(btn, state.codex)
        ready = state.processed and state.trims_loaded  # También durante una búsqueda, para seguirla.
        enabled(shorts, ready)
        lead(shorts, ready and not watching)
        enabled(w.agent_button, state.review)
        enabled(w.timeline_ai_button, state.markdown)
        for control in (self.options, self.copy, w.montage_minutes):
            enabled(control, state.review and state.layers)
        text = (
            "Elige un modo para revisar el agente, el modelo y las instrucciones o retoma el último chat."
            if state.processed
            else "Procesa las voces en Audio o abre un proyecto editorial para trabajar con Codex o Claude."
        )
        if watching:
            text = "Consulta la fase, la última señal y los resúmenes disponibles sin interrumpir el pedido."
        elif w.codex.review.pending:
            text = "Hay una propuesta guardada. Revisa el borrador antes de aplicar los recortes."
        grid_when(self.draft, w.codex.review.pending and state.processed, row=6, column=0,
                  sticky="ew", padx=INSET, pady=(0, GAP))
        enabled(self.draft, state.codex)
        if self.hint.cget("text") != text:
            self.hint.configure(text=text)
        grid_when(w.zone_button, state.processed, row=4, column=0, sticky="ew", padx=INSET)
        grid_when(w.cycle_label, state.processed, row=5, column=0, sticky="ew", padx=INSET, pady=(GAP, 12))
