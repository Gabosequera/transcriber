"""Revisión de la fuente y propiedades de la selección persistente del timeline."""

import customtkinter as ctk

import editorial_layers
import editorial_montaje
import keymap
from editorial_io import format_time
from editorial_layers_ui import lane_title
from toolbar_ui import Tooltip

from .components import Disclosure, button, check, enabled, grid_when, heading, note
from .theme import BORDER, CONTROL, INSET, LABEL, MUTED, SURFACE_RAISED, TEXT


def _preview(value):
    text = " ".join((value or "").split())
    return text if len(text) <= 100 else text[:99].rstrip() + "…"


def _state(item):
    origin = {"silence": "Silencio", "ai": "IA", "user": "Manual"}.get(item.get("origin"))
    state = {"proposed": "Propuesto", "accepted": "Aceptado", "disabled": "Desactivado"}[item["state"]]
    return f"{origin} · {state}" if origin else state


def _seconds(parent, row, label, default):
    note(parent, label).grid(row=row, column=0, sticky="ew", padx=(0, 8))
    field = ctk.CTkEntry(
        parent,
        width=64,
        height=CONTROL,
        fg_color=SURFACE_RAISED,
        border_color=BORDER,
        text_color=TEXT,
        border_width=1,
        corner_radius=4,
        font=ctk.CTkFont(size=LABEL),
    )
    field.insert(0, default)
    field.grid(row=row, column=1, sticky="e", pady=2)
    return field


class EditingView:
    def __init__(self, w, page):
        self.w = w
        self._last = None
        heading(page, "Selección").grid(row=0, column=0, sticky="ew", padx=INSET, pady=(12, 4))
        self.selection = note(page, "")
        self.selection.grid(row=1, column=0, sticky="ew", padx=INSET)
        self.edit_button = button(page, "Editar…", self._edit, tip=self._edit_tip)
        self.refresh_selection()

        heading(page, "Fuente").grid(row=3, column=0, sticky="ew", padx=INSET, pady=(16, 4))
        w.view_button = button(
            page,
            "Buscar en la transcripción",
            w._show_conversation,
            tip=lambda: keymap.tooltip_text("view.transcript"),
        )
        w.layers_button = button(
            page,
            "Organizar carriles",
            w.layers.manage,
            tip="Añade, renombra, reordena o elimina carriles del timeline.",
        )
        w.chunks_button = button(
            page, "Revisar bloques", w._review_chunks, tip="Edita títulos y límites del plan de bloques."
        )
        for row, control in enumerate((w.view_button, w.layers_button), start=4):
            control.grid(row=row, column=0, sticky="ew", padx=INSET, pady=(4, 0))
        w.view_button.configure(state="disabled")
        w.chunks_button.configure(state="disabled")

        heading(page, "Recortes").grid(row=7, column=0, sticky="ew", padx=INSET, pady=(16, 4))
        w.trims_status = note(page, "Procesa las voces para detectar silencios.")
        w.trims_status.grid(row=8, column=0, sticky="ew", padx=INSET)
        w.skip_check = check(page, "Saltar recortes al reproducir")
        w.skip_check.grid(row=9, column=0, sticky="w", padx=INSET, pady=8)
        Tooltip(
            w.skip_check,
            lambda: (
                keymap.tooltip_text("view.skip_trims")
                + "\nSe aplica a la reproducción de Fuente. La exportación usa los recortes activos."
            ),
        )
        self.silence_settings = Disclosure(page, "Ajustes de silencio")
        self.silence_settings.grid(row=10, column=0, sticky="ew", padx=INSET)
        settings = self.silence_settings.body
        w.min_gap_entry = _seconds(settings, 0, "Duración mínima (s)", "1.0")
        w.margin_entry = _seconds(settings, 1, "Margen por lado (s)", "0.3")
        w.silence_button = button(
            page,
            "Analizar silencios",
            w._analyze_silences,
            tip="Propone recortes en los huecos sin palabras ni risas en ninguna pista. "
            "Revisa el resultado en el carril de recortes.",
        )
        w.silence_button.configure(state="disabled")
        w.silence_button.grid(row=11, column=0, sticky="ew", padx=INSET, pady=(4, 12))

        box = w.montage_box = ctk.CTkFrame(page, fg_color="transparent")
        box.grid_columnconfigure(0, weight=1)
        heading(box, "Montaje").grid(row=0, column=0, sticky="ew", pady=(0, 4))
        w.montage_status = note(box, "Sin clips.")
        w.montage_status.grid(row=1, column=0, sticky="ew")
        w.keep_gaps = check(box, "Conservar huecos", w.montage.set_gap_policy)
        w.keep_gaps.grid(row=2, column=0, sticky="w", pady=(8, 0))
        Tooltip(
            w.keep_gaps,
            "Conserva negro y silencio en la reproducción, el video y el XML. "
            "Desmarca para unir los tramos sin mover los clips.",
        )

    def show_chunks(self, plan, available):
        """Sin un plan de bloques no hay nada que revisar, y un botón siempre gris no dice por qué."""
        grid_when(self.w.chunks_button, plan, row=6, column=0, sticky="ew", padx=INSET, pady=(4, 0))
        enabled(self.w.chunks_button, plan and available)

    def show_montage(self, doc, summary):
        w = self.w
        clips = summary and summary["total"]
        visible = w.info and (w.montage.mode == "montage" or clips or w.result)
        grid_when(w.montage_box, visible, row=12, column=0, sticky="ew", padx=INSET, pady=(4, 16))
        keep = (doc or {}).get("keep_gaps", True)
        if bool(w.keep_gaps.get()) != keep:
            (w.keep_gaps.select if keep else w.keep_gaps.deselect)()
        enabled(w.keep_gaps, doc and not w.processing and not w.montage.lent)  # Un short se guarda siempre sin huecos.
        if clips:
            target = float(doc.get("target_seconds") or 0)
            tracks = summary["tracks"] - 1 or 1
            origins = summary["by_origin"]
            text = (
                f"{clips} {'clip' if clips == 1 else 'clips'} · {summary['enabled']} en uso · "
                f"{format_time(summary['program_seconds'])}\n"
                f"{tracks} {'pista' if tracks == 1 else 'pistas'} · IA {origins['ai']} · Manual {origins['user']}"
            )
            if target:
                text += f" · Objetivo {target / 60:g} min"
        else:
            shortcut = keymap.pretty_chords("montage.add_selection")
            text = f"Añade una selección desde Fuente {shortcut} o crea un montaje desde Secuencia."
        if w.montage_status.cget("text") != text:
            w.montage_status.configure(text=text)

    def show_trims(self, summary, stale):
        n = summary["total"]
        if n:
            origins = summary["by_origin"]
            duration = format_time(summary["removed_seconds"]).removeprefix("00:")
            text = (
                f"{summary['enabled']} de {n} en uso · {duration} a quitar\n"
                f"Silencio {origins['silence']} · IA {origins['ai']} · Manual {origins['user']}"
            )
            if stale:
                text += "\nEl pedido para otro agente es anterior a estos recortes."
        elif self.w.result:
            text = "Analiza silencios o arrastra en el carril Recortes con la herramienta Corte (C)."
        else:
            text = "Procesa las voces para detectar silencios."
        self.w.trims_status.configure(text=text)

    def set_busy(self, active):
        enabled(self.edit_button, not active)

    def refresh_selection(self):
        """Solo al cambiar la selección o el documento, nunca al pasar el puntero."""
        props = self._selection_properties()
        if props == self._last:
            return
        self._last = props
        text, action = props
        self.selection.configure(text=text, text_color=TEXT if action else MUTED)
        if action:
            self.edit_button.configure(text=action)
        grid_when(self.edit_button, action, row=2, column=0, sticky="ew", padx=INSET, pady=(8, 0))

    def _selection_properties(self):
        w = self.w
        if not w.info:
            return "Importa medios para empezar a editar.", None
        if w.montage.mode == "montage":
            return self._clip_properties()
        if self._voice_selected():
            row, tid = w.voices.selection, w.voices.selected_track
            who = w.voices.review.labels.get(row["voice"], row["voice"])
            track = w.voices.master["tracks"][tid]["label"]
            times = editorial_layers.ranges_summary([row])
            return f"{_preview(who)} · {_preview(track)}\n{times}\n{_preview(row['text'])}", "Corregir voz…"
        proposed = w.codex.review.lane.detail()
        if proposed:
            item = proposed[1]
            text = f"{_preview(item['label'])} · {item['state'].capitalize()}"
            times = editorial_layers.ranges_summary(item["ranges"])
            return f"{text}\n{times}\n{_preview(item['comment'])}", "Revisar el borrador…"
        if len(w.layers.selection) > 1:
            return f"{len(w.layers.selection)} elementos seleccionados.", None
        selected = w.layers.selected
        if w.layers.store and selected and selected[1]:
            try:
                layer, item = w.layers.find(*selected[:2])
            except StopIteration:
                item = None
            if item:
                name = _preview(item["label"]) or _preview(lane_title(layer))
                if layer.get("kind") == "recortes" and name.startswith("cut-"):
                    name = "Recorte"
                times = editorial_layers.ranges_summary(item["ranges"])
                reason = _preview(item.get("comment"))
                action = "Editar recorte…" if layer.get("kind") == "recortes" else "Editar selección…"
                return f"{name} · {_state(item)}\n{times}\n{reason}".rstrip(), action
        return "Selecciona un elemento del timeline para ver sus propiedades.", None

    def _clip_properties(self):
        montage = self.w.montage
        if len(montage.selection) > 1:
            return f"{len(montage.selection)} clips seleccionados.", None
        if not montage.doc or not montage.selected:
            return "Selecciona un clip para ver sus tiempos de montaje y de fuente.", None
        try:
            clip = editorial_montaje.clip_by_id(montage.doc, montage.selected)
        except ValueError:
            return "Selecciona otro clip del montaje.", None
        tid = clip["track_id"]
        locked = any(t["track_id"] == tid and t.get("locked") for t in montage.doc["tracks"])
        clock = editorial_layers.clock
        name = _preview(clip["label"]) or "Clip"
        start, end = clock(clip["seq_ini"]), clock(editorial_montaje.seq_fin(clip))
        source = f"{clock(clip['source_ini'])} – {clock(clip['source_fin'])}"
        summary = (
            f"{name} · {tid} · {_state(clip)}\nMontaje {start} – {end}\n"
            f"Fuente {source} · {editorial_montaje.clip_seconds(clip):.2f} s"
        )
        if clip.get("reason"):
            summary += "\n" + _preview(clip["reason"])
        return (summary + "\nPista bloqueada.", None) if locked else (summary, "Editar clip…")

    def _voice_selected(self):
        return self.w.montage.mode == "source" and self.w.voices.selection is not None

    def _edit_tip(self):
        if self._voice_selected():
            return "Cambia el hablante de la intervención completa o de las palabras que elijas."
        return keymap.tooltip_text("edit.edit")

    def _edit(self):
        w = self.w
        if not w.projects.ready():
            return
        if self._voice_selected():
            w.voices.dialog(w.voices.selected_track, w.voices.selection)
        else:
            w.editor.ejecutar("edit.edit")
