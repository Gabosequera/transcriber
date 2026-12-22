"""Revisión de versiones de Podcast. Vista previa separada del historial y de los cortes activos."""

from __future__ import annotations

import copy
from tkinter import messagebox

import customtkinter as ctk

import codex_podcast as podcast
import editorial_trims as trims
from codex_lane import DraftLane
from editorial_io import format_time
from inspector.theme import MUTED, SUCCESS, TEXT, WARNING

CARD = "#202924"
ACCENT = "#23835f"
LABELS = {
    "approved": "Sin avisos",
    "warning": "Con avisos",
    "checking": "Revisión pendiente",
    "failed": "Revisión incompleta",
    "invalid": "No aplicable",
    "accepted": "Aplicada",
    "dismissed": "Descartada",
    "stale": "Otra edición",
}
ARCHIVED = {"accepted", "dismissed", "stale"}


def clock(t):
    return format_time(t).removeprefix("00:").removesuffix(".000")


def span(a, b):
    if a is None:
        return "Sin ubicación exacta"
    return clock(a) if a == b else f"{clock(a)} – {clock(b)}"


def button(row, text, command, width, *, primary=False):
    return ctk.CTkButton(
        row, text=text, command=command, width=width, height=33,
        fg_color=ACCENT if primary else CARD, hover_color="#2d9168" if primary else "#35473c",
    )


class DraftReview:
    def __init__(self, studio):
        self.studio = studio
        self.w = studio.w
        self.lane = DraftLane(studio)
        self.frame = None
        self.clear()

    def clear(self):
        self.current = None
        self.selected = 0
        self.compatible = False
        self.instructions = {}
        self.editing = None
        self.lane.set_preview([], [])

    @property
    def pending(self):
        return bool(self.compatible and self.current and self.current["status"] not in ARCHIVED)

    def hide(self, *, resume=True):
        if self.frame:
            if self.editing:
                self.instructions[self.editing] = self.feedback.get(), self.manual.get()
                self.editing = None
            self.frame.destroy()
            self.frame = None
            self.body = self.hint = self.versions = self.manual = self.feedback = None
            self.accept_btn = self.repair_btn = self.recheck_btn = None
            self.studio.composer.grid(row=3, column=0, sticky="nsew")
            if resume and not self.pending:
                self.restore()
                self.w._refresh_plan_buttons()

    def notify(self, text):
        if self.frame:
            self.hint.configure(text=text, text_color=WARNING)
        else:
            self.studio.status(text, True)

    def _preview(self, draft, index=0, *, compatible):
        self.current = draft
        issues = draft.get("issues", [])
        self.selected = index if 0 <= index < len(issues) else 0
        self.compatible = compatible
        applicable = podcast.can_apply(draft) and self.compatible
        self.lane.set_preview(draft["intervals"] if applicable else [], issues if applicable else [], self.selected)
        self.w.editor.refrescar_layout()
        self.w._refresh_plan_buttons()
        return applicable

    def restore(self):
        """Called after layers, voices, trims and the saved project view have loaded."""
        self.current = None
        self.lane.set_preview([], [])
        if not self.w.layers.store or not self.w.trims:
            return
        try:
            draft = self.studio.archive().active()
            if draft and draft["basis"] == self.studio.basis():
                self._preview(draft, compatible=True)
                self.w.editor.status("Podcast · Borrador guardado. Ábrelo en IA para revisarlo.")
        except (KeyError, TypeError, OSError, ValueError) as error:
            self.w._append_log(f"Borrador de Podcast · {error}")

    def receive(self, draft):
        label = LABELS[draft["status"]]
        warn = draft["status"] != "approved"
        self.w.pipeline_title.configure(text=f"Codex · Borrador · {label}", text_color=WARNING if warn else SUCCESS)
        self.studio.status(f"Borrador de Podcast guardado · {label}. Aún sin aplicar.", warn)
        self.show(version=draft["id"])
        if self.w.montage.mode == "source" and self.lane.lanes():
            self.w.editor.timeline_view.yview_moveto(0)

    def show(self, index=None, *, version=None):
        if self.studio.busy or not self.studio.win:
            return
        try:
            archive = self.studio.archive()
            recent = archive.list_recent()
            if not recent:
                self.notify("Todavía no hay borradores de Podcast para esta fuente.")
                return
            if not version:
                version = self.current["id"] if self.current else recent[0]["id"]
            draft = archive.load(version)
            if index is None:
                index = self.selected if self.current and self.current["id"] == version else 0
            self.hide(resume=False)
            self.studio.show_activity(False)
            compatible = self._preview(draft, index, compatible=self.studio.basis() == draft["basis"])
            labels = {
                f"V{len(recent) - i}  ·  {d['created'][8:10]}/{d['created'][5:7]} "
                f"{d['created'][11:16]}  ·  {LABELS[d['status']]}": d["id"]
                for i, d in enumerate(recent)
            }
            self._render(labels, compatible)
        except (KeyError, TypeError, ValueError, OSError) as error:
            self.notify(f"No se pudo abrir el borrador · {error}")

    def _render(self, labels, compatible):
        s, draft = self.studio, self.current
        s.composer.grid_forget()
        panel = self.frame = ctk.CTkFrame(s.win, fg_color="transparent")
        panel.grid(row=3, column=0, sticky="nsew", padx=20, pady=(6, 15))
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(3, weight=1)

        def row(n):
            box = ctk.CTkFrame(panel, fg_color="transparent")
            box.grid(row=n, column=0, sticky="ew", pady=4)
            return box

        head = row(0)
        ctk.CTkLabel(head, text="Borrador", font=ctk.CTkFont(size=16, weight="bold")).pack(side="left")
        self.versions = ctk.CTkOptionMenu(
            head, values=list(labels), width=278, dynamic_resizing=False, fg_color=CARD, button_color="#35473c",
            command=lambda name: self.show(version=labels[name]),
        )
        self.versions.set(next(k for k, v in labels.items() if v == draft["id"]))
        self.versions.pack(side="left", padx=12)
        button(head, "Volver al chat", self.hide, 105).pack(side="right")
        status = draft["status"]
        doc = draft.get("document")
        summary = "Pendiente de aplicar" if compatible else "Solo lectura"
        if doc:
            count = len(draft["intervals"])
            cuts = "1 recorte" if count == 1 else f"{count} recortes"
            summary += f"    ·    {cuts}    ·    Duración prevista {clock(podcast.duration(doc))}"
        ctk.CTkLabel(panel, text=summary, text_color=MUTED, anchor="w").grid(row=1, column=0, sticky="ew")
        issues = draft.get("issues", [])
        issue = issues[self.selected] if issues else None
        if issue:
            nav = row(2)
            pos = span(issue["start"], issue["end"])
            ctk.CTkLabel(nav, text=f"Aviso {self.selected + 1} de {len(issues)}    ·    {pos}",
                         font=ctk.CTkFont(size=13, weight="bold"), text_color=WARNING).pack(side="left")
            if issue["start"] is not None and compatible:
                button(nav, "Ir al aviso", self.jump, 88).pack(side="right")
            if len(issues) > 1:
                for step, symbol in ((1, "→"), (-1, "←")):
                    button(nav, symbol, lambda n=step: self.show((self.selected + n) % len(issues)), 35).pack(
                        side="right", padx=(0, 4)
                    )
        self.body = ctk.CTkTextbox(
            panel, height=95, wrap="word", fg_color=CARD, text_color=TEXT, border_spacing=11,
            font=ctk.CTkFont(size=14),
        )
        self.body.grid(row=3, column=0, sticky="nsew", pady=3)
        self._describe(draft, issue)
        incomplete = compatible and status in ("failed", "checking")
        if incomplete:
            self.recheck_btn = button(panel, "Reintentar solo la revisión con Codex", self.recheck, 225, primary=True)
            self.recheck_btn.grid(row=5, column=0, sticky="ew", pady=4)
        elif compatible and issue:
            instruction = row(4)
            self.manual = ctk.CTkCheckBox(instruction, text="Usar rango de Fuente", checkbox_width=18,
                                         checkbox_height=18, fg_color=ACCENT, hover_color="#2d9168")
            self.manual.pack(side="right", padx=(12, 0))
            self.editing = draft["id"], self.selected
            text, manual = self.instructions.get(self.editing, ("", issue["start"] is None))
            if manual:
                self.manual.select()
            self.feedback = ctk.CTkEntry(instruction, placeholder_text="Indicación para este aviso (opcional)")
            if text:
                self.feedback.insert(0, text)
            self.feedback.pack(side="left", fill="x", expand=True)
            self.repair_btn = button(panel, "Corregir solo este aviso con Codex", self.fix, 225, primary=True)
            self.repair_btn.grid(row=5, column=0, sticky="ew", pady=4)
        elif status == "invalid" and draft.get("parent"):
            button(panel, "Volver a la propuesta anterior", lambda: self.show(version=draft["parent"]),
                   225, primary=True).grid(row=5, column=0, sticky="ew", pady=4)
        hint = "Aplica esta versión para incluir los recortes en el timeline y en la exportación a Premiere."
        if incomplete:
            hint = "Codex comprobará la continuidad sin generar otros recortes."
        elif compatible and issue:
            hint = ("Marca un solo recorte en la regla de Fuente para indicar dónde corregir."
                    if issue["start"] is None else "Codex creará otra versión. Los demás recortes se conservarán.")
        elif podcast.can_apply(draft) and not compatible:
            hint = "La fuente o la edición ha cambiado. Esta versión no puede sobrescribir el timeline actual."
        elif status == "invalid":
            hint = "Se guardó la respuesta. Revisa el motivo o abre una versión anterior."
        elif status in ARCHIVED:
            hint = "Versión archivada. Puedes consultar sus decisiones y las demás versiones."
        self.hint = ctk.CTkLabel(panel, text=hint, text_color=MUTED, wraplength=515, justify="left",
                                 anchor="w", height=36, font=ctk.CTkFont(size=12))
        self.hint.grid(row=6, column=0, sticky="ew")
        actions = row(7)
        if status not in ARCHIVED:
            button(actions, "Descartar versión", self.dismiss, 130).pack(side="left")
        if compatible:
            clean = status == "approved"
            label = "Aplicar al timeline" if clean else "Aplicar con avisos…" if issue else "Aplicar sin revisión…"
            self.accept_btn = button(actions, label, self.accept, 173, primary=clean)
            self.accept_btn.pack(side="right")

    def _describe(self, draft, issue):
        body = self.body
        body.tag_config("heading", foreground=SUCCESS)
        body.tag_config("warning", foreground=WARNING)
        body.tag_config("muted", foreground=MUTED)
        if issue:
            body.insert("end", (issue["note"] or "Revisar la continuidad del empalme.") + "\n\n", "warning")
        note = draft.get("note")
        if note and (not issue or issue["note"] != note):
            body.insert("end", note + "\n\n", "muted" if draft.get("document") else "warning")
        result = draft.get("result")
        if isinstance(result, dict):
            body.insert("end", "Corrección de Codex\n" if draft.get("focus") else "Propuesta de Codex\n", "heading")
            body.insert("end", str(result.get("summary", "")) + "\n")
        intervals = {tuple(pair) for pair in draft.get("intervals", [])}
        for cut in draft.get("document", {}).get("cuts", []):
            a, b = cut["t_ini"], cut["t_fin"]
            if (a, b) in intervals:
                body.insert("end", f"\n{span(a, b)}    ·    {cut['title']}\n", "heading")
                body.insert("end", cut["reason"] + "\n")
        body.configure(state="disabled")

    def jump(self):
        issue = self.current["issues"][self.selected]
        a, b = issue["start"], issue["end"]
        if self.w.montage.mode != "source":
            self.w.set_mode("source")
        ed = self.w.editor
        ed._mover_playhead(a)
        ed.view = [max(0, a - 8), max(20, b - a + 16)]
        ed._clamp_view()
        ed._refresh_view(False)
        ed.timeline_view.yview_moveto(0)

    def _verified(self):
        s = self.studio
        if s.busy or self.w.processing or s.store is not self.w.layers.store:
            raise ValueError("Espera a que termine la operación del proyecto.")
        draft = s.archive().load(self.current["id"])
        if draft != self.current or not podcast.can_apply(draft) or draft["basis"] != s.basis():
            raise ValueError("Cambió el borrador o la edición. Vuelve a abrir Borradores.")
        return draft

    def recheck(self):
        try:
            self.studio.send(repair={"parent": self._verified(), "recheck": True})
        except (ValueError, OSError) as error:
            self.notify(str(error))

    def fix(self):
        try:
            draft = self._verified()
            focus = draft["issues"][self.selected].copy()
            if self.manual.get():
                if self.w.montage.mode != "source" or not self.w.editor.loop:
                    raise ValueError("Arrastra un rango en la regla de Fuente que incluya un solo recorte.")
                focus["start"], focus["end"] = self.w.editor.loop
            self.studio.send(repair={"parent": draft, "issue_index": self.selected,
                                     "focus": focus, "feedback": self.feedback.get().strip()})
        except (ValueError, OSError) as error:
            self.notify(str(error))

    def dismiss(self):
        try:
            self.studio.archive().update(self.current, status="dismissed")
        except (ValueError, OSError) as error:
            self.notify(str(error))
            return
        self.hide(resume=False)
        self.restore()
        self.w.editor.refrescar_layout()
        self.w._refresh_plan_buttons()
        self.w.pipeline_title.configure(text="Codex · Versión descartada", text_color=MUTED)
        self.studio.status("Versión descartada. El timeline sigue igual.")

    def accept(self):
        s = self.studio
        if self.current["status"] != "approved" and not messagebox.askyesno(
            "Aplicar propuesta de Podcast",
            "Hay avisos pendientes o la revisión no terminó. ¿Aplicar esta versión al timeline de todos modos?",
            parent=s.win, default="no",
        ):
            return
        try:
            draft = self._verified()
            doc = trims.validate_document(copy.deepcopy(draft["document"]), fingerprint=self.w.trims["media"],
                                           duration=self.w.trims["duration"])
            s._commit_cuts(doc, "Codex · " + draft["turn"]["options"]["editorial_pass"])
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
            self.notify(str(error))
            return
        self.hide()
        self.clear()
        self.w.layers._after_write()
        s.record_podcast(draft)
        try:
            s.archive().update(draft, status="accepted")
        except (ValueError, OSError) as error:
            s.status(f"Timeline actualizado. No se pudo archivar la versión · {error}", True)
