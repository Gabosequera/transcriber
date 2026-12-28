"""Explicit monitor / on-air modes for the optional vMix companion."""

from __future__ import annotations

import json
import queue
import threading
from tkinter import messagebox

import customtkinter as ctk

import app_paths
import vmix_mapping as mapping
from editorial_io import atomic_write_json
from voice_ui import button, GREEN, PANEL, DIM
from vmix_director import VMix, run

METERS = "Medidores de vMix · XML"
MICS = "Micrófonos"
SHARED = "Planos compartidos"


def load_examples(mapped):
    """Read only the requested manual examples from the local project cache."""
    import soundfile as sf
    from voice_focus import RATE

    examples = {}
    for pos, (file, (a, b)) in mapped.items():
        if not file.is_file():
            raise ValueError("Reanuda el proyecto para crear la copia de audio de la muestra.")
        wave, rate = sf.read(file, start=round(a * RATE), stop=round(b * RATE), dtype="float32")
        if wave.ndim != 1 or rate != RATE or len(wave) < RATE * 0.95:
            raise ValueError("Muestra de voz no válida en el proyecto.")
        examples[pos] = wave
    return examples


class CameraMap:
    """Editable mapping with one scroll area. Only the visible page owns widgets."""

    def __init__(self, parent, cfg, names):
        self.mics = mapping.microphones(cfg, names)
        self.shared = cfg.get("shared", [])
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=(7, 3))
        self.tabs = ctk.CTkSegmentedButton(bar, values=[MICS, SHARED], command=self.show,
                                           selected_color=GREEN, selected_hover_color=GREEN)
        self.tabs.pack(side="left")
        self.add = button(bar, "+ Micrófono", self.append, width=156)
        self.add.pack(side="right")
        self.table = ctk.CTkScrollableFrame(parent, fg_color=PANEL, height=160)
        self.table.pack(fill="both", expand=True, padx=16, pady=4)
        self.page = None
        self.show(MICS)

    def snapshot(self):
        if self.page == MICS:
            for key, (on, name, ch, cam) in self.rows.items():
                self.mics[key] = dict(
                    enabled=bool(on.get()),
                    label=name.get().strip() or f"Mic {int(key[3:]) + 1}",
                    channel=ch.get().strip(),
                    camera=cam.get().strip(),
                )
        elif self.page == SHARED:
            self.shared = [
                dict(camera=cam.get().strip(), members=[k for k, check in boxes.items() if check.get()])
                for cam, boxes in self.shots
            ]

    def show(self, page):
        self.snapshot()
        self.page = page
        self.tabs.set(page)
        self.draw()

    def append(self):
        self.snapshot()
        if self.page == MICS:
            mapping.add_mic(self.mics)
        else:
            self.shared.append(dict(camera="", members=[]))
        self.draw(bottom=True)

    def remove(self, key):
        self.snapshot()
        if self.page == MICS:
            if len(self.mics) == 1:
                return
            mapping.remove_mic(self.mics, self.shared, key)
        else:
            self.shared.pop(key)
        self.draw()

    def draw(self, bottom=False):
        for child in self.table.winfo_children():
            child.destroy()
        self.controls = [self.tabs, self.add]
        self.rows, self.shots, self.indicators = {}, [], {}
        self.body = ctk.CTkFrame(self.table, fg_color="transparent")
        self.body.pack(fill="x")
        if self.page == MICS:
            self.add.configure(text="+ Micrófono")
            self.draw_mics()
        else:
            self.add.configure(text="+ Plano compartido")
            self.draw_shots()
        self.table.update_idletasks()
        self.table.master.yview_moveto(1 if bottom else 0)

    def field(self, parent, value, width):
        entry = ctk.CTkEntry(parent, width=width)
        entry.insert(0, str(value))
        self.controls.append(entry)
        return entry

    def draw_mics(self):
        table = self.body
        table.grid_columnconfigure(1, weight=1)
        for col, label in enumerate(("Usar", "Persona", "Canal / entrada", "Vídeo principal", "Actividad")):
            ctk.CTkLabel(table, text=label, text_color=DIM).grid(row=0, column=col, padx=6, sticky="w")
        for i, (key, item) in enumerate(self.mics.items(), 1):
            on = ctk.CTkCheckBox(table, text="", width=24, checkbox_width=20, checkbox_height=20)
            if item["enabled"]:
                on.select()
            name = self.field(table, item["label"], 140)
            channel = self.field(table, item["channel"], 92)
            camera = self.field(table, item["camera"], 92)
            self.rows[key] = (on, name, channel, camera)
            meter = self.indicators[key] = ctk.CTkLabel(table, text="—", width=124, text_color=DIM)
            remove = button(table, "Quitar", lambda k=key: self.remove(k), width=58)
            self.controls.extend([on, remove])
            for col, widget in enumerate((on, name, channel, camera, meter, remove)):
                widget.grid(row=i, column=col, padx=6, pady=3, sticky="ew" if col == 1 else "")

    def draw_shots(self):
        ctk.CTkLabel(self.body, text="Marca a quienes aparecen en cada plano. Se usa al hablar a la vez.",
                     text_color=DIM).pack(anchor="w", padx=10)
        for i, item in enumerate(self.shared):
            card = ctk.CTkFrame(self.body, fg_color="#141b17")
            card.pack(fill="x", padx=5, pady=4)
            for col in range(3):
                card.grid_columnconfigure(col, weight=1, uniform="people")
            header = ctk.CTkFrame(card, fg_color="transparent")
            header.grid(row=0, column=0, columnspan=3, sticky="ew", padx=10, pady=6)
            ctk.CTkLabel(header, text="Entrada de vídeo").pack(side="left")
            camera = self.field(header, item["camera"], 78)
            camera.pack(side="left", padx=8)
            remove = button(header, "Quitar plano", lambda index=i: self.remove(index), width=105)
            remove.pack(side="right")
            self.controls.append(remove)
            boxes = {}
            for j, (key, mic) in enumerate(self.mics.items()):
                label = f"{mic['channel']} · {mic['label']}"
                check = ctk.CTkCheckBox(card, text=label[:22], checkbox_width=18, checkbox_height=18)
                if key in item["members"]:
                    check.select()
                if not mic["enabled"]:
                    check.configure(state="disabled")
                check.grid(row=1 + j // 3, column=j % 3, sticky="w", padx=10, pady=(0, 6))
                boxes[key] = check
            self.shots.append((camera, boxes))


class LiveWindow:
    def __init__(self, w):
        self.w = w
        self.stop = threading.Event()
        self.events = queue.Queue()
        self.controls = []
        self.worker = None
        self.preferences = app_paths.STATE_DIR / "vmix.json"
        try:
            cfg = json.loads(self.preferences.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        win = self.win = ctk.CTkToplevel(w.f, fg_color="#111713")
        win.title("vMix en vivo · Transcriptor")
        win.geometry("780x690")
        win.minsize(728, 624)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.devices = {METERS: None}
        try:
            import sounddevice as sd

            for i, dev in enumerate(sd.query_devices()):
                count = dev["max_input_channels"]
                if count >= 1:
                    self.devices[f"{i} · {dev['name']} · {count} canales"] = i
        except (ImportError, OSError, RuntimeError):
            pass
        header = ctk.CTkFrame(win, fg_color="transparent")
        header.pack(fill="x", padx=18, pady=(14, 8))
        ctk.CTkLabel(header, text="Dirección de cámaras", font=ctk.CTkFont(size=19, weight="bold")).pack(
            side="left"
        )
        self.state = ctk.CTkLabel(header, text="DETENIDO", text_color=DIM)
        self.state.pack(side="right")
        top = ctk.CTkFrame(win, fg_color=PANEL)
        top.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(top, text="vMix · IP y puerto", text_color=DIM).grid(
            row=0, column=0, padx=10, pady=(8, 0), sticky="w"
        )
        ctk.CTkLabel(top, text="Origen del audio", text_color=DIM).grid(
            row=0, column=1, sticky="w", padx=8, pady=(8, 0)
        )
        self.address = self.entry(top, cfg.get("address", "127.0.0.1:8088"), 1, 0, 206)
        self.source = ctk.CTkOptionMenu(
            top, values=list(self.devices), width=406, dynamic_resizing=False, command=self.mode
        )
        self.controls.append(self.source)
        self.source.grid(row=1, column=1, padx=8)
        self.description = ctk.CTkLabel(top, text="", text_color=DIM, anchor="w")
        self.description.grid(row=2, column=0, columnspan=2, padx=10, pady=(2, 6), sticky="ew")
        self.camera_map = CameraMap(win, cfg, [row["label"].get().strip() for row in w.track_widgets])
        self.project_samples = {}
        if w.layers.store and w.result:
            for key, track in w.layers.store.master["tracks"].items():
                sample = w.mics.samples.get(track["stream_index"])
                if sample and track.get("focus") and track.get("sample") == sample:
                    self.project_samples[track["label"].casefold()] = (
                        w.layers.store.root / "tracks" / key / "audio.flac",
                        sample,
                    )
        timing = ctk.CTkFrame(win, fg_color="transparent")
        timing.pack(fill="x", padx=16, pady=3)
        self.settings = {}
        for i, (key, title, default) in enumerate(
            [
                ("wide", "General opcional", 3),
                ("confirm", "Confirmar · s", 0.48),
                ("hold", "Plano mín. · s", 2.4),
                ("quiet", "Silencio · s", 2.5),
                ("threshold", "Umbral XML · dB", -38),
            ]
        ):
            timing.grid_columnconfigure(i, weight=1)
            ctk.CTkLabel(timing, text=title, text_color=DIM).grid(row=0, column=i)
            self.settings[key] = self.entry(timing, cfg.get(key, default), 1, i, 104)
        self.settings["wide"].configure(placeholder_text="Mantener")
        self.embedding = ctk.CTkCheckBox(
            win,
            text="Reconocer voces automáticamente con audio multicanal",
            command=lambda: self.mode(self.source.get()),
        )
        self.embedding.select()
        self.embedding.pack(anchor="w", padx=22, pady=(3, 6))
        self.manual = ctk.CTkCheckBox(
            win, text="Usar muestras manuales del proyecto que coincidan por nombre"
        )
        self.manual.pack(anchor="w", padx=22, pady=(0, 3))
        self.mode(METERS)
        self.message = ctk.CTkLabel(
            win,
            text="Prueba primero el monitor. Cerrar esta ventana detiene el control.",
            wraplength=652,
            justify="left",
            anchor="w",
            height=48,
            text_color="#ebc983",
        )
        self.message.pack(fill="x", padx=20)
        actions = ctk.CTkFrame(win, fg_color="transparent")
        actions.pack(fill="x", padx=18, pady=8)
        self.save = button(actions, "Guardar mapa", self.save_map, width=124)
        self.save.pack(side="left", padx=(0, 8))
        self.monitor = button(actions, "Solo monitor", lambda: self.start(False), color=GREEN, width=162)
        self.monitor.pack(side="left")
        self.arm = button(
            actions, "Enviar cortes a vMix…", lambda: self.start(True), color="#963f3c", width=192
        )
        self.arm.pack(side="left", padx=8)
        self.controls.extend([self.save, self.monitor, self.arm, self.embedding, self.manual])
        self.halt = button(actions, "Detener", self.halt_now, width=126)
        self.halt.pack(side="right")
        self.halt.configure(state="disabled")
        win.after(120, self.poll)
        win.after(150, win.lift)

    def entry(self, parent, value, row, col, width):
        item = ctk.CTkEntry(parent, width=width)
        item.insert(0, str(value))
        item.grid(row=row, column=col, padx=9, pady=4)
        self.controls.append(item)
        return item

    def mode(self, name):
        xml = self.devices[name] is None
        self.description.configure(
            text="Usa el número de entrada de cada micrófono en vMix. Solo se comparan niveles."
            if xml
            else "Canal físico desde 1. Usa una sola interfaz con todos los micros sincronizados."
        )
        self.embedding.configure(state="disabled" if xml else "normal")
        use_samples = not xml and self.embedding.get() and self.project_samples
        self.manual.configure(state="normal" if use_samples else "disabled")
        self.settings["threshold"].configure(state="normal" if xml else "disabled")

    def config(self):
        result = {k: v.get().strip().replace(",", ".") for k, v in self.settings.items()}
        result["address"] = self.address.get().strip()
        self.camera_map.snapshot()
        result.update(mics=self.camera_map.mics, shared=self.camera_map.shared)
        return result

    def validated_config(self):
        cfg = self.config()
        VMix(cfg["address"])  # Parse only. Saving a map never contacts the studio.
        director, selected = mapping.make_director(cfg)
        threshold = mapping.decimal(cfg["threshold"], "Umbral XML") if self.devices[self.source.get()] is None else -38
        if not -100 <= threshold <= 0:
            raise ValueError("Usa un umbral entre −100 y 0 dB.")
        return cfg, director, selected, threshold

    def save_map(self):
        try:
            cfg, director, _, _ = self.validated_config()
            atomic_write_json(self.preferences, cfg)
        except (ValueError, OSError) as error:
            self.message.configure(text=str(error))
            return
        self.message.configure(
            text=f"Mapa guardado · {len(director.routes)} micros activos · "
                 f"{len(director.shared)} planos compartidos disponibles. Control detenido."
        )

    def start(self, armed):
        if self.worker:
            return
        try:
            cfg, d, self.selected, threshold = self.validated_config()
            routes = d.routes
            device = self.devices[self.source.get()]
            model = None
            mapped = {}
            if device is not None and self.embedding.get():
                from diarization import SHERPA_DIR

                model = SHERPA_DIR / "embedding.onnx"
                if self.manual.get():
                    mapped = {
                        pos: self.project_samples[r.label.casefold()]
                        for pos, r in enumerate(routes)
                        if r.label.casefold() in self.project_samples
                    }
                    if not mapped:
                        raise ValueError("Los nombres no coinciden con las muestras del proyecto.")
                    if len({r.label.casefold() for r in routes}) != len(routes):
                        raise ValueError("Usa un nombre diferente para cada persona.")
            if armed:
                if not messagebox.askyesno(
                    "Control en vivo",
                    f"¿Cambiar la salida de programa de {cfg['address']}?\n\n{mapping.summary(d)}"
                    "\n\nSe enviarán cortes en directo hasta que pulses Detener.",
                    parent=self.win,
                    default="no",
                ):
                    return
            atomic_write_json(self.preferences, cfg)
        except (ValueError, OSError) as error:
            self.message.configure(text=str(error))
            return
        self.stop = threading.Event()
        self.shared_labels = {
            s.camera: " + ".join(r.label for r in routes if r.channel in s.channels)
            for s in d.shared
        }
        if self.camera_map.page != MICS:
            self.camera_map.show(MICS)
        for c in self.controls + self.camera_map.controls:
            c.configure(state="disabled")
        self.halt.configure(state="normal")
        self.state.configure(
            text="CONTROL EN VIVO" if armed else "SOLO MONITOR", text_color="#f18b82" if armed else "#68daa2"
        )
        self.message.configure(text="Conectando…")

        def tick(camera, active, levels, switch):
            self.events.put(("tick", camera, list(active), list(levels)))

        def work():
            msg = "Control detenido."
            try:
                run(
                    d,
                    cfg["address"],
                    self.stop,
                    tick,
                    device=device,
                    armed=armed,
                    model=model,
                    threshold=threshold,
                    examples=load_examples(mapped) if mapped else None,
                )
            except Exception as error:
                msg = f"Control detenido · {error}"
            finally:
                self.events.put(("done", msg))

        self.worker = threading.Thread(target=work, daemon=True, name="vmix-live")
        self.worker.start()

    def poll(self):
        while not self.events.empty():
            event = self.events.get_nowait()
            if event[0] == "done":
                self.worker = None
                for c in self.controls + self.camera_map.controls:
                    c.configure(state="normal")
                self.halt.configure(state="disabled")
                self.mode(self.source.get())
                self.state.configure(text="DETENIDO", text_color=DIM)
                self.message.configure(text=event[1])
                for label in self.camera_map.indicators.values():
                    label.configure(text="—", text_color=DIM)
            elif not self.stop.is_set():
                _, cam, active, levels = event
                text = f"Plano propuesto · V{cam}" if cam else "Esperando voz sostenida…"
                if cam in self.shared_labels:
                    text += " · " + self.shared_labels[cam][:60]
                self.message.configure(text=text)
                for i, on, db in zip(self.selected, active, levels):
                    self.camera_map.indicators[i].configure(
                        text=f"{db:5.1f} dB   {'VOZ' if on else '·'}", text_color="#68daa2" if on else DIM
                    )
        self.win.after(100, self.poll)

    def halt_now(self):
        self.stop.set()
        self.halt.configure(state="disabled")
        self.state.configure(text="DETENIENDO…")

    def close(self):
        self.stop.set()
        self.win.destroy()
