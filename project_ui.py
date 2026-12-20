"""Project lifecycle for Automático. All dialogs and widget reads stay on Tk."""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import app_paths
import project_store as storage
from editorial_io import atomic_write_json, read_json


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
        self.current = project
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

    def new(self, folder=None):
        if not self.ready() or not self.flush():
            return False
        path = folder or self.choose()
        if not path:
            return False
        project = storage.Project(path)
        try:
            project.create()
        except (OSError, ValueError) as error:
            messagebox.showerror("Nuevo proyecto", str(error))
            return False
        self.empty(project)
        return True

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
        w.project_title.configure(text=project.root.name[:30])
        w.project_status.configure(text="Proyecto vacío")
        w.pipeline_title.configure(text="Importa cámaras y micrófonos")
        w.output_entry.configure(state="normal")
        w.output_entry.delete(0, "end")
        w.output_entry.insert(0, str(project.root))
        w._set_processing(False)
        w.run_button.configure(state="disabled")
        w.open_export_button.grid_remove()
        w.progress.set(0)
        w.editor.status(f"Proyecto · {project.root}")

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
            "options": w._run_options(),
            "skip": bool(w.skip_check.get()),
            "selection": [list(key) for key in w.layers.selection],
            "clips": list(w.montage.selection),
            "tool": w.layers.tool,
        }
        if other := w.montage.other_view():
            ui["other_view"] = other
        return storage.snapshot(active, doc, w.fingerprint, ui)

    def flush(self, *, automatic=False):
        if not self.current:
            return True
        if self.w.sources.loading or self.pending:
            return False
        try:
            state = self.capture()
            if self.current.save(state) and self.w.info:
                self.w.info["sequence"] = state["sequence"]
            return True
        except (OSError, ValueError) as error:
            self.w.editor.status(f"No se pudo guardar · {error}")
            if not automatic:
                messagebox.showerror("Guardar proyecto", str(error))
            return False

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
        if not self.ready() or not self.flush():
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
        if not self.ready() or not self.flush():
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
            project = self.current if version else storage.Project(Path(path).parent)
            if version and Path(path) not in project.versions():
                raise ValueError("Elige una versión de este proyecto.")
            if not version and Path(path).resolve() != project.file:
                raise ValueError(f"Selecciona {storage.NAME}.")
            try:
                data = project.load(path if version else None)
            except (ValueError, OSError):
                if version:
                    raise
                for revision in project.versions():
                    try:
                        data = project.load(revision)
                        break
                    except (OSError, ValueError):
                        continue
                else:
                    raise
                if not messagebox.askyesno(
                    "Recuperar proyecto",
                    "No se pudo leer el proyecto. ¿Recuperar la última versión válida?",
                ):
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
        ed.timeline_view.yview_moveto(ui.get("scroll", 0))
        self.flush(automatic=True)

    def export_timeline(self, suffix=".xml"):
        import timeline_exchange

        if not self.ready() or not self.w.info or not self.flush():
            return
        w = self.w
        document = w.montage.doc if w.montage.mode == "montage" else None
        if w.montage.mode == "montage" and not document:
            w.editor.status("Añade clips al montaje antes de exportarlo.")
            return
        filename = filedialog.asksaveasfilename(
            parent=w.f.winfo_toplevel(),
            title="Exportar timeline",
            initialdir=self.exports("XML") or Path(w.info["path"]).parent,
            initialfile=("Montaje" if document else "Fuente") + suffix,
            defaultextension=suffix,
            filetypes=[("Timeline", "*" + suffix)],
        )
        if not filename:
            return
        try:
            if Path(filename).suffix.lower() != suffix:
                raise ValueError(f"Usa la extensión {suffix}.")
            marks = w.editor.reg.marcas if w.editor.reg else []
            result = timeline_exchange.write(filename, w.info, document, w.trims, marks)
            w._append_log(f"Timeline editable · {result}")
            w.editor.status(f"Timeline exportado · {result.name}")
        except (OSError, ValueError) as error:
            messagebox.showerror("Exportar timeline", str(error))

    def exports(self, category):
        if self.current:
            return self.current.root / "Exports" / category
        return None
