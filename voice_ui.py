"""Optional multi-mic controls, independent of the editor's transport and ASR."""

from __future__ import annotations

import json
from pathlib import Path
import re
from tkinter import filedialog

import customtkinter as ctk

GREEN = "#23825d"
DIM = "#a2b5ac"
PANEL = "#1d2521"


def button(parent, text, action, *, color="#35443c", width=90):
    return ctk.CTkButton(
        parent, text=text, command=action, width=width, height=29, fg_color=color, hover_color="#406953"
    )


def timecode(t):
    return f"{int(t // 60):02}:{t % 60:05.2f}"


def span(pair):
    return " – ".join(map(timecode, pair))


class Microphones:
    def __init__(self, workspace):
        self.w = workspace
        self.win = self.live = None
        self.reset()

    def reset(self):
        self.close()
        self.enabled = set()
        self.samples = {}
        self.protected = {}
        self.reports = {}
        self.embeddings = True
        self.refresh()

    def refresh(self):
        if hasattr(self, "launcher"):
            n = sum(bool(t["selected"].get()) and t["idx"] in self.enabled for t in self.w.track_widgets)
            self.launcher.configure(text=f"Micrófonos · {n}" if n else "Micrófonos")
            self.w.inspector.audio.refresh()

    def restore(self, store):
        if store.master.get("derivation"):
            return
        self.close()
        self.enabled = set()
        self.samples = {}
        self.protected = {}
        self.embeddings = (store.master.get("transcription") or {}).get("voice_embeddings") is not False
        self.reports = {}
        try:
            reports = json.loads((store.root / "voice-focus.json").read_text(encoding="utf-8"))["tracks"]
        except (OSError, ValueError, KeyError):
            reports = {}
        for key, track in store.master["tracks"].items():
            if track.get("focus"):
                i = track["stream_index"]
                self.enabled.add(i)
                if track.get("sample"):
                    self.samples[i] = track["sample"]
                self.protected[i] = list(track.get("protected", []))
                if key in reports:
                    self.reports[i] = reports[key]
        self.refresh()

    def options(self, i):
        return dict(focus=i in self.enabled, sample=self.samples.get(i), protected=self.protected.get(i, []))

    def close(self):
        if self.win:
            self.win.destroy()
            self.win = None

    def open(self):
        if self.win:
            self.win.lift()
            self.rows()
            return
        win = self.win = ctk.CTkToplevel(self.w.f, fg_color="#111713")
        win.title("Micrófonos · Transcriptor")
        win.geometry("764x508")
        win.minsize(718, 400)
        win.transient(self.w.f.winfo_toplevel())  # Delante de la principal, para marcar rangos sin que se esconda.
        win.protocol("WM_DELETE_WINDOW", self.close)
        for keys in ("<Escape>", *(("<Command-w>", "<Command-W>") if self.w.editor.aqua else ("<Control-w>",))):
            win.bind(keys, lambda _e: self.close())
        header = ctk.CTkFrame(win, fg_color="transparent")
        header.pack(fill="x", padx=18, pady=(16, 6))
        ctk.CTkLabel(header, text="Voces por micrófono", font=ctk.CTkFont(size=19, weight="bold")).pack(
            side="left"
        )
        button(header, "Sincronizar archivos…", self.sync, color=GREEN).pack(side="right")
        ctk.CTkLabel(
            win,
            text="Usa una pista por persona. Todas las pistas VOZ sirven de referencia. Solo se filtran las que actives aquí.\nEn las activas se usa el nombre de la pista en lugar de la diarización.",
            anchor="w",
            justify="left",
            text_color=DIM,
        ).pack(fill="x", padx=18, pady=4)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=8)
        self.encoder = ctk.CTkCheckBox(
            bar, text="Reconocer la voz por su huella", command=self.toggle_encoder
        )
        if self.embeddings:
            self.encoder.select()
        self.encoder.pack(side="left")
        for name, state in [("Ninguna", False), ("Todas las VOZ", True)]:
            button(bar, name, lambda s=state: self.toggle_all(s)).pack(side="right", padx=(6, 0))
        self.body = ctk.CTkScrollableFrame(win, fg_color="#141b17")
        # Lo de abajo se coloca antes: con la ventana pequeña cede la lista y no el texto ni «Listo».
        footer = ctk.CTkFrame(win, fg_color="transparent")
        footer.pack(side="bottom", fill="x", padx=18, pady=(4, 14))
        ctk.CTkLabel(
            win,
            text="Arrastra con clic derecho sobre la regla del timeline o selecciona una zona. Usa 3–8 s de voz sola.\n«Conservar» protege ese fragmento del filtro.\nPulsa el botón de transcribir de la pestaña Audio para aplicar los cambios.",
            text_color=DIM,
            justify="left",
            anchor="w",
        ).pack(side="bottom", fill="x", padx=18, pady=(10, 4))
        self.body.pack(fill="both", expand=True, padx=14)
        self.message = ctk.CTkLabel(
            footer, text="La selección de la regla tiene prioridad sobre la zona.", text_color="#e0bf79"
        )
        self.message.pack(side="left")
        button(footer, "Listo", self.close, color=GREEN).pack(side="right")
        self.rows()
        win.after(150, lambda: win.lift() if self.win is win else None)

    def toggle_encoder(self):
        self.embeddings = bool(self.encoder.get())
        self.rows()

    def toggle_all(self, on):
        self.enabled = {t["idx"] for t in self.w.track_widgets if t["selected"].get()} if on else set()
        self.rows()

    def toggle(self, t):
        i = t["idx"]
        if i in self.enabled and t["selected"].get():
            self.enabled.remove(i)
        else:
            self.enabled.add(i)
            t["selected"].select()
        self.rows()

    def mark(self, t, kind):
        i = t["idx"]
        pair = self.w.editor.loop or self.w.layers.selected_range()
        if not pair:
            self.message.configure(text="Selecciona un rango en el timeline primero.")
            return
        a, b = pair
        if kind == "sample":
            if not 1 <= b - a <= 30:
                self.message.configure(text="La muestra debe durar entre 1 y 30 segundos.")
                return
            self.samples[i] = [a, b]
            self.embeddings = True
            self.encoder.select()
        elif [a, b] not in self.protected.setdefault(i, []):
            self.protected[i].append([a, b])
        self.message.configure(text=f"Rango asignado · {span(pair)}")
        self.enabled.add(i)
        t["selected"].select()
        self.rows()

    def clear(self, i, kind):
        if kind == "sample":
            self.samples.pop(i, None)
        else:
            self.protected.pop(i, None)
        self.rows()

    def show(self, pair):
        self.w.editor._set_loop(*pair)
        self.w.editor._set_playhead(pair[0])

    def rows(self):
        self.refresh()
        for widget in self.body.winfo_children():
            widget.destroy()
        if not self.w.track_widgets:
            ctk.CTkLabel(
                self.body,
                text="Sincroniza dos o más archivos de micrófono, con un video de referencia opcional.\nSi los archivos ya están alineados, cierra este panel y usa Importar o Añadir.",
                text_color=DIM,
            ).pack(pady=42)
        for pos, t in enumerate(self.w.track_widgets):
            i = t["idx"]
            card = ctk.CTkFrame(self.body, fg_color=PANEL)
            card.pack(fill="x", padx=4, pady=4)
            card.grid_columnconfigure(0, weight=1)
            label = t["label"].get().strip() or f"Voz {pos + 1}"
            toggle = ctk.CTkCheckBox(card, text=label[:21], command=lambda t=t: self.toggle(t))
            if i in self.enabled and t["selected"].get():
                toggle.select()
            toggle.grid(row=0, column=0, sticky="w", padx=10, pady=9)
            button(card, "Usar selección como voz", lambda t=t: self.mark(t, "sample"), color=GREEN).grid(
                row=0, column=1, padx=4
            )
            button(card, "Automática", lambda i=i: self.clear(i, "sample")).grid(row=0, column=2, padx=4)
            button(card, "Conservar", lambda t=t: self.mark(t, "keep")).grid(row=0, column=3, padx=4)
            r = self.reports.get(i, {})
            ranges = (
                [self.samples[i]]
                if i in self.samples
                else r.get("samples", [])
                if r.get("enrollment") == "auto"
                else []
            )
            mode = "Muestra" if i in self.samples else "Automática"
            if ranges:
                mode += " · " + span(ranges[0])
            if not self.embeddings:
                mode = "Solo análisis acústico"
            if "rejected_s" in r:
                mode += f"     Última pasada · {r['rejected_s']:.1f} s filtrados"
            ctk.CTkLabel(card, text=mode, text_color=DIM, anchor="w").grid(
                row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 6)
            )
            if ranges and self.embeddings:
                button(card, "Ver muestra", lambda pair=ranges[0]: self.show(pair)).grid(
                    row=1, column=2, padx=4, pady=(0, 7)
                )
            if r.get("rejected"):
                button(card, "Revisar", lambda i=i: self.review(i)).grid(row=1, column=3, padx=4, pady=(0, 7))
            if self.protected.get(i):
                button(
                    card, f"Quitar protección ({len(self.protected[i])})", lambda i=i: self.clear(i, "keep")
                ).grid(row=2, column=0, sticky="w", padx=10, pady=(0, 8))

    def review(self, i):
        ranges = self.reports[i]["rejected"]
        current = self.w.editor.loop
        pos = next((j for j, pair in enumerate(ranges) if not current or pair[0] > current[0] + 0.001), 0)
        self.show(ranges[pos])
        self.message.configure(
            text=f"Posible filtración {pos + 1} de {len(ranges)} · Pulsa Revisar para avanzar."
        )

    def sync(self):
        import project_store

        w = self.w
        if not w.projects.ready() or not w.projects.flush():
            return
        files = filedialog.askopenfilenames(
            parent=self.win,
            title="Elige los micros y, si quieres, un video con sonido de cámara",
            filetypes=[
                (
                    "Audio y video",
                    "*.wav *.flac *.aiff *.aif *.mp3 *.ogg *.m4a *.mov *.mp4 *.mka *.mkv *.webm *.mxf",
                ),
                ("Todos", "*"),
            ],
        )
        if not files:
            return
        videos = [p for p in files if Path(p).suffix.lower() in {".mov", ".mkv", ".mp4", ".webm", ".mxf"}]
        if len(videos) > 1:
            self.message.configure(text="Elige un solo video como referencia de sincronía.")
            return
        video = videos[0] if videos and len(files) > 1 else None
        audios = [p for p in files if p != video]
        if len(audios) == 1 and not video and videos:
            video = videos[0]  # a single multitrack video retains its picture
        project = w.projects.current
        if not project:
            chosen = w.projects.choose()
            if not chosen:
                return
            project = project_store.Project(chosen)
            try:
                project.create()
            except (ValueError, OSError) as error:
                self.message.configure(text=str(error))
                return
        ext = ".mkv" if video else ".mka"
        out = filedialog.asksaveasfilename(
            parent=self.win,
            title="Guardar copia sincronizada con nombre nuevo",
            initialdir=str(project.root / "Exports/Render"),
            initialfile="Podcast sincronizado" + ext,
            defaultextension=ext,
            filetypes=[("Matroska", "*" + ext)],
        )
        if not out:
            return
        if Path(out).exists() or Path(out).suffix.lower() != ext:
            self.message.configure(text="Elige un archivo nuevo con extensión " + ext)
            return
        self.close()
        w.pipeline_title.configure(text="Sincronizando micros…")

        def work():
            import media_sequence as seq
            from editorial_io import atomic_write_json
            from medios import inspeccionar
            from voice_sync import assemble

            inputs = []
            for path in audios:
                tracks = inspeccionar(path)["pistas"]
                for t in tracks:
                    name = re.sub(r"(?i)[ _-]*rawvoice$", "", Path(path).stem) or Path(path).stem
                    if len(tracks) > 1:
                        name = t.get("titulo") or f"{name} {t['idx'] + 1}"
                    inputs.append((path, t["idx"], name))
            assemble(
                inputs,
                out,
                video=video,
                cancel=w.cancel,
                log=lambda text: w.events.put(dict(tipo="log", message=text)),
            )
            tracks = seq.collect([out], cancel=w.cancel)
            for row in tracks:
                if row["kind"] == "audio":
                    row.update(voice=True, focus=True)
            path = project.new_folder() / "Secuencia.tseq"
            info = seq.compose(path, {"schema": seq.SCHEMA, "tracks": tracks, "camera": 0})
            atomic_write_json(path, info["sequence"])
            w.events.put({"tipo": "media_ready", "project": project, "info": info, "state": {}})

        w._background(work, label="sync")

    def open_live(self):
        if self.live and self.live.win.winfo_exists():
            self.live.win.lift()
            return
        from vmix_ui import LiveWindow

        self.live = LiveWindow(self.w)

    def shutdown(self):
        if self.live:
            self.live.stop.set()
