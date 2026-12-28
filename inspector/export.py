"""Intercambio de la vista activa y renderizado de recortes, montajes o bloques."""

import customtkinter as ctk

import keymap
import podcast_export

from .components import button, enabled, grid_when, heading, menu, note
from .state import Availability
from .theme import INSET

_EMPTY = "Importa medios para exportar una secuencia o renderizar archivos."


def _set_text(label, text):
    if label.cget("text") != text:
        label.configure(text=text)


def _render_action(parent, row, text, command, tip):
    action = button(parent, text, command, tip=tip)
    action.configure(state="disabled")
    action.grid(row=row, column=0, sticky="ew", pady=(12, 4))
    hint = note(parent, "")
    hint.grid(row=row + 1, column=0, sticky="ew")
    return action, hint


class ExportView:
    def __init__(self, w, page):
        self.w, self._view = w, None
        heading(page, "Secuencia editable").grid(row=0, column=0, sticky="ew", padx=INSET, pady=(12, 4))
        self.sequence = note(page, _EMPTY)
        self.sequence.grid(row=1, column=0, sticky="ew", padx=INSET, pady=(0, 4))
        w.exchange_buttons = {}
        for row, (title, suffix) in enumerate(
            (
                ("Premiere / Resolve · XML…", ".xml"),
                ("Final Cut Pro · FCPXML…", ".fcpxml"),
            ),
            start=2,
        ):
            action = button(
                page,
                title,
                lambda ext=suffix: w.projects.export_timeline(ext),
                tip="Elige dónde guardar la secuencia vinculada a los medios originales.",
            )
            action.configure(state="disabled")
            action.grid(row=row, column=0, sticky="ew", padx=INSET, pady=(4, 0))
            w.exchange_buttons[suffix] = action

        self.render = ctk.CTkFrame(page, fg_color="transparent")
        self.render.grid_columnconfigure(0, weight=1)
        heading(self.render, "Renderizar archivos").grid(row=0, column=0, sticky="ew")
        self.destination = note(self.render, "")
        self.destination.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        w.format_menu = menu(self.render, [f["label"] for f in podcast_export.FORMATS.values()], w._format_changed)
        w.format_menu.grid(row=2, column=0, sticky="ew")
        w.format_help = note(self.render, "")
        w.format_help.grid(row=3, column=0, sticky="ew", pady=(4, 0))

        w.trim_export_button, self.cuts = _render_action(
            self.render,
            4,
            "Exportar con recortes",
            w._export_trims,
            "Aplica los recortes activos de Fuente y omite los bloques vacíos. El proyecto hijo conserva las capas visibles.",
        )
        w.montage_export_button, self.clips = _render_action(
            self.render,
            6,
            "Exportar montaje",
            w._export_montage,
            lambda: keymap.tooltip_text("montage.export") + "\nIncluye la EDL y los XML compatibles.",
        )
        w.accept_button, self.blocks = _render_action(
            self.render,
            8,
            "Exportar bloques",
            w._accept_cuts,
            "Usa los límites del plan revisado. Genera un archivo por bloque sin aplicar recortes.",
        )
        w.open_export_button = button(
            self.render,
            "Abrir archivo exportado",
            w._open_exported_child,
            tip=lambda: str(w._export_child[0]) if w._export_child else "",
        )

    def show_result(self, visible):
        grid_when(self.w.open_export_button, visible, row=10, column=0, sticky="ew", pady=(12, 0))

    def refresh(self, state: Availability):
        w = self.w
        pending, lent = w.codex.review.pending, w.montage.lent
        for action in w.exchange_buttons.values():
            enabled(action, state.timeline)
        # Con un borrador pendiente, el botón pregunta qué hacer con él.
        enabled(w.trim_export_button, state.trimmed or pending and state.review and not state.copy)
        enabled(w.montage_export_button, state.render_montage)
        enabled(w.accept_button, state.blocks)
        enabled(w.open_export_button, not state.busy)
        enabled(w.format_menu, not state.busy)
        grid_when(self.render, state.media, row=4, column=0, sticky="ew", padx=INSET, pady=(20, 16))
        if not state.media:
            self._view = None
            _set_text(self.sequence, _EMPTY)
            return

        if state.montage_view:
            what = f"Short «{lent.title}»" if lent else "Montaje"
            self._view = f"{what} · " + ("Clips activos" if state.montage else "Activa o añade clips")
        elif pending:
            self._view = "Fuente · Hay cortes propuestos sin aplicar"
        else:
            self._view = "Fuente · Con recortes activos" if state.active_cuts else "Fuente completa"
        self.show_view()
        self._render_format(state)

        cuts = "Activa algún recorte en Fuente."
        if not state.processed:
            cuts = "Procesa las pistas antes de aplicar recortes."
        elif pending:
            cuts = "Hay cortes propuestos sin aplicar. Al exportar eliges si entran."
        elif state.active_cuts:
            cuts = (
                "Un archivo por bloque con contenido."
                if state.plan
                else "Un archivo con los recortes activos."
            )
        _set_text(self.cuts, cuts)
        gaps = "conservando huecos" if (w.montage.doc or {}).get("keep_gaps", True) else "sin huecos"
        _set_text(
            self.clips,
            f"Un archivo {'con el short' if lent else 'en orden de montaje'}, {gaps}."
            if state.montage
            else "Añade o activa un clip en Montaje.",
        )

        grid_when(w.accept_button, not state.child, row=8, column=0, sticky="ew", pady=(12, 4))
        grid_when(self.blocks, not state.child, row=9, column=0, sticky="ew")
        if not state.child:
            _set_text(
                self.blocks,
                self._blocks() if state.plan else "Se necesita un plan de bloques.",
            )

    def _blocks(self):
        fmt, info = self.w._export_format(blocks=True), self.w.info
        text = "Un archivo por bloque, sin recortes."
        if podcast_export.mixes(fmt, info):
            return text + " Con las voces en una sola pista no se crean proyectos para seguir editándolos."
        if fmt != self.w._export_format():
            return (f"{text} Salen en {podcast_export.FORMATS[fmt]['label']}, con cada micro en su pista "
                    "y un proyecto para seguir editándolos.")
        return text

    def show_view(self):
        """What the timeline will hold. The camera director also calls it, because it changes the answer."""
        if self._view:
            shots = " Cada cámara sale activada en sus planos." if self.w.angles.active else ""
            shape = (" Sale en el formato del episodio: el vertical se exporta desde la ventana de shorts."
                     if self.w.montage.lent and self.w.shorts.vertical else "")
            _set_text(self.sequence, f"{self._view}.{shape}{shots} Se vinculan los medios originales.")

    def _render_format(self, state: Availability):
        w = self.w
        fmt = w._export_format()
        spec = podcast_export.FORMATS[fmt]
        if w.format_menu.get() != spec["label"]:
            w.format_menu.set(spec["label"])
        extension = podcast_export.output_container(spec, w.info, bool(w.info.get("video")))
        folder = "Exports/Render del proyecto" if w.projects.current else "Elige la carpeta al exportar."
        _set_text(self.destination, f"{extension.upper()} · {folder}")
        help_text = spec["help"]
        if state.copy:
            if state.child:
                help_text = "Elige otro formato. Solo se pueden copiar bloques del proyecto original."
            elif state.synchronized:
                help_text = "Elige otro formato para conservar la sincronización de las pistas."
            elif not w.info.get("video"):
                help_text = "Solo bloques. Conserva el códec de audio original."
            else:
                help_text = (
                    "Solo bloques. Conserva el códec y ajusta cada inicio al fotograma clave anterior."
                )
        elif not w.info.get("video"):
            help_text = ("Solo audio · AAC en M4A, con todas las voces juntas en una sola pista. "
                         "Es un archivo final: no crea un proyecto para seguir editándolo."
                         if podcast_export.mixes(fmt, w.info) else
                         "Solo audio · AAC en M4A con cualquier formato de recodificación.")
        elif spec.get("mix") and not podcast_export.mixes(fmt, w.info):  # Con un solo micro sale igual que con el otro H.264.
            help_text = podcast_export.FORMATS[podcast_export.DEFAULT_FORMAT]["help"]
        if not (state.copy or spec.get("mix")) and len(w.info["pistas"]) > 1:
            help_text += (" Cada micro va en su pista y fuera de la app suele sonar solo la primera. "
                          f"Para compartirlo, elige «{podcast_export.FORMATS['share']['label']}».")
        _set_text(w.format_help, help_text)
