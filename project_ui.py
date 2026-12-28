"""Project lifecycle for Automático. All dialogs and widget reads stay on Tk."""

from __future__ import annotations

import os
import sys
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import app_paths
import media_sequence
import project_store as storage
import shorts_ui
from editorial_io import atomic_write_json, explain, forget_project, read_json, watch_project
from inspector.theme import ACCENT, ACCENT_HOVER, BG, BORDER, ERROR, MUTED, SURFACE_RAISED, TEXT

LEAVE = "Cerrar sin guardar"


class Question(ctk.CTkToplevel):
    """Una pregunta con un botón por respuesta: (texto, valor). None si se cancela."""

    def __init__(self, parent, title, heading, text, answers):
        super().__init__(parent, fg_color=BG)
        self.choice = None
        self.title(title)
        self.resizable(False, False)
        ctk.CTkLabel(self, text=heading, text_color=TEXT, anchor="w",
                     font=ctk.CTkFont(size=16, weight="bold")).pack(fill="x", padx=20, pady=(18, 4))
        ctk.CTkLabel(self, text=text, text_color=MUTED, wraplength=520, justify="left",
                     anchor="w").pack(fill="x", padx=20)
        buttons = self.buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=(14, 18))
        for n, (label, choice) in enumerate((*answers, ("Cancelar", None))):
            colors = (SURFACE_RAISED, BORDER) if n else (ACCENT, ACCENT_HOVER)
            ctk.CTkButton(buttons, text=label, height=34, width=168, fg_color=colors[0], hover_color=colors[1],
                          command=lambda c=choice: self.pick(c)).pack(side="left", padx=(0, 8))
        self.protocol("WM_DELETE_WINDOW", lambda: self.pick(None))
        self.bind("<Escape>", lambda _e: self.pick(None))
        self.transient(parent)

    def pick(self, choice):
        self.choice = choice
        self.destroy()

    def ask(self):
        self.update_idletasks()
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.choice


class Prompt(Question):
    """Pide un dato. `read` lo convierte y, si lanza ValueError, lo explica ahí mismo sin cerrar. None si se cancela."""

    def __init__(self, parent, title, heading, text, initial="", *, read=str.strip):
        super().__init__(parent, title, heading, text, [("Aceptar", True)])
        self.read = read
        self.entry = ctk.CTkEntry(self, width=352)
        self.entry.insert(0, initial)
        self.entry.pack(fill="x", padx=20, pady=(12, 0), before=self.buttons)
        self.error = ctk.CTkLabel(self, text="", text_color=ERROR, wraplength=520, justify="left", anchor="w")
        self.error.pack(fill="x", padx=20, before=self.buttons)
        self.bind("<Return>", lambda _e: self.pick(True))
        self.bind("<KP_Enter>", lambda _e: self.pick(True))

    def focus_set(self):  # Al abrirse se escribe sin tener que pulsar en el campo.
        self.entry.focus_set()
        self.entry.select_range(0, "end")

    def pick(self, choice):
        if choice is not None:
            try:
                choice = self.read(self.entry.get())
            except ValueError as error:
                self.error.configure(text=str(error))
                return
        super().pick(choice)


class DraftDialog(Question):
    """Exportar con un borrador sin aplicar: `apply`, `ignore` o None si se cancela."""

    def __init__(self, parent, applied, *, video=False):
        answers = [("Aplicar y exportar", "apply"), ("Exportar solo lo aplicado", "ignore")]
        rest = (f"\nSin aplicarlos, sale solo con los {applied} recortes activos." if applied > 1 else
                "\nSin aplicarlos, sale solo con el recorte activo." if applied else
                "\nSin aplicarlos, sale el episodio entero.")
        if video and not applied:  # Un video con recortes necesita alguno.
            answers, rest = answers[:1], ""
        super().__init__(
            parent, "Borrador sin aplicar", "Hay cortes propuestos sin aplicar",
            f"Al aplicarlos, el {'video' if video else 'timeline'} sale como lo ves en Con cortes. "
            "Podrás deshacerlo con ⌘Z." + rest, answers)


class Projects:
    def __init__(self, workspace):
        self.w = workspace
        self.current = None
        self.pending = None
        self.recovered = False  # Lo que se abre es una versión anterior o la copia, no el proyecto como quedó.
        self.recents = app_paths.STATE_DIR / "recent-projects.json"
        self.timer = workspace.f.after(15000, self.tick)
        workspace.listeners["project"] = self._media_changed

    def recent(self):
        try:
            entries = read_json(self.recents)
            if isinstance(entries, list):
                return [Path(p) for p in entries if isinstance(p, str)][:10]
        except (OSError, ValueError):
            return []
        return []

    def activate(self, project):
        changes = project is not self.current
        if changes:
            self.w.review_list.show()  # El filtro de «Por revisar» era para el otro.
            self.w.agent.reset()  # Antes de soltar la carpeta: los dos anotan ahí lo que quede a medias.
            self.w.flow.reset()
            if self.current:
                self.current.release()
                forget_project(self.current.file)
        self.current = project
        if project:
            watch_project(project.file)
        if changes and project:
            self.w.flow.load()
            self.w.agent.load()
        if project:
            try:
                paths = [project.file] + [p for p in self.recent() if p != project.file]
                atomic_write_json(self.recents, list(map(str, paths[:10])))
            except OSError as error:
                self.w._append_log(f"Recientes · {error}")

    def ready(self):
        w = self.w
        if w.timing.busy() or w.codex.busy or self.pending:
            w.editor.status("Espera a que termine la operación actual.")
            return False
        return True

    def choose(self):
        return filedialog.askdirectory(
            parent=self.w.f.winfo_toplevel(),
            title="Elige o crea una carpeta vacía para el proyecto",
        )

    def fresh(self):
        """Un proyecto recién creado, sin abrirlo, o None. Una carpeta que no vale se vuelve a pedir."""
        while path := self.choose():
            project = storage.Project(path)
            try:
                project.create()
                return project
            except (OSError, ValueError) as error:
                messagebox.showerror("Carpeta de proyecto", explain(error))
        return None

    def leaving(self, then):
        """True si el agente o «Preparar episodio» están en marcha. Al aceptar, se detienen y después sigue `then`."""
        flow, agent = self.w.flow, self.w.agent
        if not (agent.working or flow.running):
            return False
        title, text = ("Agente", "El agente está trabajando en este episodio. Para cambiar de proyecto hay que pararlo.") \
            if agent.working else ("Preparar episodio", "Se está preparando el episodio. Para cambiar de proyecto hay que "
                                                        "detenerlo.")
        if messagebox.askokcancel(
            title, text + " Lo terminado se conserva y podrás continuar cuando vuelvas a abrir este proyecto.",
            parent=self.w.f.winfo_toplevel(),
        ):
            (agent if agent.working else flow).leave(then)
        return True

    def new(self, folder=None):
        if self.leaving(lambda: self.new(folder)) or not self.ready() or not self.flush(leave=LEAVE):
            return False
        while path := folder or self.choose():
            try:
                self._create(path)
                return True
            except ValueError as error:
                messagebox.showerror("Nuevo proyecto", str(error))
            if folder:
                break
        return False  # Quien ya había elegido sus archivos solo los pierde si cancela el selector.

    def create(self, folder):
        """Crea un proyecto en una carpeta vacía y lo abre, sin preguntar."""
        if self.w.flow.running or not self.ready():
            raise ValueError("Espera a que termine la operación actual.")
        self.keep()
        self._create(folder)

    def _create(self, folder):
        project = storage.Project(folder)
        try:
            project.create()
        except OSError as error:
            raise ValueError(explain(error)) from error
        self.empty(project)

    def empty(self, project):
        w = self.w
        self.activate(project)
        w.sources.close()
        w.sources.empty.clear()
        w.editor.cargar(None)
        w._reset_workspace(None, None)
        w.editor._armar_pistas()
        w.sources.update_bar()
        w.timing.loaded({})
        w._display_project(project.root.name, project.root)
        w.project_status.configure(text="Proyecto vacío")
        w.pipeline_title.configure(text="Importa cámaras y micrófonos")
        w._set_processing(False)
        w.inspector.export.show_result(False)
        w.progress.set(0)
        w.editor.status(f"Proyecto · {project.root}")
        w.flow.look()  # Una versión anterior a la primera importación también está vacía.

    def capture(self):
        w, ed = self.w, self.w.editor
        if not w.info:
            return storage.snapshot(editor={"empty": list(w.sources.empty)})
        active = Path(w.info["path"]).parent.name
        if Path(w.info["path"]) != self.current.folder(active) / "Secuencia.tseq":
            raise ValueError("El medio activo pertenece a otro proyecto.")
        doc = dict(
            w.info["sequence"],
            tracks=w.sources.snapshot(),
            embeddings=w.mics.embeddings,
            empty=list(w.sources.empty),
        )
        ui = {
            "mode": w.montage.mode,
            "snap": w.montage.snap,
            "target": w.montage.target,
            "position": ed.t_play,
            "view": list(ed.view),
            "loop": list(ed.loop) if ed.loop else None,
            "scroll": ed.timeline_view.yview()[0],
            "lane_height": ed.lane_height,
            "video_height": ed.video_height,
            "options": w._run_options(),
            "skip": bool(w.skip_check.get()),
            "selection": [list(key) for key in w.layers.selection],
            "clips": list(w.montage.selection),
            "tool": w.layers.tool,
        }
        if other := w.montage.other_view():
            ui["other_view"] = other
        # Con cortes y un short abierto tienen su propio reloj. Se guarda el sitio de Fuente y el del Montaje propio.
        ui.update(w.program.captured() or w.montage.captured())
        sources = {path: fp for path, (_, fp) in w.info.get("_sources", {}).items()}
        return storage.snapshot(active, doc, w.fingerprint, ui, sources)

    def _store(self, project, *, automatic=False):
        w, state = self.w, self.capture()
        if project.save(state, automatic=automatic) and w.info:
            w.info["sequence"] = state["sequence"]

    def flush(self, *, automatic=False, leave=None):
        """Guarda el proyecto. Con `leave`, el texto de ese botón, la persona también puede seguir sin guardar."""
        if not self.current:
            return True
        if self.w.sources.loading or self.pending:
            return False
        while True:
            try:
                if not automatic:  # El guardado automático partiría en varios cambios la nota que se está escribiendo.
                    self.w.editor._marca_prompt()
                self._store(self.current, automatic=automatic)
                return True
            except (OSError, ValueError) as error:
                reason = explain(error)
            self.w.editor.status(f"No se pudo guardar · {reason}")
            if automatic:
                return False
            if not leave and not self.current.gone:
                messagebox.showerror("Guardar proyecto", reason)
                return False
            choice = self._rescue(reason, leave)
            if choice == "leave":
                return True
            if choice == "find" and (project := self._find()):
                if leave:
                    self.current.last = project.last  # Ya está a salvo allí. Aquí solo falta marcharse.
                    return True
                self.open_data(project, project.last)
                return False
            if not choice:
                return False

    def _rescue(self, reason, leave):
        """No se pudo guardar. Qué hacer: `find`, `retry`, `leave` o None."""
        current = self.current
        answers = [("Volver a intentar", "retry")]
        if current.gone:
            heading = "No se encuentra la carpeta del proyecto"
            text = f"«{current.root.name}» ya no está en {current.root.parent}. "
            if moved := current.moved:
                text += f"Ahora está en {moved}."
                answers.insert(0, ("Usar esa carpeta", "find"))
            else:
                text += "Si la moviste, búscala. Si está en un disco externo, conéctalo y vuelve a intentarlo."
                answers.insert(0, ("Buscar la carpeta…", "find"))
        else:
            heading = "No se pudo guardar el proyecto"
            text = f"{reason} Vuelve a intentarlo cuando lo resuelvas, o cancela y llévalo a otro sitio con Guardar como."
        if leave:
            text += "\nSi no guardas, se pierde lo que haya cambiado desde el último guardado."
            answers.append((leave, "leave"))
        return Question(self.w.f.winfo_toplevel(), "Guardar proyecto", heading, text, answers).ask()

    def _find(self):
        """El proyecto abierto en la carpeta a la que se movió, con lo que faltaba por guardar, o None."""
        path = self.current.moved or filedialog.askdirectory(
            parent=self.w.f.winfo_toplevel(), title="Busca la carpeta del proyecto")
        if not path:
            return None
        project = storage.Project(path)
        try:
            project.reserve(self.current)
            project.load()
            if project.last != self.current.last:
                raise ValueError("Esa carpeta no es la de este proyecto, o cambió después de abrirlo aquí.")
            self._store(project)
            return project
        except (OSError, ValueError) as error:
            project.release()
            messagebox.showerror("Buscar la carpeta", explain(error))
            return None

    def keep(self):
        """Guarda antes de un trabajo, sin abrir avisos. Lanza ValueError si no puede."""
        if not self.flush(automatic=True):
            raise ValueError("No se pudo guardar el proyecto. Revisa su carpeta y vuelve a intentarlo.")

    def save(self):
        if not self.current:
            if self.w.info:
                return self.save_as()
            return self.new()
        if self.ready() and self.flush():
            self.w.editor.status(f"Proyecto guardado · {self.current.root.name}")
            return True
        return False

    def tick(self):
        try:
            if not self.w.timing.busy():
                self.flush(automatic=True)
        finally:
            self.timer = self.w.f.after(15000, self.tick)

    def save_as(self):
        if self.leaving(self.save_as) or not self.ready():
            return
        try:
            self.w.editor._marca_prompt()  # El selector de carpetas de macOS no quita el foco a la nota.
        except (OSError, ValueError) as error:
            self.w._append_log(f"No se ha guardado la nota · {explain(error)}")
        # Copiar es la salida cuando aquí ya no se puede guardar. Solo hace falta tener de dónde.
        if not self.flush(automatic=True) and self.current.gone and not self.flush():
            return
        if not self.current:
            if not self.w.info:
                return self.new()
            self.w.editor.status(
                "Usa Archivo → Guardar secuencia antigua para este medio."
            )
            return
        destination = self.choose()
        if not destination:
            return
        project, data = self.current, self.capture()
        try:
            self.open_data(project, data, destination=destination)
        except (OSError, ValueError) as error:
            messagebox.showerror("Guardar como", explain(error))

    def open(self, path=None, *, version=False):
        if self.leaving(lambda: self.open(path, version=version)) or not self.ready():
            return
        # Las versiones están en la carpeta del proyecto: sin ella no hay nada que recuperar.
        leave = LEAVE if not version else None if self.current and self.current.gone else "Recuperar sin guardar"
        if not self.flush(leave=leave):
            return
        if not path:
            if version and not self.current:
                return
            path = filedialog.askopenfilename(
                parent=self.w.f.winfo_toplevel(),
                initialdir=self.current.history if version else None,
                title="Recuperar versión" if version else "Abrir proyecto",
                filetypes=[("Versiones", "revision-*.json")]
                if version
                else [("Proyecto", "*.transcriptor")],
            )
        if not path:
            return
        try:
            project = self.current if version else storage.Project.from_file(path)
            if not version:
                project.reserve(self.current)
            if version and Path(path) not in project.versions():
                raise ValueError("Elige una versión de este proyecto.")
            if version:
                data, warning = project.load(path), None
            else:
                data, warning = project.open_state(path)
                # Con un proyecto que se lee, «No» lo abre. Si se eligió la copia, no la cambia por él.
                readable = project.last is not None and Path(path).name != storage.RECOVERY
                answers = ("Sí: abrir esa copia, sin lo que cambiaste después.\n"
                           "No: abrir el proyecto como está, sin esos archivos. "
                           "La copia queda en «Recuperar versión»." if readable else
                           "Sí: abrir la última copia legible.\nNo: no abrir nada.")
                if warning and not messagebox.askyesno("Recuperar proyecto", f"{warning}\n\n{answers}"):
                    if not readable:
                        project.release()
                        return
                    data, warning = project.load(), None
                    with suppress(OSError):  # Pasa a ser una versión más. El próximo guardado la pisaría.
                        os.replace(project.recovery, project.next_version())
            self.open_data(project, data, recovered=version or bool(warning))
        except (ValueError, OSError) as error:
            messagebox.showerror("Abrir proyecto", explain(error))

    def open_data(self, project, data, destination=None, replacements=None, changed=(), *, recovered=False):
        """Abre `data`. `changed`: originales que ya no son los que se guardaron. Se piden como los que faltan."""
        w = self.w
        if not data["active"]:
            if destination:
                project = project.duplicate(destination, data)
            self.empty(project)
            w.sources.empty = list(data["editor"].get("empty", []))
            w.editor._armar_pistas()
            w.sources.update_bar()
            return
        replacements = dict(replacements or {})
        for original in dict.fromkeys(row["path"] for row in data["sequence"]["tracks"]):
            name = Path(original).name
            if original in changed:
                reason = (f"Ese archivo no es el original de «{name}». Elige otro." if original in replacements else
                          f"«{name}» ya no es el archivo con el que se guardó el proyecto. Elige el original.")
            elif not Path(replacements.get(original, original)).is_file():
                reason = f"No se encuentra «{name}». Elige el original."
            else:
                continue
            # macOS no enseña el título de esta ventana.
            more = {"message": f"{reason}\nEstaba en {Path(original).parent}"} if sys.platform == "darwin" else {}
            chosen = filedialog.askopenfilename(parent=w.f.winfo_toplevel(), title=reason, **more)
            if not chosen:
                w.editor.status(f"No se ha abierto el proyecto. Falta el original de «{name}».")
                return
            replacements[original] = str(Path(chosen).resolve())

        def work():
            target = project
            try:
                if destination:
                    target = project.duplicate(destination, data)
                target.clear_unfinished()
                info = target.prepare(data, replacements)
            except storage.ChangedMedia as error:
                w.events.put({"tipo": "project:changed", "open": (target, data, None, replacements, error.paths),
                              "recovered": recovered})
                return
            except (OSError, RuntimeError, ValueError) as error:
                w.events.put({"tipo": "ui_error", "error": explain(error),
                              "title": "Guardar como" if destination else "Abrir proyecto"})
                return
            w.events.put(
                {
                    "tipo": "media_ready",
                    "info": info,
                    "state": {},
                    "project": target,
                    "restore_ui": data["editor"],
                }
            )

        # Dispose dialogs and fonts on Tk before loading the next set of probes.
        import gc

        gc.collect()
        self.recovered = recovered
        w.sources.loading = True
        w.sources.previous_title = w.pipeline_title.cget("text")
        w.pipeline_title.configure(text="Abriendo proyecto…")
        w._background(work, label="media")

    def _media_changed(self, event):
        """Un original cambió con el mismo nombre. Se vuelve a abrir pidiendo dónde está el bueno."""
        w = self.w
        w.sources.loading = False
        w.sources.queue.clear()
        w._set_processing(False)
        w.pipeline_title.configure(text=w.sources.previous_title)
        w.worker.join()  # Solo le quedaba terminar.
        w.f.after(1, lambda: self.open_data(*event["open"], recovered=event["recovered"]))

    def restore(self):
        w, ed = self.w, self.w.editor
        ui, self.pending = self.pending, None
        if not ui:
            return
        options = ui.get("options", {})
        if options:
            w.model_menu.set(options["model"])
            w.speaker_count_menu.set(options["num_speakers"])
            for key, check in w.step_checks.items():
                if key in options["steps"]:
                    (check.select if options["steps"][key] else check.deselect)()
        (w.skip_check.select if ui.get("skip") else w.skip_check.deselect)()
        w.layers.set_tool(ui.get("tool", "select"))
        ed.set_lane_height(ui.get("lane_height", 46))
        if "video_height" in ui:
            ed.set_lane_height(ui["video_height"], "video")
        w.montage.snap = bool(ui.get("snap", True))
        if ui.get("target") in [
            t["track_id"] for t in (w.montage.doc or {}).get("tracks", [])
        ]:
            w.montage.target = ui["target"]
        if ui.get("mode") == "montage" and w.montage.doc:
            w.set_mode("montage")
        w.montage.restore_other_view(ui.get("other_view"))
        if w.montage.doc:
            ids = {c["clip_id"] for c in w.montage.doc["clips"]}
            w.montage.select([cid for cid in ui.get("clips", []) if cid in ids])
        if ui.get("selection"):
            valid = {
                (lane["layer_id"], item["item_id"], n)
                for lane in w.layers.all()
                for item in lane["items"]
                for n in range(len(item["ranges"]))
            }
            w.layers.select([tuple(k) for k in ui["selection"] if tuple(k) in valid])
        if ui.get("view"):
            ed.view = list(ui["view"])
            ed._clamp_view()
        if ui.get("loop") and ui["loop"][1] <= ed._dur():
            ed._set_loop(*ui["loop"])
        ed._set_playhead(min(ed._dur(), ui.get("position", 0)))
        if ui.get("program"):
            w.program.set(True)
        ed.timeline_view.yview_moveto(ui.get("scroll", 0))
        self.flush(automatic=True)
        if ed.reg and ed.reg.ilegible:
            text = "No se pudieron leer las zonas y las notas guardadas. Si creas otras, ese archivo se conserva aparte."
            w._append_log(text)
            w.f.after(1, ed.status, text)  # Después de lo que se dice al abrir, que lo taparía.

    def export_timeline(self, suffix=".xml", parent=None):
        """`parent` es la ventana que lo pide, para que las preguntas salgan sobre ella y no la dejen detrás."""
        if not self.ready() or not self.w.info or not self.flush():
            return
        w, draft = self.w, None
        montage, lent = w.montage.mode == "montage", w.montage.lent
        if montage and not w.montage.doc:
            w.editor.status("Añade clips al montaje antes de exportarlo.")
            return
        if not montage and w.codex.review.pending:
            draft = self.ask_draft(parent=parent)
            if not draft:
                return
        name = "Montaje" if montage else "Fuente"
        if lent:
            name = shorts_ui.file_stem({"short_id": lent.doc["short_id"], "title": lent.title})
        filename = filedialog.asksaveasfilename(
            parent=parent or w.f.winfo_toplevel(),
            title="Exportar timeline",
            initialdir=self.exports("XML") or Path(w.info["path"]).parent,
            initialfile=name + suffix,
            defaultextension=suffix,
            filetypes=[("Timeline", "*" + suffix)],
        )
        if not filename:
            return
        if Path(filename).suffix.lower() != suffix:
            messagebox.showerror("Exportar timeline", f"Usa la extensión {suffix}.")
            return
        try:
            self.write_timeline(filename, draft=draft)
        except (OSError, ValueError) as error:
            messagebox.showerror("Exportar timeline", explain(error))

    def ask_draft(self, *, video=False, parent=None):
        """Hay cortes propuestos sin aplicar: `apply`, `ignore` o None si se cancela."""
        applied = sum(c.get("enabled", True) for c in (self.w.trims or {}).get("cuts", ()))
        return DraftDialog(parent or self.w.f.winfo_toplevel(), applied, video=video).ask()

    def write_timeline(self, filename, *, draft=None):
        """Exporta a .xml o .fcpxml lo que enseña la app, sin preguntar.

        Con un borrador en revisión hay que decidir antes: `draft="apply"` lo aplica, con deshacer, y exporta lo
        que se ve en Con cortes. `draft="ignore"` exporta solo lo aplicado. El final llega por `timeline_done`
        o `ui_error`. En `timeline_done`, `program` dice si es el episodio y no un montaje o un short, y `edition`, cómo
        estaba al empezar: las cámaras se pueden cambiar mientras se escribe."""
        import timeline_exchange

        w, path = self.w, Path(filename)
        if w.timing.busy() or w.codex.busy or self.pending:
            raise ValueError("Espera a que termine la operación actual.")
        if not w.info:
            raise ValueError("Importa el episodio antes de exportarlo.")
        if path.suffix.lower() not in (".xml", ".fcpxml"):
            raise ValueError("Exporta el timeline como .xml o .fcpxml.")
        document = w.montage.doc if w.montage.mode == "montage" else None
        if w.montage.mode == "montage" and not document:
            raise ValueError("Añade clips al montaje antes de exportarlo.")
        if not document and w.codex.review.pending:
            if draft not in ("apply", "ignore"):
                raise ValueError("Hay cortes propuestos sin aplicar. Aplícalos o exporta solo lo aplicado.")
            if draft == "apply":
                w.codex.review.accept(ask=False)
        marks = w.editor.reg.marcas if w.editor.reg else []
        snapshot = deepcopy((w.info, document, w.trims, marks))
        # Los planos son los de estos cortes, aunque en pantalla se vea el borrador.
        shots = w.angles.frozen(w.angles.unused(document) if document else w._skip_intervals)
        edition = w.flow._signature()
        w.editor.status("Preparando el timeline…")

        def work():
            result = timeline_exchange.write(filename, *snapshot, shots=shots, cancel=w.cancel)
            paths = dict.fromkeys(Path(row["path"]) for row in media_sequence.tracks(snapshot[0]))
            w.events.put({"tipo": "timeline_done", "path": result, "program": document is None, "edition": edition,
                          "missing": [path.name for path in paths if not path.is_file()]})

        w._background(work, label="export:timeline")

    def exports(self, category):
        if self.current:
            return self.current.root / "Exports" / category
        return None
