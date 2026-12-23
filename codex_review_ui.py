"""Revisión de versiones de Podcast. Vista previa separada del historial y de los cortes activos."""

from __future__ import annotations

import copy
from tkinter import messagebox

import customtkinter as ctk

import codex_conflicts as conflicts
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
    "checking": "Pendiente",
    "failed": "Revisión parcial",
    "invalid": "Con conflictos",
    "pending": "Sin revisar",
    "accepted": "Aplicada",
    "dismissed": "Descartada",
    "stale": "Otra edición",
}
ARCHIVED = podcast.ARCHIVED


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


def destroy_view(widget):
    """Cancelar solo los temporizadores del árbol que se va a destruir.

    CTkTextbox programa otra comprobación de scroll en cada ciclo. Tkinter
    elimina el comando al destruir el widget, pero Tcl conserva el temporizador
    y puede invocar un control posterior que haya reutilizado el mismo nombre.
    """
    commands = set()
    pending = [widget]
    while pending:
        child = pending.pop()
        commands.update(child._tclCommands or ())
        pending.extend(child.children.values())
    tk = widget.tk
    for timer in tk.splitlist(tk.call("after", "info")):
        script, _ = tk.splitlist(tk.call("after", "info", timer))
        if script in commands:
            tk.call("after", "cancel", timer)
    widget.destroy()


class DraftReview:
    def __init__(self, studio):
        self.studio = studio
        self.w = studio.w
        self.lane = DraftLane(studio)
        self.frame = None
        self.clear()

    def clear(self):
        self.current = None
        self.report = None
        self.issues = []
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
                self.instructions[self.editing] = self.feedback.get(), bool(self.manual and self.manual.get())
                self.editing = None
            destroy_view(self.frame)
            self.frame = None
            self.body = self.hint = self.versions = self.manual = self.feedback = None
            self.accept_btn = self.repair_btn = self.recheck_btn = None
            self.studio.composer.grid(row=3, column=0, sticky="nsew")
            if resume and not self.pending:
                self.restore()
                self.w._refresh_plan_buttons()

    def notify(self, text):
        if self.frame:
            if len(text) > 135 or "\n" in text:
                self.body.configure(state="normal")
                self.body.insert("1.0", text + "\n\n", "warning")
                self.body.see("1.0")
                self.body.configure(state="disabled")
                text = "Revisa el mensaje arriba. Puedes volver a intentarlo."
            self.hint.configure(text=text, text_color=WARNING)
        else:
            self.studio.status(text, True)

    def _preview(self, draft, index=0, *, compatible):
        self.current = draft
        self.compatible = compatible and draft["status"] not in ARCHIVED
        self.report = None
        self.problem_opening = None
        self.lane.set_preview([], [])
        result = draft.get("result")
        items = result.get("items") if isinstance(result, dict) else None
        self.items = items if isinstance(items, list) else []
        if self.compatible and isinstance(items, list):
            try:
                self.report = podcast.inspect_draft(self.studio.current_master(), self.w.layers.all(), self.w.trims, draft)
            except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                self.problem_opening = str(error)
                self.compatible = False
        self.issues = (self.report.problems if self.report and self.report.problems
                       else draft.get("issues", []))
        self.selected = index if 0 <= index < len(self.issues) else 0
        if self.report:
            self.lane.set_preview(self.report.ranges.values(), self.issues, self.selected)
        self.w.editor.refrescar_layout()
        self.w._refresh_plan_buttons()
        return self.compatible and self.report is not None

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
        self.accept_btn = self.repair_btn = self.recheck_btn = None
        self.manual = self.candidate = None
        self.parent_version = next((label.split()[0] for label, key in labels.items()
                                    if key == draft.get("parent")), None)
        issues = self.issues
        issue = issues[self.selected] if issues else None
        technical = bool(self.report and self.report.problems)
        applicable = compatible and podcast.can_apply(draft)
        incomplete = compatible and not technical and status in {"failed", "checking", "pending", "invalid"}
        summary = "Solo lectura"
        if technical:
            count = len(self.items)
            preserved = count - len(self.report.affected)
            parts = ["1 recorte guardado" if count == 1 else f"{count} recortes guardados"]
            if self.report.affected:
                parts.append(f"{preserved} sin conflicto local")
            parts.append("Continuidad pendiente")
            summary = "    ·    ".join(parts)
        elif incomplete:
            summary = "Validación técnica correcta    ·    Continuidad pendiente"
            if doc:
                summary += "    ·    " + clock(podcast.duration(doc))
        elif applicable:
            summary = "Pendiente de aplicar"
        if doc and not incomplete:
            count = len(draft["intervals"])
            cuts = "1 recorte" if count == 1 else f"{count} recortes"
            summary += f"    ·    {cuts}    ·    Duración prevista {clock(podcast.duration(doc))}"
        ctk.CTkLabel(panel, text=summary, text_color=MUTED, anchor="w").grid(row=1, column=0, sticky="ew")
        if issue:
            nav = row(2)
            pos = span(issue["start"], issue["end"])
            kind = "Conflicto" if technical else "Aviso"
            ctk.CTkLabel(nav, text=f"{kind} {self.selected + 1} de {len(issues)}    ·    {pos}",
                         font=ctk.CTkFont(size=13, weight="bold"), text_color=WARNING).pack(side="left")
            if issue["start"] is not None and compatible:
                button(nav, "Ir a Fuente", self.jump, 88).pack(side="right")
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
        hint = "Aplica esta versión para incluir los recortes en el timeline y en la exportación a Premiere."
        if status in ARCHIVED:
            hint = "Versión archivada. Puedes consultar sus decisiones y las demás versiones."
        elif self.problem_opening:
            hint = "No se pudo validar esta versión. Elige otro borrador para continuar."
        elif not compatible and self.compatible:
            hint = "No se guardó una propuesta completa. Vuelve a la versión anterior para intentarlo de nuevo."
        elif not compatible:
            hint = ("La fuente o la edición ha cambiado. Abre la secuencia original con sus recortes, voces y "
                    "marcas de entonces, o elige otra versión compatible.")
        elif incomplete:
            label = ("Reintentar solo la revisión con Codex" if status in {"checking", "failed"} and doc
                     else "Revisar la continuidad con Codex")
            self.recheck_btn = button(panel, label, self.recheck, 225, primary=True)
            self.recheck_btn.grid(row=5, column=0, sticky="ew", pady=4)
            hint = ("Codex comprobará el empalme corregido sin generar otros recortes." if draft.get("focus")
                    else "Codex revisará el texto del montaje conservado sin generar otra propuesta. Nada se aplicará.")
        elif technical:
            hint = "Revisa el motivo o vuelve a una versión anterior. Se conserva el montaje activo."
            if issue["numbers"] or issue["code"] in conflicts.GLOBAL and self.report.ranges:
                self._instruction(row(4), issue, technical=True)
                hint = ("Elige un recorte para recuperar tiempo. Codex solo podrá cambiar ese recorte."
                        if self.candidate else "Codex recibirá solo las decisiones señaladas y su contexto. "
                        "La corrección se guardará en otra versión.")
        elif issue and applicable:
            self._instruction(row(4), issue, technical=False)
            hint = ("Marca un solo recorte en la regla de Fuente para indicar dónde corregir."
                    if issue["start"] is None else "Codex creará otra versión. Los demás recortes se conservarán.")
        self.hint = ctk.CTkLabel(panel, text=hint, text_color=MUTED, wraplength=515, justify="left",
                                 anchor="w", height=36, font=ctk.CTkFont(size=12))
        self.hint.grid(row=6, column=0, sticky="ew")
        actions = row(7)
        if status not in ARCHIVED:
            button(actions, "Descartar versión", self.dismiss, 130).pack(side="left")
        if self.parent_version:
            button(actions, f"Ver {self.parent_version}", lambda: self.show(version=draft["parent"]),
                   85).pack(side="left", padx=8)
        if applicable:
            clean = status == "approved"
            label = "Aplicar al timeline" if clean else "Aplicar con avisos…" if issue else "Aplicar sin revisión…"
            self.accept_btn = button(actions, label, self.accept, 173, primary=clean)
            self.accept_btn.pack(side="right")

    def _instruction(self, row, issue, *, technical):
        self.editing = self.current["id"], self.selected
        text, checked = self.instructions.get(self.editing, ("", not technical and issue["start"] is None))
        if technical and issue["code"] in conflicts.GLOBAL:
            choices = [f"#{n} · {self._title(n)[:30]}" for n in self.report.ranges]
            self.candidate = ctk.CTkOptionMenu(row, values=choices, width=185, dynamic_resizing=False,
                                               fg_color=CARD, button_color="#35473c")
            self.candidate.set("Elegir recorte…")
            self.candidate.pack(side="right", padx=(10, 0))
        elif not technical or self.report.affected.difference(issue["numbers"]):
            label = "Todos los conflictos locales" if technical else "Usar rango de Fuente"
            self.manual = ctk.CTkCheckBox(row, text=label, checkbox_width=18, checkbox_height=18,
                                          fg_color=ACCENT, hover_color="#2d9168")
            self.manual.pack(side="right", padx=(12, 0))
            if checked:
                self.manual.select()
        self.feedback = ctk.CTkEntry(row, placeholder_text="Indicación para Codex (opcional)")
        if text:
            self.feedback.insert(0, text)
        self.feedback.pack(side="left", fill="x", expand=True)
        label = "Corregir solo los conflictos con Codex" if technical else "Corregir solo este aviso con Codex"
        self.repair_btn = button(self.frame, label, self.fix, 225, primary=True)
        self.repair_btn.grid(row=5, column=0, sticky="ew", pady=4)

    def _title(self, n):
        item = self.items[n - 1]
        return str(item.get("title") or "Sin título") if isinstance(item, dict) else "Decisión incompleta"

    def _describe(self, draft, issue):
        body = self.body
        body.tag_config("heading", foreground=SUCCESS)
        body.tag_config("warning", foreground=WARNING)
        body.tag_config("muted", foreground=MUTED)
        if self.problem_opening:
            body.insert("end", self.problem_opening + "\n\n", "warning")
        affected = self.report.affected if self.report else set()
        if issue:
            body.insert("end", (issue["note"] or "Revisar la continuidad del empalme.") + "\n", "warning")
            for n in issue.get("numbers", []):
                self._describe_cut(n, detail=True)
            if issue.get("left") or issue.get("right"):
                body.insert("end", "\nContexto en Fuente\n", "muted")
                body.insert("end", f"{issue['left']}  […]  {issue['right']}\n")
            body.insert("end", "\n")
        if len(self.issues) > 1:
            body.insert("end", "Todos los conflictos\n" if self.report and self.report.problems
                        else "Todos los avisos\n", "heading")
            for i, other in enumerate(self.issues):
                tag = f"issue-{i}"
                body.tag_config(tag, foreground=WARNING if i == self.selected else TEXT, underline=True)
                ids = " · ".join(f"#{n} {self._title(n)}" for n in other.get("numbers", []))
                body.insert("end", f"{i + 1}   {span(other['start'], other['end'])}   {ids}\n", tag)
                body.tag_bind(tag, "<Button-1>", lambda _, index=i: self.show(index))
                body.insert("end", other["note"] + "\n\n", "muted")
        note = draft.get("note")
        if note and not (self.report and self.report.problems) and (not issue or issue["note"] != note):
            body.insert("end", note + "\n\n", "muted" if draft.get("document") else "warning")
        if draft.get("changes"):
            body.insert("end", f"Cambios respecto a {self.parent_version or 'la versión anterior'}\n", "heading")
            names = {"restore": "Retirado", "shorten": "Acortado", "merge": "Combinados"}
            for change in draft["changes"]:
                before = "  ·  ".join(f"#{n} {span(*r) if r else 'sin tiempo'}"
                                      for n, r in zip(change["numbers"], change["previous"], strict=True))
                after = "  →  " + span(*change["range"]) if "range" in change else ""
                body.insert("end", f"{names[change['action']]}   {before}{after}\n")
                body.insert("end", change["reason"] + "\n\n", "muted")
        result = podcast.saved_result(draft)
        if isinstance(result, dict):
            corrected = draft.get("focus") or draft.get("changes")
            body.insert("end", "Corrección de Codex\n" if corrected else "Propuesta guardada\n", "heading")
            body.insert("end", str(result.get("summary", "")) + "\n")
        if not self.report and draft.get("document"):
            intervals = {tuple(pair) for pair in draft.get("intervals", [])}
            body.insert("end", "\nTiempos de la versión guardada\n", "heading")
            for cut in draft["document"]["cuts"]:
                a, b = cut["t_ini"], cut["t_fin"]
                if (a, b) in intervals:
                    body.insert("end", f"\n{span(a, b)}    ·    {cut.get('title', '')}\n", "heading")
                    body.insert("end", cut["reason"] + "\n")
        elif self.items:
            body.insert("end", f"\nRecortes de la versión · {len(self.items)}\n", "heading")
            for n in range(1, len(self.items) + 1):
                self._describe_cut(n, affected=n in affected)
        body.configure(state="disabled")

    def _describe_cut(self, n, *, detail=False, affected=False):
        item = self.items[n - 1]
        item = item if isinstance(item, dict) else {}
        r = self.report.ranges.get(n) if self.report else None
        heading = f"#{n}   {self._title(n)}"
        if r:
            heading += "    ·    " + span(*r)
        self.body.insert("end", "\n" + heading + "\n", "warning" if affected else "heading")
        a, b = item.get("first"), item.get("last")
        if detail or not r:
            self.body.insert("end", f"Palabras {a}–{b}    ", "muted")
        self.body.insert("end", str(item.get("reason") or "Sin motivo") + "\n")

    def jump(self):
        issue = self.issues[self.selected]
        if issue["start"] is None or not self.compatible:
            return
        try:
            self._verified()
        except (ValueError, OSError) as error:
            self.notify(str(error))
            return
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
        if not self.pending or draft != self.current or draft["basis"] != s.basis():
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
            if self.report.problems:
                candidate = None
                if self.candidate:
                    value = self.candidate.get()
                    if not value.startswith("#"):
                        raise ValueError("Elige primero qué recorte quieres cambiar.")
                    candidate = int(value.split()[0][1:])
                self.studio.send(repair={"parent": draft, "issue_index": self.selected, "candidate": candidate,
                                         "all_conflicts": bool(self.manual and self.manual.get()),
                                         "feedback": self.feedback.get().strip()})
                return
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
        if not self.pending or not podcast.can_apply(self.current):
            self.notify("Esta versión todavía no se puede aplicar.")
            return
        if self.current["status"] != "approved" and not messagebox.askyesno(
            "Aplicar propuesta de Podcast",
            "Hay avisos pendientes o la revisión no terminó. ¿Aplicar esta versión al timeline de todos modos?",
            parent=s.win, default="no",
        ):
            return
        try:
            draft = self._verified()
            podcast.inspect_draft(s.current_master(), self.w.layers.all(), self.w.trims, draft)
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
