"""Project lifecycle for Automático. All dialogs and widget reads stay on Tk."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import app_paths
import project_store as storage
from editorial_io import atomic_write_json, read_json
from inspector.theme import ACCENT, ACCENT_HOVER, BG, BORDER, MUTED, SURFACE_RAISED, TEXT


class DraftDialog(ctk.CTkToplevel):
    """Exportar con un borrador sin aplicar: `apply`, `ignore` o None si se cancela."""

    def __init__(self, parent, applied):
        super().__init__(parent, fg_color=BG)
        self.choice = None
        self.title("Borrador sin aplicar")
        self.resizable(False, False)
        ctk.CTkLabel(self, text="Hay cortes propuestos sin aplicar", text_color=TEXT, anchor="w",
                     font=ctk.CTkFont(size=16, weight="bold")).pack(fill="x", padx=20, pady=(18, 4))
        ctk.CTkLabel(self, text="Al aplicarlos, el timeline sale como lo ves en Con cortes. Podrás deshacerlo con ⌘Z.\n"
                     + (f"Sin aplicarlos, sale solo con los {applied} recortes activos." if applied > 1 else
                        "Sin aplicarlos, sale solo con el recorte activo." if applied else
                        "Sin aplicarlos, sale el episodio entero."),
                     text_color=MUTED, wraplength=520, justify="left", anchor="w").pack(fill="x", padx=20)
        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=(14, 18))
        for text, choice, colors in (
            ("Aplicar y exportar", "apply", (ACCENT, ACCENT_HOVER)),
            ("Exportar solo lo aplicado", "ignore", (SURFACE_RAISED, BORDER)),
            ("Cancelar", None, (SURFACE_RAISED, BORDER)),
        ):
            ctk.CTkButton(buttons, text=text, height=34, width=168, fg_color=colors[0], hover_color=colors[1],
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


class Projects:
    def __init__(self, workspace):
        self.w = workspace
        self.current = None
        self.pending = None
        self.recents = app_paths.STATE_DIR / "recent-projects.json"
        self.timer = workspace.f.after(15000, self.tick)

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
            self.w.flow.reset()  # Antes de soltar la carpeta: anota ahí lo que quede a medias.
            if self.current:
                self.current.release()
        self.current = project
        if changes and project:
            self.w.flow.load()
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

    def leaving(self, then):
        """True si «Preparar episodio» está en marcha. Al aceptar, se detiene y después sigue `then`."""
        flow = self.w.flow
        if not flow.running:
            return False
        if messagebox.askokcancel(
            "Preparar episodio",
            "Se está preparando el episodio. Para cambiar de proyecto hay que detenerlo. Lo terminado se conserva "
            "y podrás continuar cuando vuelvas a abrir este proyecto.",
            parent=self.w.f.winfo_toplevel(),
        ):
            flow.leave(then)
        return True

    def new(self, folder=None):
        if self.leaving(lambda: self.new(folder)) or not self.ready() or not self.flush():
            return False
        path = folder or self.choose()
        if not path:
            return False
        try:
            self.create(path)
        except ValueError as error:
            messagebox.showerror("Nuevo proyecto", str(error))
            return False
        return True

    def create(self, folder):
        """Crea un proyecto en una carpeta vacía y lo abre, sin preguntar."""
        if self.w.flow.running or not self.ready():
            raise ValueError("Espera a que termine la operación actual.")
        self.keep()
        project = storage.Project(folder)
        try:
            project.create()
        except OSError as error:
            raise ValueError(str(error)) from error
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
        return storage.snapshot(active, doc, w.fingerprint, ui)

    def flush(self, *, automatic=False):
        if not self.current:
            return True
        if self.w.sources.loading or self.pending:
            return False
        try:
            state = self.capture()
            if self.current.save(state, automatic=automatic) and self.w.info:
                self.w.info["sequence"] = state["sequence"]
            return True
        except (OSError, ValueError) as error:
            self.w.editor.status(f"No se pudo guardar · {error}")
            if not automatic:
                messagebox.showerror("Guardar proyecto", str(error))
            return False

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
        if self.leaving(self.save_as) or not self.ready() or not self.flush():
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
            messagebox.showerror("Guardar como", str(error))

    def open(self, path=None, *, version=False):
        if self.leaving(lambda: self.open(path, version=version)) or not self.ready() or not self.flush():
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
                data = project.load(path)
            else:
                data, warning = project.open_state(path)
                if warning and not messagebox.askyesno(
                    "Recuperar proyecto",
                    f"{warning} ¿Abrir la última copia legible?",
                ):
                    project.release()
                    return
            self.open_data(project, data)
        except (ValueError, OSError) as error:
            messagebox.showerror("Abrir proyecto", str(error))

    def open_data(self, project, data, destination=None):
        w = self.w
        if not data["active"]:
            if destination:
                project = project.duplicate(destination, data)
            self.empty(project)
            w.sources.empty = list(data["editor"].get("empty", []))
            w.editor._armar_pistas()
            w.sources.update_bar()
            return
        replacements = {}
        for row in data["sequence"]["tracks"]:
            original = row["path"]
            if original not in replacements and not Path(original).is_file():
                chosen = filedialog.askopenfilename(
                    parent=w.f.winfo_toplevel(), title=f"Localizar {original}"
                )
                if not chosen:
                    return
                replacements[original] = str(Path(chosen).resolve())

        def work():
            target = project.duplicate(destination, data) if destination else project
            info = target.prepare(data, replacements)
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
        w.sources.loading = True
        w.sources.previous_title = w.pipeline_title.cget("text")
        w.pipeline_title.configure(text="Abriendo proyecto…")
        w._background(work, label="media")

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

    def export_timeline(self, suffix=".xml"):
        if not self.ready() or not self.w.info or not self.flush():
            return
        w, draft = self.w, None
        montage = w.montage.mode == "montage"
        if montage and not w.montage.doc:
            w.editor.status("Añade clips al montaje antes de exportarlo.")
            return
        if not montage and w.codex.review.pending:
            applied = sum(c.get("enabled", True) for c in (w.trims or {}).get("cuts", ()))
            draft = DraftDialog(w.f.winfo_toplevel(), applied).ask()
            if not draft:
                return
        filename = filedialog.asksaveasfilename(
            parent=w.f.winfo_toplevel(),
            title="Exportar timeline",
            initialdir=self.exports("XML") or Path(w.info["path"]).parent,
            initialfile=("Montaje" if montage else "Fuente") + suffix,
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
            messagebox.showerror("Exportar timeline", str(error))

    def write_timeline(self, filename, *, draft=None):
        """Exporta a .xml o .fcpxml lo que enseña la app, sin preguntar.

        Con un borrador en revisión hay que decidir antes: `draft="apply"` lo aplica, con deshacer, y exporta lo
        que se ve en Con cortes. `draft="ignore"` exporta solo lo aplicado. El final llega por `timeline_done`
        o `ui_error`."""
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
        w.editor.status("Preparando el timeline…")

        def work():
            result = timeline_exchange.write(filename, *snapshot, shots=shots, cancel=w.cancel)
            w.events.put({"tipo": "timeline_done", "path": result})

        w._background(work, label="export:timeline")

    def exports(self, category):
        if self.current:
            return self.current.root / "Exports" / category
        return None
