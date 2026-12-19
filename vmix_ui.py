"""Explicit monitor / on-air modes for the optional vMix companion."""

from __future__ import annotations

import json
import queue
import threading
from tkinter import messagebox

import customtkinter as ctk

import app_paths
from editorial_io import atomic_write_json
from voice_ui import button, GREEN, PANEL, DIM
from vmix_director import Director, Route, VMix, run

METERS = "Medidores de vMix · XML"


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
        win.geometry("716x602")
        win.minsize(692, 586)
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
        table = ctk.CTkFrame(win, fg_color=PANEL)
        table.pack(fill="x", padx=16, pady=5)
        for col, label in enumerate(("Usar", "Persona", "Canal / entrada", "Cámara", "Actividad")):
            ctk.CTkLabel(table, text=label, text_color=DIM).grid(row=0, column=col, padx=10, pady=(5, 0))
        self.project_samples = {}
        if w.layers.store and w.result:
            for key, track in w.layers.store.master["tracks"].items():
                sample = w.mics.samples.get(track["stream_index"])
                if sample and track.get("focus") and track.get("sample") == sample:
                    self.project_samples[track["label"].casefold()] = (
                        w.layers.store.root / "tracks" / key / "audio.flac",
                        sample,
                    )
        self.rows = []
        self.indicators = []
        for i in range(4):
            item = cfg.get(f"mic{i}", {})
            on = ctk.CTkCheckBox(table, text="", width=26, checkbox_width=20, checkbox_height=20)
            if item.get("enabled", True):
                on.select()
            self.controls.append(on)
            on.grid(row=i + 1, column=0)
            default = w.track_widgets[i]["label"].get().strip() if i < len(w.track_widgets) else ""
            name = self.entry(table, item.get("label", default or f"Mic {i + 1}"), i + 1, 1, 182)
            channel = self.entry(table, item.get("channel", i + 1), i + 1, 2, 93)
            camera = self.entry(table, item.get("camera", 1 + i // 2), i + 1, 3, 78)
            self.rows.append((on, name, channel, camera))
            meter = ctk.CTkLabel(table, text="—", width=138, text_color=DIM)
            meter.grid(row=i + 1, column=4)
            self.indicators.append(meter)
        timing = ctk.CTkFrame(win, fg_color="transparent")
        timing.pack(fill="x", padx=16, pady=3)
        self.settings = {}
        for i, (key, title, default) in enumerate(
            [
                ("wide", "Plano general", 3),
                ("confirm", "Confirmar · s", 0.48),
                ("hold", "Plano mín. · s", 2.4),
                ("quiet", "Silencio · s", 2.5),
                ("threshold", "Umbral XML · dB", -38),
            ]
        ):
            timing.grid_columnconfigure(i, weight=1)
            ctk.CTkLabel(timing, text=title, text_color=DIM).grid(row=0, column=i)
            self.settings[key] = self.entry(timing, cfg.get(key, default), 1, i, 104)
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
        self.monitor = button(actions, "Solo monitor", lambda: self.start(False), color=GREEN, width=162)
        self.monitor.pack(side="left")
        self.arm = button(
            actions, "Enviar cortes a vMix…", lambda: self.start(True), color="#963f3c", width=192
        )
        self.arm.pack(side="left", padx=8)
        self.controls.extend([self.monitor, self.arm, self.embedding, self.manual])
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
        for i, (on, name, ch, cam) in enumerate(self.rows):
            result[f"mic{i}"] = dict(
                enabled=bool(on.get()),
                label=name.get().strip() or f"Mic {i + 1}",
                channel=ch.get().strip(),
                camera=cam.get().strip(),
            )
        return result

    def start(self, armed):
        if self.worker:
            return
        cfg = self.config()
        try:
            VMix(cfg["address"])  # Validate the endpoint before saving any preferences.
            routes = []
            self.selected = []
            for i in range(4):
                row = cfg[f"mic{i}"]
                if row["enabled"]:
                    routes.append(Route(int(row["channel"]), int(row["camera"]), row["label"]))
                    self.selected.append(i)
            if not routes:
                raise ValueError("Activa algún micrófono.")
            d = Director(
                routes, int(cfg["wide"]), float(cfg["confirm"]), float(cfg["hold"]), float(cfg["quiet"])
            )
            device = self.devices[self.source.get()]
            threshold = float(cfg["threshold"]) if device is None else -38
            if not -100 <= threshold <= 0:
                raise ValueError("Usa un umbral entre −100 y 0 dB.")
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
                summary = "\n".join(f"{r.label} → entrada {r.camera}" for r in routes)
                if not messagebox.askyesno(
                    "Control en vivo",
                    f"¿Cambiar la salida de programa de {cfg['address']}?\n\n{summary}\nPlano general → entrada {d.wide}\n\nSe enviarán cortes en directo hasta que pulses Detener.",
                    parent=self.win,
                    default="no",
                ):
                    return
            atomic_write_json(self.preferences, cfg)
        except (ValueError, OSError) as error:
            self.message.configure(text=str(error))
            return
        self.stop = threading.Event()
        for c in self.controls:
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
                for c in self.controls:
                    c.configure(state="normal")
                self.halt.configure(state="disabled")
                self.mode(self.source.get())
                self.state.configure(text="DETENIDO", text_color=DIM)
                self.message.configure(text=event[1])
                for label in self.indicators:
                    label.configure(text="—", text_color=DIM)
            elif not self.stop.is_set():
                _, cam, active, levels = event
                self.message.configure(
                    text=f"Plano propuesto · entrada {cam}" if cam else "Esperando voz sostenida…"
                )
                for i, on, db in zip(self.selected, active, levels):
                    self.indicators[i].configure(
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
