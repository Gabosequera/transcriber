"""Revisión de versiones de Podcast. Vista previa separada del historial y de los cortes activos."""

from __future__ import annotations

import copy
from tkinter import messagebox

import customtkinter as ctk

import ai_agents
import codex_editor as edit
import codex_podcast as podcast
import codex_revision as revision
import draft_edits
import editorial_trims as trims
from codex_lane import DraftLane
from editorial_io import explain, finite_time, format_time, keep_aside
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
ALL, ONE, RANGE, WHOLE = "Todos los problemas", "Este problema", "Rango de Fuente", "Todo el montaje"
TARGETS = {ALL: "issues", ONE: "issue", RANGE: "range", WHOLE: "all"}
EDITS = "draft"  # Los ajustes, en el historial.
LOWER = " Para bajarlo, pide otra propuesta en IA → Podcast."  # El mínimo, tras decir cuánto falta.
PAUSE = {"keep": "se conserva", "tighten": "se acorta", "remove": "se quita"}
FAILURES = (KeyError, TypeError, ValueError, OSError, RuntimeError)


def clock(t):
    return format_time(t).removeprefix("00:").removesuffix(".000")


def span(a, b):
    if a is None:
        return "Sin ubicación exacta"
    return clock(a) if a == b else f"{clock(a)} – {clock(b)}"


def count(n, one, many):
    return f"1 {one}" if n == 1 else f"{n} {many}"


def look(w, a, b):
    """Pone el cabezal en un punto de Fuente y encuadra el tramo."""
    if w.montage.mode != "source":
        w.set_mode("source")
    program = w.angles.program
    if program and program.on:
        program.set(False)
    ed = w.editor
    ed._mover_playhead(a)
    ed.view = [max(0, a - 8), max(20, b - a + 16)]
    ed._clamp_view()
    ed._refresh_view(False)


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
        self._redraw = None  # El redibujado que espera a que Tk quede libre.
        self._edits = None, None  # (sesión, sus ajustes)
        self._damaged = False  # El archivo de ajustes no se pudo leer. Se aparta antes de escribir otro.
        self._material = None, None  # (transcripción con sus voces, lo que se reutiliza al ajustar)
        self.clear()

    def clear(self):
        self.current = None
        self.report = None
        self.issues = []
        self.selected = 0
        self.compatible = False
        self.instructions = {}
        self.editing = None
        self.visits = {}  # {versión: los ajustes que había al abrirla en la ventana}
        self._seen = None
        self.lane.set_preview([], [])

    @property
    def pending(self):
        return bool(self.compatible and self.current and self.current["status"] not in ARCHIVED)

    @property
    def proposal(self):
        """Los recortes como quedarían al aplicar, con los ajustes, o None. El mismo objeto mientras nada cambie."""
        return self.report.document if self.pending and self.report else None

    # ---- ajustes ----
    @property
    def edits(self):
        """El documento de ajustes de la sesión abierta, sean del borrador que sean."""
        store = self.w.layers.store
        if self._edits[0] is not store:
            speech, self._damaged = self.studio.speech, False
            try:
                doc = draft_edits.load(self._path, speech)
            except ValueError as error:
                doc, self._damaged = draft_edits.new(speech), True
                self.w._append_log(str(error))
            self._edits = store, doc
        return self._edits[1]

    @property
    def _path(self):
        return self.w.layers.store.root / "views" / draft_edits.FILE

    def _save(self, doc):
        kept = keep_aside(self._path) if self._damaged else ""
        self._edits = self.w.layers.store, draft_edits.save(self._path, doc)
        self._damaged = False
        if kept:
            text = f"No se pudieron leer tus ajustes anteriores del borrador. Ese archivo se conserva aparte · {kept}"
            self.w.f.after(1, self.studio.status, text, True)  # Después del mensaje del ajuste, que lo taparía.

    def _scope(self, draft):
        """Qué señalan las claves de una propuesta. Al descartar palabras cambian los números, y en la pasada de
        silencios una clave nombra el hueco entre dos palabras y no las palabras."""
        gaps = draft["turn"]["options"].get("editorial_pass") == "Silencios"
        return (draft.get("said") or self.studio.said).rpartition("/")[2] + ("-gaps" if gaps else "")

    def _adjustments(self, draft):
        """Los ajustes vistos desde una propuesta: en `edits`, los que señalan lo mismo que ella. En `others`, el resto.

        Sin `scope`, nadie ha ajustado todavía una propuesta como esta."""
        doc, scope = self.edits, self._scope(draft)
        others = dict(doc.get("others", {}))
        if doc.get("scope", scope) == scope and scope not in others:
            away = doc.get("away")
            if draft_edits.own(doc) or not away:
                return doc
            last = list(away)[-1]  # Se acaba de volver a transcribir. Lo que se guarde aquí ya no se trae otra vez.
            left = {**away, last: {k: v for k, v in away[last].items() if k != "at"}}
            return {**doc, "away": left, "edits": self._bring(away[last], draft)}
        if "scope" in doc:
            others[doc["scope"]] = doc["edits"]
        mine = self._bring(doc, draft)  # Lo último que se ajustó manda sobre lo que se guardó antes para este ámbito.
        own = {"scope": scope, "edits": {**others.pop(scope), **mine}} if scope in others else {"edits": mine}
        return {**{k: v for k, v in doc.items() if k not in ("scope", "at")}, "others": others, **own}

    def _bring(self, doc, draft):
        """Al cambiar los números de las palabras, los ajustes que señalan los mismos segundos que esta propuesta."""
        if not doc.get("edits") or draft.get("said") != self.studio.said:
            return {}
        gaps = [scope.endswith("-gaps") for scope in (doc.get("scope", ""), self._scope(draft))]
        return draft_edits.renumbered(doc, self._places(draft)) if gaps[0] == gaps[1] else {}

    def edits_for(self, draft):
        """Los ajustes que valen para esta propuesta, los hiciera la persona en esta o en otra que tenga ese corte.
        Con None valen los que se guardaron con ella."""
        doc = self._adjustments(draft)
        return doc if "scope" in doc or doc["edits"] else None

    def touched(self):
        """{clave: ajuste} de lo que se ve."""
        doc = self.edits_for(self.current)
        return draft_edits.changes(self.current.get("edits") if doc is None else doc)

    @property
    def material(self):
        if self._material[0] is not self.w.voices.master:
            self._material = self.w.voices.master, edit.Material(self.w.voices.master)
        return self._material[1]

    def _inspect(self, draft, edits):
        w = self.w
        return podcast.inspect_draft(self.studio.current_master(), w.layers.all(), w.trims, draft, edits,
                                     material=self.material, basis=self.studio.basis())

    def find(self, key):
        """El corte del borrador con esa clave, o la pausa medida si se conserva. None si no está."""
        report = self.report
        rows = [*report.pieces, *report.pauses] if report else []
        return next((row for row in rows if row["key"] == key), None)

    def _piece(self, key):
        if not self.pending or not self.report:
            raise ValueError("Abre un borrador vigente antes de ajustar sus cortes.")
        row = self.find(key)
        if row is None:
            raise ValueError("Ese corte ya no está en el borrador.")
        return row

    def set_range(self, key, a, b):
        """Mueve los bordes de un corte, en segundos de Fuente. None deja ese borde donde lo puso la propuesta."""
        piece, own = self._piece(key), self.touched().get(key, {})
        lo, hi = piece.get("limits") or (0.0, self.w.trims["duration"])

        def side(value, name):
            if value is None:
                return None
            value = min(max(finite_time(value, name="Borde"), lo), hi)
            # Un borde que no se mueve sigue a la propuesta, aunque la siguiente versión lo cambie.
            return own.get(name) if abs(value - piece[name]) <= 0.001 else value

        if a is not None and b is not None and min(b, hi) - max(a, lo) < trims.MIN_CUT_SECONDS:
            raise ValueError(f"El corte debe durar al menos {trims.MIN_CUT_SECONDS:.2f} s.".replace(".", ",", 1))
        a, b = side(a, "t_ini"), side(b, "t_fin")
        return self._adjust("ajustar corte del borrador", key, lambda doc: draft_edits.with_range(doc, key, a, b))

    def set_keep(self, key, keep):
        """True conserva ese material, False lo quita aunque la propuesta lo conserve y None no decide."""
        self._piece(key)
        label = {True: "conservar", False: "quitar"}.get(keep, "restaurar") + " corte del borrador"
        return self._adjust(label, key, lambda doc: draft_edits.with_keep(doc, key, keep))

    def restore_piece(self, key):
        """Olvida los ajustes de un corte y vuelve a lo que proponía el borrador."""
        self._piece(key)
        return self._adjust("restaurar corte del borrador", key, lambda doc: draft_edits.without(doc, key))

    def _adjust(self, label, key, change):
        """Un ajuste es una entrada del historial. Si no cabe, lo explica y todo sigue como estaba."""
        s, w, draft = self.studio, self.w, self.current
        if s.busy or w.processing or (w.worker and w.worker.is_alive()):
            raise ValueError("Espera a que termine el trabajo en curso.")
        before = self.edits_for(draft) or {**self._adjustments(draft), "edits": dict(self.touched())}
        doc = {**change(before), "scope": self._scope(draft)}
        if doc["edits"] == before["edits"]:
            return self.find(key)
        at = {**doc.get("at", {}), **self._places(draft)}
        doc["at"] = {k: at[k] for k in doc["edits"] if k in at}
        report = self._inspect(draft, doc)
        self._refuse(key, doc["edits"].get(key, {}), report)
        self._transact(label, [EDITS], lambda: self._save(doc))
        if self.visits:  # Se ha elegido en la ventana, que quizá siga abierta al salir de la app.
            self.current = draft = self._settle(draft)
        self._show(draft, report, self.selected)
        self._seen = self._state(draft)
        self._publish()
        self._refresh_frame()
        return self.find(key)

    def _refuse(self, key, touch, report):
        """Lo que la app no puede hacer con ese ajuste se dice antes de guardarlo."""
        if self.report.document and not report.document:
            raise ValueError(self._blocked(report))
        misfits = [[n["note"] for n in r.notices if n["code"] == "edits"] for r in (self.report, report)]
        if len(misfits[1]) > len(misfits[0]):
            raise ValueError("Ese borde no cabe junto a lo protegido.")
        piece = next((p for p in report.pieces if p["key"] == key), None)
        row = next((r for r in report.pauses if r["key"] == key), None)
        if touch.get("keep") is False:
            if piece and not piece["enabled"]:
                raise ValueError(next((p["note"] for p in report.problems if set(p["numbers"]) & set(piece["numbers"])),
                                      "Ese contenido está protegido por otro ajuste."))
            if row and row["action"] == "keep":
                raise ValueError(f"Esta pausa no se puede quitar. {row['reason']}")
        elif {"t_ini", "t_fin"} & set(touch) and not touch.get("keep") and row and row["action"] == "keep":
            raise ValueError(f"Con ese borde la pausa no se cortaría. {row['reason']}")

    @staticmethod
    def _blocked(report, way_out=""):
        """Por qué no se puede aplicar. Si es por la duración mínima, `way_out` dice dónde se cambia."""
        problem = next((p for p in report.problems if not p["numbers"]), {"note": "El ajuste no es válido.", "code": ""})
        return problem["note"] + way_out * (problem["code"] == "duration")

    def _transact(self, label, docs, write):
        self.w.layers.register(EDITS, lambda: self.edits, self._save)
        self.w.layers.transact(label, docs, write)

    # ---- vista ----
    def hide(self, *, resume=True):
        if self._redraw:  # Era para este panel. Si llegara tarde, destruiría a medias el que venga después.
            self.w.f.after_cancel(self._redraw)
            self._redraw = None
        if self.frame:
            if self.editing:
                self.instructions[self.editing] = self.feedback.get("1.0", "end-1c"), self.target.get()
                self.editing = None
            destroy_view(self.frame)
            self.frame = None
            self.body = self.hint = self.versions = self.target = self.feedback = None
            self.accept_btn = self.repair_btn = self.recheck_btn = None
            self.studio.composer.grid(row=3, column=0, sticky="nsew")
            if resume and not self.pending:
                self.restore()
                self.w._refresh_plan_buttons()

    def leave(self):
        """Se cierra la ventana. Con una versión ya aplicada, mirar otra no la deja puesta si no se ha ajustado nada."""
        visits, self.visits = self.visits, {}
        if not self.pending:
            return
        if visits.get(self.current["id"]) == self.edits["edits"]:
            try:
                applied, draft, passed = self._standing()
            except FAILURES as error:
                self.w._append_log(f"Borrador de Podcast · {error}")
                return
            if applied and (passed or not draft or draft["id"] != self.current["id"]):
                self.restore()
                return
        if (draft := self._settle(self.current)) is not self.current:
            self.current, self._seen = draft, self._state(draft)

    def _settle(self, chosen=None, *, spare=()):
        """La versión que elige la persona es la que vuelve al abrir el proyecto, y deja atrás la que eligió antes.

        Anota cuál era entonces la más reciente, aunque ya esté cerrada: solo otra posterior manda sobre la elegida.
        Devuelve la elegida como ha quedado guardada."""
        archive = self.studio.archive()
        newest = archive.newest()
        for row in archive.list_recent():
            mine = bool(chosen) and row["id"] == chosen["id"]
            if row["status"] in ARCHIVED or row["id"] in spare:
                continue
            try:
                draft, ahead = chosen if mine else archive.load(row["id"]), newest if mine else None
                if draft.get("ahead") != ahead:
                    draft = archive.update(draft, ahead=ahead)
                if mine:
                    chosen = draft
            except (OSError, ValueError) as error:
                self.w._append_log(f"Borrador de Podcast · {explain(error)}")
        return chosen

    def renamed(self):
        """El borrador sigue abierto al cambiar de agente. Cualquiera de los dos puede continuarlo."""
        if self.frame:
            self.show()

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

    def _state(self, draft):
        return (draft["id"], draft["_digest"], self.studio.basis(), id(self.w.voices.master), self.edits["revision"],
                self.studio.said)

    def follow(self):
        """Han cambiado los recortes, las voces, las zonas o los ajustes, quizá al deshacer.

        El borrador se calcula otra vez sobre lo que hay ahora. Solo se esconde si cambia lo que se dice."""
        draft, project = self.current, self.w.projects.current
        if not draft or draft["status"] in ARCHIVED or not self.studio.ready() or not self.w._master_path():
            return
        if project and project.gone:
            return  # Sin la carpeta nada ha podido cambiar, y calcularlo la necesita. Se mira cuando vuelva.
        state, seen, shown, whole = self._state(draft), self._seen, self.pending, self.proposal
        if state == seen:
            return
        compatible = self.studio.compatible(draft)
        if shown and not compatible and state[-1] == seen[-1]:
            self.studio.recognize(draft)  # Los anteriores solo valían sobre los recortes de partida.
            compatible = True
        self._preview(draft, self.selected, compatible=compatible)
        self._refresh_frame()
        if shown and not self.pending or whole and not self.proposal:
            # Después del mensaje de la propia acción, que si no taparía este.
            self.w.f.after(1, self._explain_hidden, draft["id"], "Rehacer" if self.w.layers.undoing else "Deshacer")

    def _explain_hidden(self, identifier, way_back):
        if self.proposal or not self.current or self.current["id"] != identifier:
            return
        self.studio.status(
            "Con ese cambio el borrador no se puede aplicar. " + self._blocked(self.report, LOWER) if self.pending else
            f"El borrador no se puede mostrar · {self.problem_opening}" if self.problem_opening else
            f"El borrador se ha ocultado porque ha cambiado lo que se dice. {way_back} lo recupera.", True)

    def _preview(self, draft, index=0, *, compatible):
        self.current = draft
        self.compatible = compatible and draft["status"] not in ARCHIVED
        self.problem_opening = None
        self._seen = self._state(draft)
        result, report = draft.get("result"), None
        items = result.get("items") if isinstance(result, dict) else None
        self.items = items if isinstance(items, list) else []
        if self.compatible and isinstance(items, list):
            try:
                report = self._inspect(draft, self.edits_for(draft))
            except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                self.problem_opening = explain(error)
                self.compatible = False
        self._show(draft, report, index)
        return self.compatible and self.report is not None

    def _show(self, draft, report, index):
        self.report = report
        self.issues = podcast.open_issues(report, draft)
        self.selected = index if 0 <= index < len(self.issues) else 0
        if report:
            self.lane.set_preview(report.intervals, self.issues, self.selected, pieces=report.pieces,
                                  pauses=report.pauses)
        else:
            self.lane.set_preview([], [])

    def _publish(self):
        """El programa, los planos, la lista por revisar y la barra de detalle siguen al borrador."""
        self.w.angles.edited()
        self.w.editor.refrescar_layout()
        self.w._refresh_plan_buttons()
        self.w.layers.sync_detail()

    def _refresh_frame(self):
        # Al soltar un borde, primero responde el timeline. El aviso no puede ser de este panel, que se rehace.
        if self.frame and not self._redraw:
            self._redraw = self.w.f.after_idle(self._redrawn)

    def _redrawn(self):
        self._redraw = None
        if self.frame:
            self.show()

    def restore(self, *, announce=True):
        """Called after layers, voices, trims and the saved project view have loaded.

        Sin `announce` no se dice que el borrador sigue ahí. Que no se pueda mostrar se dice siempre."""
        self.current = self.report = None
        self.lane.set_preview([], [])
        if not self.w.layers.store or not self.w.trims:
            return
        try:
            _, draft, passed = self._standing()
            shown = bool(draft) and not passed and self._preview(draft, compatible=self.studio.compatible(draft))
            self._publish()
            if draft and self._damaged:
                self.studio.status("No se pudieron leer tus ajustes del borrador. Si haces otros, ese archivo se conserva "
                                   "aparte.", True)
            elif shown:
                if announce:
                    self.w.editor.status("Podcast · Borrador guardado. Ábrelo en IA para revisarlo.")
            elif passed or draft and not self.problem_opening:
                why = "aplicaste otra versión" if passed else "ha cambiado lo que se dice" if "said" in draft else (
                    "han cambiado los recortes, las voces o las zonas")
                self.w.editor.status(f"Podcast · El borrador no se muestra porque {why}. Sigue en IA → Borradores.")
            elif draft:
                self.w.editor.status(f"Podcast · El borrador no se puede mostrar. {self.problem_opening}")
        except (KeyError, TypeError, OSError, ValueError) as error:
            self.w._append_log(f"Borrador de Podcast · {error}")

    def _standing(self):
        """(la última versión aplicada, el borrador que se enseña, si ese ya se dejó pasar).

        Es el que la persona eligió o recuperó con ⌘Z, mientras no pida ni elija otro. Si no, el más reciente que siga
        abierto. Quien aplicó una versión teniendo otra más reciente ya eligió. Esa no vuelve sola."""
        applied, archive = self.recover(), self.studio.archive()
        draft, chosen = archive.active(), self._chosen()
        if chosen and (not draft or self.studio.compatible(chosen)):
            return applied, chosen, False
        draft = self._unmoved(draft)
        return applied, draft, bool(draft and applied and applied["applied"]["over"] == draft["id"])

    def _unmoved(self, newest):
        """Al volver a una versión de antes de que otro micro retrasara el episodio, la que vale es la de esos tiempos."""
        draft = newest
        while draft and "moved_from" in draft and not self.studio.compatible(draft):
            try:
                draft = self.studio.archive().load(draft["moved_from"])
            except (OSError, ValueError):
                return newest
        if draft is newest or not self.studio.compatible(draft):
            return newest
        return None if draft["status"] in ARCHIVED else draft

    def _chosen(self):
        archive = self.studio.archive()
        newest = archive.newest()
        for row in archive.list_recent():
            if row["status"] not in ARCHIVED:
                try:
                    draft = archive.load(row["id"])
                except (OSError, ValueError):
                    continue
                if draft.get("ahead") == newest:
                    return draft
        return None

    def recover(self):
        """El archivo de borradores no entra en las versiones del proyecto, así que al abrir una se pone de acuerdo.

        Lo que se aplicó después de guardarla vuelve a estar pendiente, y lo que ya lleva queda aplicado. Devuelve
        lo último que se aplicó, o None."""
        archive, applied, reopened, claimed, back = self.studio.archive(), [], [], set(), set()
        there = {(c["t_ini"], c["t_fin"]) for c in self.w.trims["cuts"]}
        for row in archive.list_recent():
            closed = row["status"] == "accepted"
            if row["status"] in ARCHIVED and not closed:
                continue
            try:
                draft = archive.load(row["id"])
            except (OSError, ValueError):
                continue
            mark = draft.get("applied")
            if not mark:
                continue  # No se ha aplicado, o fue con una versión de la app que no lo anotaba.
            cuts = {tuple(cut) for cut in mark["cuts"]}
            if not closed:
                reopened.append((draft, cuts))
            elif cuts & there or not cuts or self.w.trims["revision"] >= mark["revision"]:
                applied.append(draft)  # Si no queda ninguno, no los traía o los quitó la persona después.
                claimed |= cuts
            else:
                back.add(archive.update(draft, status=mark["status"])["id"])
        if back:  # Lo que se eligió con ellas aplicadas es posterior a la versión que se abre.
            self._settle(spare=back)
        # Dos versiones pueden compartir cortes. Los de una aplicada no dicen nada de la otra.
        applied += [archive.update(draft, status="accepted") for draft, cuts in reopened if cuts & (there - claimed)]
        return max(applied, key=lambda draft: draft["applied"]["revision"], default=None)

    def receive(self, draft):
        label = LABELS[draft["status"]]
        warn = draft["status"] != "approved"
        self.w.pipeline_title.configure(text=f"Podcast · Borrador · {label}", text_color=WARNING if warn else SUCCESS)
        cuts, pauses = (len(draft.get(k) or ()) for k in ("changes", "pause_changes"))
        changed = " y ".join(text for n, text in ((cuts, count(cuts, "recorte", "recortes")),
                                                   (pauses, count(pauses, "pausa", "pausas"))) if n)
        answered = draft.get("reply") and not changed
        self.studio.status(f"{ai_agents.name(draft['turn'])} ha respondido. Los recortes siguen igual." if answered
                           else f"Borrador de Podcast guardado · {label}. "
                           + (f"Cambia {changed}. " if changed else "") + "Aún sin aplicar.", warn)
        if self.studio.win:
            self.show(version=draft["id"])
        else:
            self._preview(draft, compatible=self.studio.compatible(draft))
            self._publish()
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
            same = self.current and self.current["id"] == version
            if index is None:
                index = self.selected if same else 0
            if not same:
                self.visits.setdefault(version, self.edits["edits"])
            self.hide(resume=False)
            self.studio.show_activity(False)
            compatible = self._preview(draft, index, compatible=self.studio.compatible(draft))
            self._publish()
            labels = {
                f"V{len(recent) - i}  ·  {d['created'][8:10]}/{d['created'][5:7]} "
                f"{d['created'][11:16]}  ·  {self._label(d)}": d["id"]
                for i, d in enumerate(recent)
            }
            self._render(labels, compatible)
        except (KeyError, TypeError, ValueError, OSError) as error:
            self.notify(f"No se pudo abrir el borrador · {explain(error)}")

    def _label(self, summary):
        # El diagnóstico de la versión abierta es actual. El archivo guarda el de su día.
        if summary["id"] == self.current["id"] and self.report and summary["status"] == "invalid":
            return LABELS["pending" if self.report.document else "invalid"]
        return LABELS[summary["status"]]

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
        status, report = draft["status"], self.report
        doc = report.document if report else draft.get("document")
        self.accept_btn = self.repair_btn = self.recheck_btn = self.target = None
        self.parent_version = next((label.split()[0] for label, key in labels.items()
                                    if key == draft.get("parent")), None)
        issues = self.issues
        issue = issues[self.selected] if issues else None
        applicable = compatible and podcast.can_apply(draft, report)
        reviewed = status in {"approved", "warning"}
        incomplete = applicable and not reviewed
        parts = []
        if doc:
            parts = [*self._counted(draft, report), "Duración prevista " + clock(podcast.duration(doc))]
        elif compatible:
            parts = [f"{len(self.items)} recortes guardados"]
        if report and report.affected:
            parts.append(count(len(report.affected), "apartado", "apartados"))
        parts.append("Solo lectura" if not compatible else "Continuidad pendiente" if incomplete or not doc
                     else "Pendiente de aplicar")
        ctk.CTkLabel(panel, text="  ·  ".join(parts), text_color=MUTED, anchor="w", justify="left",
                     wraplength=515).grid(row=1, column=0, sticky="ew")
        if issue:
            nav = row(2)
            pos = span(issue["start"], issue["end"])
            kind = "Conflicto" if "code" in issue else "Aviso"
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
            what = "Lo que se dice ha cambiado" if "said" in draft else (
                "Los recortes, las voces o las zonas han cambiado")
            hint = f"{what} desde este borrador. Deshaz ese cambio o elige otra versión compatible."
        elif report:
            self._instruction(row(5))
            if incomplete:
                label = (f"Reintentar solo la revisión con {s.agent_name}" if status in {"checking", "failed"}
                         else f"Revisar la continuidad con {s.agent_name}")
                self.recheck_btn = button(panel, label, self.recheck, 225, primary=not issues)
                self.recheck_btn.grid(row=6, column=0, sticky="ew", pady=4)
                hint = ("La revisión lee el montaje que queda y señala empalmes, sin proponer otros recortes. "
                        "Arriba puedes preguntar o pedir cambios antes.")
            elif not doc:
                hint = ("Esto no lo arregla la IA. Cuando esté resuelto, podrás aplicar los cortes."  # Falta un original.
                        if any(p["code"] == "document" for p in report.problems) else
                        "Falta una decisión para calcular el montaje. Escribe, por ejemplo, «Arregla lo que está mal».")
            elif issue:
                hint = ("Escribe, por ejemplo, «Arregla lo que está mal» o pregunta por un recorte. "
                        "Cada respuesta se guarda como otra versión.")
        self.hint = ctk.CTkLabel(panel, text=hint, text_color=MUTED, wraplength=515, justify="left",
                                 anchor="w", height=36, font=ctk.CTkFont(size=12))
        self.hint.grid(row=7, column=0, sticky="ew")
        actions = row(8)
        if status not in ARCHIVED:
            button(actions, "Descartar versión", self.dismiss, 130).pack(side="left")
        if self.parent_version:
            button(actions, f"Ver {self.parent_version}", lambda: self.show(version=draft["parent"]),
                   85).pack(side="left", padx=8)
        if applicable:
            clean = status == "approved" and not issue
            label = "Aplicar al timeline" if clean else "Aplicar con avisos…" if reviewed else "Aplicar sin revisión…"
            self.accept_btn = button(actions, label, self.accept, 173, primary=clean)
            self.accept_btn.pack(side="right")

    @staticmethod
    def _counted(draft, report):
        """Recortes de contenido y pausas por separado. Lo que ya no se puede recalcular se cuenta como se guardó."""
        if report:
            tally = edit.tally(report)
            cuts, pauses, gain = tally["content"], tally["pauses"], tally["pause_seconds"]
        else:
            saved = {tuple(pair) for pair in draft["intervals"]}
            rows = [c for c in draft["document"]["cuts"] if (c["t_ini"], c["t_fin"]) in saved]
            pauses, gain = sum(bool(c.get("pause")) for c in rows), None
            cuts = len(saved) - pauses
        text = count(pauses, "pausa", "pausas") + (f" ({edit.spoken_seconds(gain)} menos)" if gain else "")
        return [count(cuts, "recorte", "recortes"), *([text] if pauses else [])]

    def _instruction(self, row):
        """Una sola conversación para arreglar, preguntar o pedir cambios en cualquier versión."""
        self.editing = self.current["id"]
        options = ([ALL] if self.issues else []) + ([ONE] if len(self.issues) > 1 else []) + [RANGE, WHOLE]
        text, target = self.instructions.get(self.editing, ("", options[0] if self.issues else WHOLE))
        self.feedback = ctk.CTkTextbox(self.frame, height=50, wrap="word", border_width=1, border_color="#3c5347",
                                       font=ctk.CTkFont(size=13))
        self.feedback.grid(row=4, column=0, sticky="ew", pady=(4, 0))
        self.feedback.insert("1.0", text)
        self.feedback.bind("<Command-Return>", lambda _: self.fix() or "break")
        ctk.CTkLabel(row, text=f"{self.studio.agent_name} puede cambiar", text_color=MUTED, font=ctk.CTkFont(size=12)).pack(side="left")
        self.target = ctk.CTkOptionMenu(row, values=options, width=178, dynamic_resizing=False,
                                        fg_color=CARD, button_color="#35473c")
        self.target.set(target if target in options else options[0])
        self.target.pack(side="left", padx=8)
        self.repair_btn = button(row, f"Enviar a {self.studio.agent_name}  ⌘↵", self.fix, 155, primary=bool(self.issues))
        self.repair_btn.pack(side="right")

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
        self._describe_turn(draft)
        affected = self.report.affected if self.report else set()
        if issue:
            body.insert("end", (issue["note"] or "Revisar la continuidad del empalme.") + "\n", "warning")
            for n in issue.get("numbers", []):
                self._describe_cut(n, detail=True)
            if issue.get("numbers"):
                rest = " Los demás sí." if self.report and self.report.document else ""
                body.insert("end", f"Este recorte no se aplica mientras no se resuelva.{rest}\n", "muted")
            if issue.get("left") or issue.get("right"):
                body.insert("end", "\nContexto en Fuente\n", "muted")
                body.insert("end", f"{issue['left']}  […]  {issue['right']}\n")
            body.insert("end", "\n")
        if len(self.issues) > 1:
            body.insert("end", "Todos los problemas\n", "heading")
            for i, other in enumerate(self.issues):
                tag = f"issue-{i}"
                body.tag_config(tag, foreground=WARNING if i == self.selected else TEXT, underline=True)
                ids = " · ".join(f"#{n} {self._title(n)}" for n in other.get("numbers", []))
                body.insert("end", f"{i + 1}   {span(other['start'], other['end'])}   {ids}\n", tag)
                body.tag_bind(tag, "<Button-1>", lambda _, index=i: self.show(index))
                body.insert("end", other["note"] + "\n\n", "muted")
        note = draft.get("note")
        if note and draft["status"] != "invalid" and (not issue or issue["note"] != note):
            body.insert("end", note + "\n\n", "muted")
        if self.report and self.report.notices:
            body.insert("end", "Ajustes automáticos de Transcriptor\n", "heading")
            for p in self.report.notices:
                ids = " y ".join(f"#{n}" for n in p["numbers"])
                body.insert("end", f"{ids}   {span(p['start'], p['end'])}   {p['note']}\n", "muted")
            body.insert("end", "\n")
        result = podcast.saved_result(draft)
        author = podcast.thread(self.studio.archive(), draft)["original"]["agente"]
        body.insert("end", f"Propuesta original de {author}\n", "heading")
        body.insert("end", result["summary"] + "\n")
        if not self.report and draft.get("document"):
            intervals = {tuple(pair) for pair in draft.get("intervals", [])}
            body.insert("end", "\nTiempos de la versión guardada\n", "heading")
            for cut in draft["document"]["cuts"]:
                a, b = cut["t_ini"], cut["t_fin"]
                if (a, b) in intervals:
                    body.insert("end", f"\n{span(a, b)}    ·    {cut.get('title', '')}\n", "heading")
                    body.insert("end", cut["reason"] + "\n")
        elif self.items:
            if self.report and self.report.pauses:
                tally = edit.tally(self.report)
                body.insert("end", f"\nPausas · {tally['pauses']} se acortan o se quitan y {tally['kept']} se "
                                   "conservan. Pasa por encima en el timeline para leer el motivo.\n", "muted")
            body.insert("end", f"\nRecortes de la versión · {len(self.items)}\n", "heading")
            for n in range(1, len(self.items) + 1):
                self._describe_cut(n, affected=n in affected)
        body.configure(state="disabled")

    def _describe_turn(self, draft):
        """Lo último que se habló va primero. Lo que decidió el agente y lo que frenó la app, por separado."""
        body = self.body
        if draft.get("reply") or draft.get("instruction"):
            body.insert("end", "Agente\n" if draft["turn"].get("origin") == "agente" else "Tú\n", "heading")
            body.insert("end", draft.get("instruction", "") + "\n")
            body.insert("end", ai_agents.name(draft["turn"]) + "\n", "heading")
            body.insert("end", (draft.get("reply") or "No añadió ninguna explicación.") + "\n\n")
        if draft.get("changes"):
            body.insert("end", f"Cambios respecto a {self.parent_version or 'la versión anterior'}\n", "heading")
            for change in draft["changes"]:
                # Las versiones anteriores guardaban un solo intervalo resultante.
                ranges = change.get("ranges", [change["range"]] if "range" in change else [])
                before = "  ·  ".join(f"#{n} {span(*r) if r else 'sin ubicar'}"
                                      for n, r in zip(change["numbers"], change["previous"], strict=True))
                after = "  ·  ".join(span(*r) if r else "sin ubicar" for r in ranges)
                body.insert("end", f"{before}  →  {after}\n" if before and after
                            else f"Se recupera {before}\n" if before else f"Se añade {after}\n")
                body.insert("end", change["reason"] + "\n\n", "muted")
        if draft.get("pause_changes"):
            body.insert("end", f"Pausas que cambian respecto a {self.parent_version or 'la versión anterior'}\n", "heading")
            for row in draft["pause_changes"]:
                body.insert("end", f"{row['id']}   {span(row['t_ini'], row['t_fin'])}   "
                                   f"{PAUSE[row['previous']].capitalize()}  →  {PAUSE[row['action']]}\n")
                body.insert("end", row["reason"] + "\n", "muted")
            body.insert("end", "\n")
        if draft.get("rejected"):
            body.insert("end", "Transcriptor no aplicó una parte\n", "warning")
            for text in draft["rejected"]:
                body.insert("end", f"{text}\n", "warning")
            body.insert("end", f"Elige «{WHOLE}» para que pueda cambiar cualquier recorte.\n\n"
                        if any("alcance" in text for text in draft["rejected"]) else "\n", "muted")
        previous = podcast.thread(self.studio.archive(), draft)["exchanges"][:-1] if draft.get("reply") else []
        if previous:
            body.insert("end", "Conversación anterior\n", "heading")
            for turn in previous:
                body.insert("end", f"Tú · {turn['editor']}\n{turn['agente']} · {turn['respuesta']}\n\n", "muted")

    def _describe_cut(self, n, *, detail=False, affected=False):
        item = self.items[n - 1]
        item = item if isinstance(item, dict) else {}
        r = self.report.ranges.get(n) if self.report else None
        heading = f"#{n}   {self._title(n)}"
        if r:
            heading += "    ·    " + span(*r)
        piece = next((p for p in self.report.pieces if n in p["numbers"]), None) if self.report else None
        if piece and piece["edited"]:
            heading += "    ·    " + ("Lo conservas" if piece["kept"] else "Ajustado por ti")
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
            self.notify(explain(error))
            return
        look(self.w, issue["start"], issue["end"])
        self.w.editor.timeline_view.yview_moveto(0)

    def _verified(self):
        s = self.studio
        if s.busy or self.w.processing or (s.win and s.store is not self.w.layers.store):
            raise ValueError("Espera a que termine la operación del proyecto.")
        draft = s.archive().load(self.current["id"])
        if not self.pending or draft != self.current or not s.compatible(draft):
            raise ValueError("Cambió el borrador o la edición. Vuelve a abrir Borradores.")
        saved = trims.load_document(self.w.trims_path)
        if saved and podcast.decisions(saved) != podcast.decisions(self.w.trims):
            raise ValueError("Otra ventana cambió los recortes. Vuelve a abrir el proyecto.")
        return draft

    def recheck(self):
        try:
            draft = self._verified()
            self.studio.send(repair={"parent": draft, "recheck": True, "edits": self.edits_for(draft)})
        except (ValueError, OSError) as error:
            self.notify(explain(error))

    def fix(self):
        try:
            draft = self._verified()
            text, target = self.feedback.get("1.0", "end-1c").strip(), TARGETS[self.target.get()]
            if not text and not self.issues:
                raise ValueError("Escribe qué quieres preguntar o cambiar.")
            area = None
            if target == "range":
                area = self.studio.marked()
                if not area:
                    raise ValueError("Arrastra un rango en la regla de Fuente con el botón derecho.")
                area = tuple(area)
            self.studio.send(repair={"parent": draft, "feedback": text or revision.DEFAULT_REQUEST,
                                     "target": target, "issue_index": self.selected, "area": area,
                                     "edits": self.edits_for(draft)})
        except (ValueError, OSError) as error:
            self.notify(explain(error))

    def discard(self, ask=True):
        """Archiva la versión sin tocar el timeline. Sin `ask` no pregunta y lanza ValueError si no puede."""
        try:
            draft = self.current
            if self.studio.busy:
                raise ValueError("Espera a que termine el trabajo en curso.")
            if not draft or draft["status"] in ARCHIVED:
                raise ValueError("No hay ningún borrador abierto que descartar.")
            # Si la descarta el agente, lo que decidió la persona vale para la siguiente que tenga ese corte.
            lost = self._orphans(draft) if self.w.layers.history.origin == "persona" else set()
            if ask and lost and not messagebox.askyesno(
                "Descartar el borrador",
                f"También se descarta {count(len(lost), 'ajuste tuyo', 'ajustes tuyos')}. Puedes recuperarlo con ⌘Z. "
                "¿Seguir?",
                parent=self.studio.win or self.w.f.winfo_toplevel(), default="no",
            ):
                return False
            return self._discard(draft, lost)
        except FAILURES as error:
            return self._failed(error, ask)

    def dismiss(self):
        self.discard()

    def _orphans(self, draft):
        """Las claves de los ajustes que dejan de servir al descartar esta versión: ninguna otra abierta tiene ese corte."""
        doc, scope, archive = self.edits_for(draft), self._scope(draft), self.studio.archive()
        lost = set(doc["edits"]) if doc else set()
        for row in archive.list_recent() if lost else ():
            if row["id"] == draft["id"] or row["status"] in ARCHIVED:
                continue
            try:
                other = archive.load(row["id"])
                if self._scope(other) == scope:
                    lost -= self._keys(other)
            except FAILURES:
                continue  # Una versión ilegible no se puede volver a abrir.
        return lost

    @staticmethod
    def _keys(draft):
        """Las claves de todo lo que se puede ajustar en una versión."""
        import pause_analysis

        items = podcast.saved_result(draft)["items"] or ()
        return {f"w{i.get('first')}-{i.get('last')}" for i in items if isinstance(i, dict)} | {
            pause_analysis.key(p) for p in (draft.get("pauses") or {}).get("pauses", ())}

    def _places(self, draft):
        """{clave: los segundos de Fuente que señala} de todo lo que se puede ajustar en una versión."""
        import pause_analysis

        words, items = self.material.source, podcast.saved_result(draft)["items"] or ()
        places = {pause_analysis.key(p): (p["t_ini"], p["t_fin"]) for p in (draft.get("pauses") or {}).get("pauses", ())}
        for item in items:
            first, last = (item.get(k) for k in ("first", "last")) if isinstance(item, dict) else (None, None)
            if type(first) is type(last) is int and 1 <= first <= last <= len(words):
                places[f"w{first}-{last}"] = words[first - 1]["t_ini"], words[last - 1]["t_fin"]
        return {key: {"t_ini": a, "t_fin": b} for key, (a, b) in places.items()}

    def _discard(self, draft, lost):
        edits = self.edits_for(draft)
        left = {key: row for key, row in edits["edits"].items() if key not in lost} if edits else {}
        self._close("descartar borrador", draft, {"status": "dismissed"}, edits={**edits, "edits": left} if lost else None)
        self.hide(resume=False)
        self.clear()
        self.restore()
        self.w.pipeline_title.configure(text="Podcast · Versión descartada", text_color=MUTED)
        self.studio.status("Versión descartada. El timeline sigue igual."
                           + (" Tus ajustes siguen en las otras versiones." if left else ""))
        return True

    def accept(self, ask=True):
        """Lleva el borrador y sus ajustes al timeline. Sin `ask` no pregunta y lanza ValueError si no puede."""
        try:
            self._applicable()
            if ask and (self.current["status"] != "approved" or self.issues) and not messagebox.askyesno(
                "Aplicar propuesta de Podcast",
                "Hay avisos pendientes o la revisión no terminó. ¿Aplicar esta versión al timeline de todos modos?",
                parent=self.studio.win or self.w.f.winfo_toplevel(), default="no",
            ):
                return False
            return self._accept()
        except FAILURES as error:
            return self._failed(error, ask)

    def _failed(self, error, ask):
        if not ask:
            raise ValueError(explain(error)) from error
        self.notify(explain(error))
        return False

    def _applicable(self):
        if self.pending and self.report and not self.report.document:
            self._preview(self.current, self.selected, compatible=self.compatible)  # Quizá ya se lee lo que faltaba.
            self._publish()
            self._calculated(self.report)
            self._refresh_frame()
        if not self.pending or not podcast.can_apply(self.current, self.report):
            raise ValueError("Esta versión todavía no se puede aplicar.")

    def _calculated(self, report):
        if report and not report.document:
            raise ValueError(self._blocked(report, LOWER))

    def _accept(self):
        s = self.studio
        self._applicable()
        draft = self._verified()
        report = self._inspect(draft, self.edits_for(draft))
        self._calculated(report)
        doc = trims.validate_document(copy.deepcopy(report.document), fingerprint=self.w.trims["media"],
                                       duration=self.w.trims["duration"])
        label = ai_agents.name(draft["turn"]) + " · " + draft["turn"]["options"]["editorial_pass"]
        # Lo que se aplica ya lleva los ajustes. Los de una propuesta de otro tipo siguen ahí para cuando se abra.
        rest = {k: v for k, v in self._adjustments(draft).items() if k != "scope"}
        own = self.edits_for(draft)
        known, newest = {c["cut_id"] for c in self.w.trims["cuts"]}, s.archive().active()
        mark = {"revision": self.w.trims["revision"] + 1, "status": draft["status"],
                "cuts": [[c["t_ini"], c["t_fin"]] for c in doc["cuts"] if c["cut_id"] not in known],
                "over": newest["id"] if newest and newest["id"] != draft["id"] else None}
        problem = self._close(label, draft, {"status": "accepted", "applied": mark}, lambda: s.write_cuts(doc),
                              edits={**rest, "edits": {}} if own and own["edits"] else None)
        self.hide(resume=False)
        self.clear()
        self.w.layers._after_write()
        self._settle()
        try:
            if self.w.layers.history.origin == "persona":  # El agente no escribe en el chat de la persona.
                s.record_podcast(draft, doc)
        except FAILURES as error:
            # Los recortes ya están guardados. Quien llama no debe entender que no se aplicaron.
            self.w._append_log(f"Historial de Podcast · {error}")
            self.w.pipeline_title.configure(text="Podcast · Borrador aplicado", text_color=SUCCESS)
            s.status("Timeline actualizado. No se pudo guardar el historial del chat.", True)
        if problem:
            s.status(f"Timeline actualizado. No se pudo archivar la versión · {explain(problem)}", True)
        return True

    def _close(self, label, draft, fields, write=None, *, edits=None):
        """Archiva la versión y guarda en la misma entrada los ajustes que quedan. Deshacer lo devuelve todo."""
        problem, name = None, "draft:" + draft["id"]
        self.w.layers.register(name, lambda: self._status(draft["id"]),
                               lambda value: self._reopen(draft["id"], value))

        def commit():
            nonlocal problem
            if write:
                write()
            try:
                # En este orden, un fallo a medias no deja el borrador abierto y sin sus ajustes.
                self.studio.archive().update(draft, **fields)
                if edits:
                    self._save(edits)
            except (OSError, ValueError) as error:
                if not write:
                    raise
                problem = error  # Los recortes ya están guardados y son lo que importa.

        self._transact(label, ["trims"] * bool(write) + [EDITS] * bool(edits) + [name], commit)
        return problem

    def _status(self, identifier):
        try:
            draft = self.studio.archive().load(identifier)
        except (OSError, ValueError):
            return None
        return {"status": draft["status"], "applied": draft.get("applied"), "ahead": draft.get("ahead")}

    def _reopen(self, identifier, saved):
        """Deshacer o rehacer el cierre de una versión. `follow` la enseña después, si aún vale."""
        archive = self.studio.archive()
        draft, status, mark = archive.load(identifier), saved["status"], saved["applied"]
        unapplied, moved = draft["status"] == "accepted" and status not in ARCHIVED, draft["status"] != status
        chosen = status not in ARCHIVED and (unapplied or not self.pending)
        if moved:
            if status == "accepted" and mark:
                mark = {**mark, "revision": self.w.trims["revision"]}  # Al rehacer, los recortes ya van por otra.
            draft = archive.update(draft, status=status, applied=mark,
                                   ahead=archive.newest() if chosen else None)
            said = {"accepted": "Borrador aplicado", "dismissed": "Versión descartada"}.get(status, "Borrador pendiente")
            self.w.pipeline_title.configure(text="Podcast · " + said, text_color=SUCCESS if status == "accepted" else MUTED)
        elif draft.get("ahead") != saved["ahead"]:  # «Deshacer lo del agente» solo la puso por delante de otras.
            draft = archive.update(draft, ahead=saved["ahead"])
            if self.current and self.current["id"] == identifier:
                _, draft, passed = self._standing()
                self.current, self.compatible, self.report, self._seen = None if passed else draft, False, None, None
                chosen = False
        if chosen:
            self.current, self.compatible, self.report, self._seen = self._settle(draft), False, None, None
        elif status in ARCHIVED and self.current and (status == "accepted" or self.current["id"] == identifier):
            self.clear()
            if status == "accepted":
                self._settle()
            _, draft, passed = self._standing()
            self.current = None if passed else draft  # Puede volver a valer una propuesta posterior.
        self._refresh_frame()
