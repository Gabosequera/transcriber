"""Ensayo de principio a fin en la app real: de los archivos revueltos a Premiere y a los shorts.

Los medios son inventados (`tools/episode_media.py`) y la IA es simulada (`tools/fake_ai.py`). Whisper, las voces,
la alineación, las risas, la sincronía, las pausas y las cámaras son los de verdad. Ninguna orden de Claude ni de
Codex puede lanzarse: si algo lo intenta, el ensayo falla.

    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_episode_ui.py                      # todo, con los medios cortos
    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_episode_ui.py --only revision,vista # solo esas partes
    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_episode_ui.py --full               # todo, con los medios largos
    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_episode_ui.py --model large-v3-turbo # con otro modelo de Whisper

Partes, en orden: directo, cierres, partidos, anadido, antes, pausas, revision, mano, vista, exportar, shorts.
`directo` deja el proyecto listo para revisar, `revision` lo deja ajustado a mano y `exportar`, con esos cortes
aplicados. `cierres`, `partidos` (cada micro en dos archivos), `anadido` (un micro sin voz y otro que llega después) y
`antes` (el que llega después empezó a grabar antes) hacen su propio proyecto. Las demás parten de una copia de uno de
los tres, así que al corregir solo se repite la parte que falla. Si falta la copia, se prepara antes. Las copias no se
enteran de que el código cambió: para eso está `--fresh`.

`--media`, `--logs` y `--work` eligen la carpeta de los medios, la de los registros y la de los proyectos. Por
defecto van a la carpeta temporal del sistema, nunca al repositorio. En los registros queda, por cada vez que se
abre la app, qué se comprobó, cuánto tardó cada paso, qué trabajo se ejecutó de verdad y qué se pidió a la IA.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import functools
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch
from urllib.parse import unquote, urlparse

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

FPS = 25  # El de los medios inventados.
SYNC = 0.010  # s. Desfase admitido por el contrato de sincronía.
TOUCH = 0.030  # s. Menos de un fotograma. Es el redondeo entre el sonido medido y el tiempo del corte.
WORD_START = 0.30  # s. Whisper y MMS sitúan el arranque de una frase con ese margen, más o menos.
WORD_END = 0.60  # s. El final es menos fiable: MMS estira la última palabra sobre el silencio.
WORD_LONG = 1.5  # s. Ninguna palabra dura tanto. Una más larga se ha estirado sobre un silencio.
MARGIN = 1.6  # fotogramas. Dos redondeos de medio fotograma y los 10 ms de la sincronía.
HEAR = 8000  # Hz. Basta para comparar dos sonidos.
LATE = 0.020  # s. Desfase admitido entre lo que suena y lo que se grabó.
ALIKE = 0.98  # Un micro contra sí mismo da 1,00. Con un poco del otro o de una cámara, menos.
QUICK = 0.3  # s. Más que eso ya no es «al instante».
SEEN = 3.0  # s. Por menos, al director no le compensan los dos cambios de cámara del ritmo de fábrica.
CENTERED = 0.025  # s. Al cortar por fotogramas cada tramo se va hasta uno, a un lado o al otro. La media no se va.
PICTURE = 0.10  # s. Dos fotogramas y medio entre una imagen y el instante que le toca.
MOVING = 0.25  # s. En marcha, el monitor puede ir además un poco por detrás del sonido.
MODEL = "small"  # El menor de los modelos de Whisper que la app ya tiene descargados.

# Lo que cuesta de verdad. Se anota cada ejecución para saber si algo se repite.
WORK = {"medios": ("extraer_pista",), "voice_sync": ("align_episode",), "voice_focus": ("analyze",),
        "core": ("transcribe", "align_transcription"),
        "prosodia": ("extract_arousal", "extract_word_intensity"), "laughter": ("detect",),
        "pause_analysis": ("measure",), "camera_people": ("deduce",)}


# ---------------------------------------------------------------- lectura ----
def leer(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def anotar(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def palabras(text):
    plain = unicodedata.normalize("NFD", text.lower())
    return re.findall(r"[a-z0-9ñ]+", "".join(c for c in plain if unicodedata.category(c) != "Mn"))


def parecido(one, two):
    return difflib.SequenceMatcher(None, palabras(one), palabras(two), autojunk=False).ratio()


def pisan(a, b, x, y, holgura=0.0):
    """Segundos que comparten dos rangos, sin contar la holgura."""
    return max(0.0, min(b, y) - max(a, x) - holgura)


class Clip(NamedTuple):
    start: int
    end: int
    first: int  # Entrada en el archivo.
    out: int
    on: bool
    path: str
    total: int  # Lo que dice durar el clip.
    media: int  # Lo que dice durar el archivo.


def leer_xml(path):
    """[{nombre, duracion, video, audio}] de un XML de Premiere. Cada pista es una lista de Clip, en fotogramas."""
    root, files = ET.parse(path).getroot(), {}
    for item in root.iter("file"):
        if item.findtext("pathurl"):
            files[item.get("id")] = unquote(urlparse(item.findtext("pathurl")).path), int(item.findtext("duration"))

    def clip(node):
        name, length = files[node.find("file").get("id")]
        start, end, first, out, total = (int(node.findtext(k)) for k in ("start", "end", "in", "out", "duration"))
        return Clip(start, end, first, out, node.findtext("enabled") == "TRUE", name, total, length)

    def tracks(sequence, kind):
        return [[clip(c) for c in track.iter("clipitem")] for track in sequence.findall(f"media/{kind}/track")]

    return [{"nombre": s.findtext("name"), "duracion": int(s.findtext("duration")),
             "video": tracks(s, "video"), "audio": tracks(s, "audio")} for s in root.iter("sequence")]


# ---------------------------------------------------------------- lo que se oye y se ve ----
def sonido(source, *args):
    """Un sonido como números, a 8 kHz y en mono.

    `source` es un archivo y `args` dice qué se toma de él, o son las muestras y `args` dice cómo vienen."""
    given = isinstance(source, bytes)
    inside = [*args, "-i", "-"] if given else ["-nostdin", "-i", str(source), *args]
    data = subprocess.run(["ffmpeg", "-v", "error", *inside, "-ac", "1", "-ar", str(HEAR), "-f", "s16le", "-"],
                          input=source if given else None, capture_output=True).stdout
    return np.frombuffer(data[:len(data) // 2 * 2], "<i2").astype(float)


def desfase(got, wanted):
    """(segundos que llega tarde un sonido, parecido de 0 a 1). (None, 0) si no se oye nada."""
    n = min(len(got), len(wanted))
    if n < HEAR / 2:
        return None, 0.0
    got, wanted = got[:n] - got[:n].mean(), wanted[:n] - wanted[:n].mean()
    if got.std() < 1 or wanted.std() < 1:
        return None, 0.0
    found = np.fft.irfft(np.fft.rfft(got, 2 * n) * np.conj(np.fft.rfft(wanted, 2 * n)))
    k = int(np.argmax(found))
    return (k - 2 * n if k > n else k) / HEAR, float(found[k] / math.sqrt((got ** 2).sum() * (wanted ** 2).sum()))


def recorta(sound, pieces):
    """El sonido de un micro con solo los tramos que se conservan, uno tras otro."""
    return np.concatenate([sound[round(p["source_ini"] * HEAR):round(p["source_fin"] * HEAR)] for p in pieces])


def limpia(image):
    """Una imagen en gris y pequeña, sin su brillo ni su contraste, que cambian un poco al recodificar."""
    image = np.asarray(image, float)
    return (image - image.mean()) / (image.std() or 1)


def cuadros(path, t, reach=0.0):
    """[(segundos de diferencia, imagen)] de un vídeo, desde `reach` segundos antes de `t` hasta otros tantos después."""
    first, last = max(0, math.floor((t - reach) * FPS + 1e-6)), math.floor((t + reach) * FPS + 1e-6)
    data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{max(0.0, (first - 0.5) / FPS):.3f}", "-i", str(path),
                           "-frames:v", str(last - first + 1), "-fps_mode", "passthrough",  # Sin esto repite el primero.
                           "-vf", "scale=80:45:flags=area", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          capture_output=True).stdout
    rows = np.frombuffer(data[:len(data) // 3600 * 3600], np.uint8).reshape(-1, 45, 80)
    return [((first + n) / FPS - t, limpia(row)) for n, row in enumerate(rows)]


def procesos(columna, valor):
    """Procesos cuyo padre o grupo es `valor`, sin el `ps` que lo pregunta ni el vigilante de Python, que se va solo."""
    rows = subprocess.run(["/bin/ps", "-axo", f"pid=,{columna}=,command="], capture_output=True, text=True).stdout
    found = []
    for row in rows.splitlines():
        pid, other, command = row.split(None, 2)
        ours = re.search(r"^/bin/ps -axo|multiprocessing\.resource_tracker", command)
        if int(other) == valor and int(pid) != valor and not ours:
            found.append(f"{pid} {command[:140]}")
    return found


# ---------------------------------------------------------------- sesión ----
class Sesion:
    """Una vez que se abre la app, desde el arranque hasta el cierre."""

    def __init__(self, name, order):
        self.name, self.order = name, order
        self.full, self.truth = order["full"], leer(order["truth"])
        self.logs, self.work = Path(order["logs"]), Path(order["work"])
        self.folder = Path(order["project"])
        self.state = order["state"]  # Lo que una sesión deja dicho a la siguiente de su misma parte.
        self.checks, self.failures, self.times, self.notes, self.errors = 0, [], [], [], []
        self.dialogs, self.answers, self.forbidden, self.loose = [], {}, [], []
        self.slow = {}  # {trabajo: segundos} que tarda de más, para poder cerrar la app mientras lo hace.
        self.app = self.w = self.ed = self.fake = None
        self.jobs = self.logs / f"{order['part']}-trabajo.jsonl"
        self._stack = contextlib.ExitStack()
        self._threads = set(threading.enumerate())

    # ---- comprobar ----
    def comprueba(self, fine, what, wanted="", got=""):
        """Anota el fallo y sigue, para ver de una vez todo lo que falla."""
        self.checks += 1
        if not fine:
            text = f"{what}: esperaba {wanted} y salió {got}" if wanted != "" or got != "" else what
            self.failures.append(text)
            print("FALLO ·", text, flush=True)
        return bool(fine)

    def igual(self, got, wanted, what):
        return self.comprueba(got == wanted, what, repr(wanted), repr(got))

    def cerca(self, got, wanted, margin, what):
        fine = got is not None and abs(got - wanted) <= margin
        return self.comprueba(fine, what, f"{wanted:.3f} ± {margin:.3f}", got if got is None else f"{got:.3f}")

    def exige(self, fine, what):
        """Sin esto no se puede seguir con la parte."""
        self.checks += 1
        if not fine:
            raise AssertionError(what)
        return fine

    def nota(self, text):
        self.notes.append(text)
        print("NOTA ·", text, flush=True)

    @contextlib.contextmanager
    def paso(self, name):
        start = time.monotonic()
        try:
            yield
        finally:
            self.tiempo(name, time.monotonic() - start)

    def tiempo(self, name, seconds):
        self.times.append([name, round(seconds, 2)])
        print(f"{seconds:8.1f} s · {name}", flush=True)

    # ---- la app ----
    def abrir(self):
        import app_paths

        state = Path(self.order["state_dir"])
        state.mkdir(parents=True, exist_ok=True)
        app_paths.STATE_DIR, app_paths.LOGS_DIR = state, self.logs / "app"
        import hardware

        hardware._CONFIG = state / "config.json"
        if not hardware._CONFIG.exists():
            anotar(hardware._CONFIG, {"whisper_model": self.order["model"], "export_format": "h264-elegido"})
        self._cerrojo()
        self._vigilar()
        self._ventanas()
        from tools import fake_ai

        self.fake = self._stack.enter_context(fake_ai.install(self.truth))
        self._hilos()
        from app import App

        self.app = App()
        self.app.report_callback_exception = self._excepcion
        self.w, self.ed = self.app.automatico, self.app.automatico.editor
        self.app.update()

    def _excepcion(self, *args):
        text = "".join(traceback.format_exception(*args))
        self.errors.append(text)
        print(text, flush=True)

    def _hilos(self):
        """Lo que falla en un hilo no llega a Tk ni detiene la app, pero también es un fallo."""
        def thread(args):
            self.loose.append(f"Excepción en el hilo «{args.thread and args.thread.name}»\n"
                              + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
            print(self.loose[-1], flush=True)

        def lost(args):
            self.loose.append(f"Excepción que nadie recogió en {args.object!r}\n"
                              + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
            print(self.loose[-1], flush=True)

        threading.excepthook, sys.unraisablehook = thread, lost

    def _cerrojo(self):
        """Ninguna orden de las cuentas llega a lanzarse, ni aunque la IA simulada deje un hueco.

        `fake.launches` apunta además a quien solo busca el programa, aunque alguien recoja el error."""
        def audit(event, args):
            if event == "subprocess.Popen":
                argv = args[1] if isinstance(args[1], (list, tuple)) else [args[0]]
                if argv and Path(os.fsdecode(argv[0])).name.split(".")[0].lower() in ("claude", "codex"):
                    self.forbidden.append(str(argv)[:300])
                    raise PermissionError("Este ensayo no puede usar Claude ni Codex.")

        sys.addaudithook(audit)

    def _vigilar(self):
        """Anota cada trabajo costoso que se ejecuta, con su pista. No lo cambia."""
        import importlib

        def watch(module, name):
            real = getattr(module, name)

            @functools.wraps(real)
            def run(*args, **kwargs):
                paths = [a for a in (*args, *kwargs.values()) if isinstance(a, (str, Path))]
                subject = next((m[1] for p in paths if (m := re.search(r"tracks/([^/]+)/", str(p)))), "")
                row = {"sesion": self.name, "trabajo": f"{module.__name__}.{name}", "pista": subject}
                start = time.monotonic()
                self._anota({**row, "estado": "empieza"})
                time.sleep(self.slow.get(row["trabajo"], 0))
                try:
                    result = real(*args, **kwargs)
                except BaseException as error:
                    self._anota({**row, "estado": "parado", "error": type(error).__name__})
                    raise
                self._anota({**row, "estado": "hecho", "segundos": round(time.monotonic() - start, 2)})
                return result

            setattr(module, name, run)

        for module, names in WORK.items():
            for name in names:
                watch(importlib.import_module(module), name)

    def _anota(self, row):
        with self.jobs.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"t": round(time.time(), 2), **row}, ensure_ascii=False) + "\n")

    def trabajo(self, session=None, state="hecho"):
        """[(trabajo, pista)] que se ejecutó de verdad en una sesión de esta parte."""
        if not self.jobs.is_file():
            return []
        rows = [json.loads(line) for line in self.jobs.read_text(encoding="utf-8").splitlines()]
        return [(r["trabajo"], r["pista"]) for r in rows if r["sesion"] == (session or self.name) and r["estado"] == state]

    def antes(self):
        """{(trabajo, pista)} que ya terminaron las sesiones anteriores de esta parte."""
        rows = [json.loads(line) for line in self.jobs.read_text(encoding="utf-8").splitlines()]
        return {(r["trabajo"], r["pista"]) for r in rows if r["sesion"] != self.name and r["estado"] == "hecho"}

    def sin_repetir(self, when):
        self.igual(sorted(self.antes() & set(self.trabajo(state="empieza"))), [], f"Trabajo repetido {when}")

    def _ventanas(self):
        """Los diálogos se contestan aquí. Uno que nadie esperaba es un fallo."""
        from tkinter import filedialog, messagebox

        import project_ui

        def fake(name, default):
            def ask(*args, **kwargs):
                text = " · ".join(str(v) for v in (*args, kwargs.get("title", "")) if v)
                self.dialogs.append((name, text))
                if self.answers.get(name):
                    return self.answers[name].pop(0)
                self.failures.append(f"Diálogo inesperado: {name} · {text[:300]}")
                return default

            return ask

        for name, default in (("askopenfilenames", ()), ("askopenfilename", ""), ("askdirectory", ""),
                              ("asksaveasfilename", "")):
            self._stack.enter_context(patch.object(filedialog, name, fake(name, default)))
        for name, default in (("askyesno", False), ("askyesnocancel", None), ("askokcancel", False),
                              ("askquestion", "no"), ("askretrycancel", False), ("showerror", "ok"),
                              ("showwarning", "ok"), ("showinfo", "ok")):
            self._stack.enter_context(patch.object(messagebox, name, fake(name, default)))

        def question(dialog):
            self.dialogs.append(("pregunta", dialog.title()))
            self.failures.append(f"Pregunta inesperada: {dialog.title()} · {self.textos(dialog)}"[:300])
            dialog.destroy()

        self.pregunta = project_ui.Question.ask  # La de verdad, para la parte que la contesta con sus botones.
        self._stack.enter_context(patch.object(project_ui.Question, "ask", question))

    def responde(self, name, value):
        self.answers.setdefault(name, []).append(value)

    # ---- mover Tk ----
    def gira(self, seconds=0.0):
        end = time.monotonic() + seconds
        while True:
            self.app.update()
            if self.errors:
                raise AssertionError("La app lanzó una excepción.\n" + self.errors[0])
            if time.monotonic() >= end:
                return
            time.sleep(0.01)

    def hasta(self, condition, seconds, what, each=None):
        """Mueve la app hasta que se cumpla la condición."""
        end = time.monotonic() + seconds
        while True:
            self.gira()
            if each:
                each()
            value = condition()
            if value:
                return value
            if time.monotonic() > end:
                raise AssertionError(f"Esperaba {what} y no llegó en {seconds:.0f} s. Registro:\n"
                                     + self.w.log.get("end-14l", "end").strip())
            time.sleep(0.01)

    def libre(self):
        w = self.w
        return not (w.sources.loading or w.projects.pending or w.processing or w.codex.busy
                    or (w.worker and w.worker.is_alive()))

    def listo(self, condition=lambda: True, seconds=60, what="que terminara el trabajo"):
        return self.hasta(lambda: self.libre() and condition(), seconds, what)

    def oculto(self, control):
        """Por qué una persona no podría ver entero un control, o vacío. En una página que se desplaza, va hasta él."""
        import tkinter as tk

        if not control.winfo_viewable():
            return "no está en pantalla"
        page = child = control
        while page.master is not None and not isinstance(page, (tk.Tk, tk.Toplevel)):
            child, page = page, page.master
            if isinstance(page, tk.Canvas) and page.yview() != (0.0, 1.0):
                top, high = control.winfo_rooty() - page.winfo_rooty(), page.winfo_height()
                if top < 0 or top + control.winfo_height() > high:
                    page.yview_moveto((control.winfo_rooty() - child.winfo_rooty() - high / 3) / max(1, child.winfo_height()))
                    self.gira(0.05)
            if isinstance(page, (tk.Canvas, tk.Tk, tk.Toplevel)):
                for at, size in (("rootx", "width"), ("rooty", "height")):
                    a, b = (getattr(control, f"winfo_{k}")() for k in (at, size))
                    x, y = (getattr(page, f"winfo_{k}")() for k in (at, size))
                    if a < x - 1 or a + b > x + y + 1:
                        return f"no cabe en su ventana ({a}–{a + b} de {x}–{x + y})"
        return ""

    def pulsa(self, control):
        """Un botón, solo si una persona podría pulsarlo: se ve entero y no está apagado."""
        hidden = self.oculto(control)
        self.exige(not hidden, f"El botón «{control.cget('text')}» {hidden}.")
        self.exige(str(control.cget("state")) != "disabled", f"El botón «{control.cget('text')}» no se puede pulsar.")
        control.invoke()

    def ofrece(self, name):
        """La franja enseña de verdad ese botón. Puede tardar un momento en colocarse."""
        action, end = self.w.flow.strip.actions[name], time.monotonic() + 2
        while (hidden := self.oculto(action)) and time.monotonic() < end:
            self.gira(0.05)
        return not hidden

    def franja(self):
        """Lo que se lee en la franja, o vacío si no se ve."""
        self.gira(0.3)
        label = self.w.flow.strip.text
        return "" if self.oculto(label) else str(label.cget("text"))

    def comando(self, key):
        """Un atajo de teclado con ⌘ sobre el timeline."""
        self.ed.tl.focus_force()
        self.gira(0.05)
        self.ed.tl.event_generate("<KeyPress>", keysym=key, state=8)
        self.gira(0.15)

    def textos(self, parent):
        """Lo que se lee en una ventana, sin depender de cómo se llamen sus controles."""
        import customtkinter as ctk

        shown = isinstance(parent, (ctk.CTkLabel, ctk.CTkButton)) and parent.winfo_ismapped()
        rows = [str(parent.cget("text"))] if shown else []
        return rows + [text for child in parent.winfo_children() for text in self.textos(child)]

    def boton(self, parent, text):
        """El botón visible de una ventana con ese texto."""
        import customtkinter as ctk

        for child in parent.winfo_children():
            if isinstance(child, ctk.CTkButton) and child.winfo_ismapped() and child.cget("text") == text:
                return child
            if found := self.boton(child, text):
                return found
        return None

    def arrastra(self, x0, x1, y, steps=8):
        """El gesto real del ratón sobre el timeline."""
        tl = self.ed.tl
        x0, x1, y = round(x0), round(x1), round(y)
        tl.event_generate("<Motion>", x=x0, y=y)
        self.gira(0.03)
        tl.event_generate("<ButtonPress-1>", x=x0, y=y)
        for i in range(1, steps + 1):
            self.gira(0.01)
            tl.event_generate("<B1-Motion>", x=round(x0 + (x1 - x0) * i / steps), y=y, state=0x100)
        self.gira(0.03)
        tl.event_generate("<ButtonRelease-1>", x=x1, y=y, state=0x100)
        self.gira(0.15)

    def carril(self, name):
        """(arriba, alto) de un carril del timeline."""
        from editor_medios import RULER_H

        y = RULER_H + self.ed._marks_height
        for row in self.ed._carriles():
            if row["nombre"] == name:
                return y, int(row["alto"])
            y += int(row["alto"])
        raise AssertionError(f"Esperaba el carril «{name}» y solo hay {[r['nombre'] for r in self.ed._carriles()]}.")

    def encuadra(self, a, b):
        self.ed.zoom_a(a, b, 0.05)
        self.gira(0.1)
        return self.ed._tl_geo()

    # ---- proyecto ----
    def caso(self, name):
        """Esta parte usa otros archivos: los de un caso de `episode_media.cases`."""
        self.truth = leer(Path(self.order["cases"]) / name / "verdad.json")
        return [row["ruta"] for row in self.truth["archivos"]]

    def abrir_proyecto(self):
        from project_store import NAME

        self.abrir()
        self.w.projects.open(self.folder / NAME)
        self.listo(lambda: self.w.info and self.w.projects.current, 90, "el proyecto abierto")

    def abrir_listo(self):
        with self.paso("abrir la app y el proyecto"):
            self.abrir_proyecto()
            self.listo(lambda: self.w.codex.ready() and self.w.trims is not None, 90, "la transcripción abierta")
            self.gira(0.3)

    @property
    def sequence(self):
        from project_store import Project

        store = Project(self.folder)
        return store.folder(store.load()["active"])

    @property
    def trims_file(self):
        return self.sequence / "editorial" / "views" / "trims.json"

    def cortes(self):
        """Los cortes aplicados, leídos del disco."""
        return (leer(self.trims_file) or {}).get("cuts", [])

    def sin_aplicar(self, when):
        """La IA y la app no escriben los cortes. Solo lo hace la persona al aplicar."""
        self.comprueba(not self.trims_file.exists(), f"trims.json {when}", "que no exista", self.cortes())

    def archivos(self):
        """{nombre: datos de verdad.json}"""
        return {Path(row["ruta"]).name: row for row in self.truth["archivos"]}

    def micro(self, tid):
        """Voz de verdad.json que se grabó en una pista transcrita."""
        track = self.w.layers.store.master["tracks"][tid]
        sound = self.w.info["pistas"][track["stream_index"]]
        return self.archivos()[Path(sound.get("source_path") or "").name]["voz"]

    def sonidos(self):
        """{voz: lo que grabó su micro}"""
        if not hasattr(self, "_sounds"):
            self._sounds = {row["voz"]: sonido(row["ruta"]) for row in self.truth["archivos"] if row["tipo"] == "micro"}
        return self._sounds

    # ---- cierre ----
    def limpio(self):
        """Nada llegó a las cuentas de verdad ni falló sin que se viera en la ventana."""
        if self.fake:
            anotar(self.logs / f"{self.order['part']}-{self.name}-ia.json", self.fake.calls)
            self.igual(self.fake.launches, [], "Intentos de buscar los programas de Claude o Codex")
            self.igual(self.fake.unreadable, [], "Peticiones a la IA que no se entienden")
        self.igual(self.forbidden, [], "Intentos de usar Claude o Codex de verdad")
        self.igual(self.loose, [], "Excepciones fuera de la ventana")

    def matar(self):
        """El proceso desaparece de golpe, como al forzar la salida: la app no puede avisar ni guardar nada."""
        self.limpio()
        guardar(self, matada=True)
        os.kill(os.getpid(), signal.SIGKILL)

    def cerrar(self, *, working=False):
        """Cierra como el botón rojo de la ventana y mira qué queda vivo."""
        app, self.app = self.app, None
        with self.paso("cerrar la app"):
            app._cerrar()

        def left():
            # Lo que no es «daemon» impide que el proceso termine. Un trabajo a medias muere con él.
            threads = [t.name for t in set(threading.enumerate()) - self._threads if not t.daemon]
            if not working:
                threads += [t.name for t in threading.enumerate() if t.name in (
                    "editorial-pipeline", "audio-clock", "audio-program", "flow-account", "shorts-modelos")]
            return threads, procesos("ppid", os.getpid())

        end = time.monotonic() + 4
        threads, children = left()
        while (threads or children) and time.monotonic() < end:
            time.sleep(0.1)
            threads, children = left()
        self.igual(threads, [], "Hilos propios tras cerrar la app")
        if not working:
            self.igual(children, [], "Procesos propios tras cerrar la app")
        self.limpio()
        for name, rows in self.answers.items():
            self.comprueba(not rows, f"La app no llegó a preguntar ({name})", "una pregunta", "ninguna")


# ---------------------------------------------------------------- directo ----
def directo(s):
    """1, 2 y 3. Todos los archivos a la vez, un botón y nada más hasta «Listo para revisar»."""
    files = [row["ruta"] for row in s.truth["archivos"]]
    random.Random(4).shuffle(files)
    with s.paso("abrir la app"):
        s.abrir()
    w = s.w
    s.comprueba(w.projects.current is None and not w.info, "La app empieza sin proyecto ni medios")
    s.responde("askopenfilenames", tuple(files))
    s.responde("askdirectory", str(s.folder))
    s.pulsa(w.prepare_button)
    with espera(s) as look:
        preparar(s, contestar=True, mira=look)
    s.igual([name for name, _ in s.dialogs], ["askopenfilenames", "askdirectory"], "Diálogos desde el botón hasta el final")
    s.igual(w.inspector.active, "Revisar", "Pestaña del panel al terminar")

    asked = s.state.get("preguntas", 0)
    if s.full:  # Con el modelo menor puede dudar, y entonces pregunta una vez.
        s.comprueba(asked <= 1, "Preguntas de cámaras con los medios largos", "una como mucho", asked)
    else:
        s.igual(asked, 1, "Preguntas de cámaras con los medios cortos")
    text = s.franja()
    s.comprueba(text.startswith("Listo para revisar"), "La franja al terminar", "«Listo para revisar…»", f"«{text}»")
    s.comprueba("Aún no se ha cortado nada" in text, "La franja dice que falta aplicar", "«Aún no se ha cortado nada»", f"«{text}»")
    s.comprueba(s.ofrece("review"), "La franja ofrece el botón para revisar")
    doc = leer(s.folder / "AI" / "flujo.json") or {}
    states = {step: row["state"] for step, row in doc.get("steps", {}).items()}
    s.comprueba(states and set(states.values()) <= {"done", "skipped"}, "Pasos de flujo.json", "todos hechos", states)
    s.comprueba(doc.get("finished_at"), "flujo.json guarda cuándo terminó")

    importacion(s)
    audio_de_camara(s)
    transcripcion(s)
    camaras(s)
    s.comprueba(w.codex.review.pending and w.codex.review.report, "Hay un borrador de la IA pendiente de revisar")
    s.sin_aplicar("antes de que nadie aplique")
    kinds = [c["kind"] for c in s.fake.calls]
    s.comprueba("podcast" in kinds and "continuity" in kinds, "Consultas a la IA", "podcast y continuity", kinds)
    said = next(c["answer"] for c in s.fake.calls if c["kind"] == "podcast")
    s.igual(w.codex.review.current["result"]["pauses"], said["pauses"], "Decisiones de la IA sobre las pausas, en el borrador")
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


@contextlib.contextmanager
def espera(s):
    """Lo que se lee mientras se prepara: qué hace, con el nombre del micro, y un solo avance con su «Cancelar»."""
    w, said, twice = s.w, set(), set()
    strip, refresh = w.flow.strip, w.flow.strip.refresh

    def told():  # Un trabajo corto puede pasar entre dos miradas a la pantalla.
        refresh()
        if w.flow.running:
            said.add(w.flow.message()[0].partition(" · ")[0])

    def look():
        if w.flow.running:
            twice.update(name for name, control in (("título", w.pipeline_title), ("porcentaje", w.activity.percent),
                                                    ("Cancelar", w.activity.cancel))
                         if control.winfo_ismapped() and control.cget("text"))

    strip.refresh = told
    try:
        yield look
    finally:
        strip.refresh = refresh
    wanted = {f"{does} Micro {who}" for who in "AB" for does in (
        "Preparando el sonido de", "Transcribiendo", "Ajustando las palabras de", "Midiendo la intensidad de", "Buscando risas en")}
    s.igual(sorted(wanted - said), [], "Lo que la franja no llegó a contar")
    s.igual([text for text in said if re.search(r"Whisper|MMS|Arousal|Risa", text)], [], "Nombres internos en la franja")
    s.igual(sorted(twice), [], "Lo que la cabecera repite mientras se ve la franja")
    s.comprueba(w.pipeline_title.winfo_ismapped() and w.pipeline_title.cget("text"), "El título de la cabecera vuelve al terminar")


def preparar(s, *, contestar=False, hasta=None, limite=None, mira=None):
    """Sigue «Preparar episodio» hasta el final, contestando la pregunta de las cámaras si sale."""
    w, seen, start = s.w, {"step": None, "at": time.monotonic()}, time.monotonic()

    def follow():
        step = w.flow.state["step"] if w.flow.running else None
        if step != seen["step"]:
            now = time.monotonic()
            if seen["step"]:
                s.tiempo(f"paso «{seen['step']}»", now - seen["at"])
            seen.update(step=step, at=now)
        if mira:
            mira()

    def ended():
        if hasta and hasta():
            return True
        doc = w.flow.doc
        if not w.flow.running and doc and doc["error"]:
            raise AssertionError(f"«Preparar episodio» se paró en {doc['error']['step']}: {doc['error']['message']}\n"
                                 + w.log.get("end-14l", "end").strip())
        return doc and not w.flow.running and doc["finished_at"]

    s.hasta(ended, limite or (2400 if s.full else 600), "«Listo para revisar»", follow)
    s.tiempo("«Preparar episodio» entero", time.monotonic() - start)
    if contestar:
        s.gira(0.5)
        if w.flow.window:
            contestar_camaras(s)


def contestar_camaras(s):
    """Marca en la ventana quién sale en cada cámara, como lo haría quien estuvo en la grabación."""
    w = s.w
    s.state["preguntas"] = s.state.get("preguntas", 0) + 1
    window = w.flow.window
    s.igual(len(window.marks), 2, "Cámaras en la pregunta")
    right = [window.answer == reparto(s)] if s.full else [not any(window.answer), window.answer == reparto(s)]
    s.comprueba(any(right), "Lo que propone la pregunta de las cámaras",
                reparto(s) if s.full else f"nada, o {reparto(s)}", window.answer)
    s.nota("La pregunta de las cámaras propone " + json.dumps(window.answer))
    for i, marks in enumerate(window.marks):
        for voice, mark in marks.items():
            if bool(mark.get()) != (voice in reparto(s)[i]):
                mark.toggle()
    s.pulsa(window.accept_button)
    s.gira(0.3)
    s.comprueba(w.flow.window is None and not w.flow.doc["question"], "La pregunta de las cámaras queda contestada")


def reparto(s):
    """[[voz de la app]…] que de verdad salen en cada cámara de la secuencia."""
    voices = {s.micro(row["id"].partition("-")[0]): row["id"] for row in s.w.angles.voices}
    return [[voices[s.archivos()[Path(camera["parts"][0]["path"]).name]["voz"]]] for camera in s.w.info["videos"]]


def importacion(s):
    """2. Partes unidas, clip ajeno fuera, desfases y micros en su sitio."""
    import media_sequence as seq

    w, truth = s.w, s.archivos()
    stranger = next(name for name, row in truth.items() if row["tipo"] == "ajeno")
    s.igual([Path(o["path"]).name for o in w.flow.outsiders], [stranger], "Archivos apartados")
    s.comprueba(all(o["reason"] for o in w.flow.outsiders), "El archivo apartado dice por qué")
    s.comprueba(s.ofrece("outsiders"), "La franja ofrece ver lo apartado")
    s.igual(w.flow.strip.actions["outsiders"].cget("text"), "1 archivo apartado", "Botón de lo apartado")
    rows = seq.tracks(w.info)
    names = {Path(row["path"]).name for row in rows}
    s.igual(names, set(truth) - {stranger}, "Archivos de la secuencia")

    def parts(voice_or_camera):
        return [n for n, r in sorted(truth.items(), key=lambda f: f[1].get("parte") or 0) if r.get("camara") == voice_or_camera]

    got = [[Path(p["path"]).name for p in camera["parts"]] for camera in w.info["videos"]]
    s.igual(sorted(got), sorted([parts(1), parts(2)]), "Partes de cada cámara")
    colocados(s)


def colocados(s, desde=0.0, nuevo=""):
    """2. Cada archivo del timeline está en su segundo, también si se grabó en trozos o empezó tarde.

    `desde` es dónde empieza el episodio mientras falta el micro que empezó antes. Cuando llega ese, `nuevo`, los demás
    se mueven milisegundos enteros, así que no cae justo en 0."""
    import media_sequence as seq

    truth, worst = s.archivos(), 0.0
    for row in {row["path"]: row for row in seq.tracks(s.w.info)}.values():
        name = Path(row["path"]).name
        offset, scale = (float(v) for v in seq.timing(row))
        real = truth[name]
        begins = real["offset"] - desde
        if real["tipo"] == "micro" and not begins and name != nuevo:
            s.igual((offset, scale), (0.0, 1.0), f"Desfase y escala de {name}")
            continue
        for local in (0.0, real["duracion"]):
            wanted = begins + local * real["escala"]
            worst = max(worst, abs(offset + local * scale - wanted))
            s.cerca(offset + local * scale, wanted, SYNC, f"Tiempo del segundo {local:.1f} de {name}")
    s.nota(f"Desfase mayor de lo que hubo que colocar: {worst * 1000:.1f} ms")


def audio_de_camara(s):
    """3. El sonido de las cámaras no llega a la transcripción ni a lo que se oye."""
    w = s.w
    micros = sorted(name for name, row in s.archivos().items() if row["tipo"] == "micro")
    heard = sorted(Path(p.get("source_path") or "").name for p in w.info["pistas"])
    s.igual(heard, micros, "Pistas que se oyen")
    s.igual(len(s.ed._activas()), len(micros), "Pistas activas al reproducir")
    master = leer(next((s.sequence / "editorial").glob("*.editorial.master.json")))
    used = sorted(Path(w.info["pistas"][t["stream_index"]].get("source_path") or "").name for t in master["tracks"].values())
    s.igual(used, micros, "Archivos transcritos")


def transcripcion(s):
    """Cada frase inventada está en su micro y en su sitio, y no hay nada más. Los textos admiten errores de Whisper."""
    found, late = 0, []
    for phrase in s.truth["frases"]:
        words = frase(s, phrase)
        text = " ".join(w["text"] for w in words)
        if parecido(text, phrase["texto"]) >= 0.6:
            found += 1
            start, end = words[0]["t_ini"] - phrase["ini"], max(w["t_fin"] for w in words) - phrase["fin"]
            if abs(start) > WORD_START or abs(end) > WORD_END:
                late.append((phrase["id"], round(start, 2), round(end, 2)))
    total = len(s.truth["frases"])
    s.comprueba(found >= 0.8 * total, "Frases reconocidas en su micro", f"al menos {math.ceil(0.8 * total)} de {total}", found)
    s.comprueba(len(late) <= 0.15 * total, "Frases fuera de su sitio "
                f"(± {WORD_START} s al empezar y {WORD_END} s al terminar)", "como mucho un 15 %", late)
    s.nota(f"Frases reconocidas: {found} de {total}. Fuera de sitio: {late or 'ninguna'}")
    for tid, track in s.w.voices.master["tracks"].items():
        voice, words = s.micro(tid), track["words"]
        for what, rows in (
                (f"que duran más de {WORD_LONG} s", [w for w in words if w["t_fin"] - w["t_ini"] > WORD_LONG]),
                ("que empiezan antes que la anterior", [y for x, y in zip(words, words[1:]) if y["t_ini"] < x["t_ini"]]),
                ("mientras su dueño calla", [w for w in words if not habla(s, voice, w["t_ini"], w["t_fin"])])):
            s.igual([f"«{w['text']}» {w['t_ini']:.2f}–{w['t_fin']:.2f}" for w in rows], [],
                    f"Palabras del micro {voice} {what}")


def habla(s, voice, a, b):
    """Esa persona habla o se ríe cerca de un rato."""
    rows = [r for r in (*s.truth["frases"], *s.truth["risas"]) if r["voz"] == voice]
    return any(pisan(a, b, r["ini"] - 0.35, r["fin"] + WORD_END) for r in rows)


def frase(s, phrase):
    """Palabras transcritas en el micro de quien habla mientras suena una frase."""
    words = [w for t, track in s.w.voices.master["tracks"].items() if s.micro(t) == phrase["voz"] for w in track["words"]]
    return sorted((w for w in words if phrase["ini"] - 0.35 <= w["t_ini"] < phrase["fin"] - 0.02), key=lambda w: w["t_ini"])


def camaras(s):
    """El reparto cruzado, y que en antena esté sobre todo quien habla."""
    import angle_director

    angles = s.w.angles
    s.igual([list(row) for row in angles.doc["cameras"]], reparto(s), "Quién sale en cada cámara")
    s.comprueba(angles.doc["active"], "El director de cámaras queda encendido")
    owner = {voice: i for i, row in enumerate(reparto(s)) for voice in row}
    voices = {s.micro(row["id"].partition("-")[0]): row["id"] for row in angles.voices}
    right, total, never = 0.0, 0.0, []
    gone = quitados(s)  # El director solo reparte lo que queda en el programa.
    for phrase in (p for p in s.truth["frases"] if p["tema"] not in gone):
        t, before = phrase["ini"] + 0.5, right  # El corte de cámara llega un poco después de la voz.
        while t < phrase["fin"]:
            if not any(p["voz"] != phrase["voz"] and p["ini"] <= t < p["fin"] for p in s.truth["frases"]):
                total += 0.1
                right += 0.1 * (angles.camera(t) == owner[voices[phrase["voz"]]])
            t += 0.1
        alone = not any(p["voz"] != phrase["voz"] and pisan(p["ini"], p["fin"], phrase["ini"], phrase["fin"])
                        for p in s.truth["frases"])
        if alone and phrase["fin"] - phrase["ini"] > SEEN and right == before:
            row = phrase["id"], phrase["ini"], phrase["fin"]
            # El director no da un plano más corto que `shortest`, y una cámara recién encendida no llega a tenerlo.
            fresh = [c["offset"] for c in s.truth["archivos"] if c["voz"] == phrase["voz"] and c["tipo"] == "camara"
                     and abs(phrase["ini"] - c["offset"]) < angle_director.PACES[angles.doc["pace"]].shortest]
            if fresh:
                shot = next(x for x in angles.track.shots if x.t_ini <= phrase["ini"] + 0.5 < x.t_fin)
                s.nota(f"La frase {row} pasa entera con la otra cámara: la suya empieza a grabar en {fresh[0]:.2f}. "
                       f"Plano de {shot.t_ini:.2f} a {shot.t_fin:.2f}, motivo «{shot.reason}»")
            else:
                never.append(row)
    least = 0.75 if s.full else 0.85  # Lo medido es 81 y 91 %. El resto son planos de quien escucha.
    s.comprueba(right >= least * total, "Tiempo de voz con su cámara en antena", f"al menos el {least:.0%}",
                f"{right / total:.0%}")
    s.igual(never, [], f"Frases de más de {SEEN:.0f} s, sin nadie encima, que pasan enteras con la otra cámara")
    s.nota(f"Quien habla está en antena el {right / total:.0%} del tiempo")


# ---------------------------------------------------------------- cierres ----
def cierre_sincronia(s):
    """4. La app se cierra mientras coloca los micros y las cámaras, antes de que haya nada en el timeline."""
    files = [row["ruta"] for row in s.truth["archivos"]]
    random.Random(9).shuffle(files)
    s.abrir()
    s.slow = {"voice_sync.align_episode": 2}
    s.responde("askopenfilenames", tuple(files))
    s.responde("askdirectory", str(s.folder))
    s.pulsa(s.w.prepare_button)
    preparar(s, hasta=lambda: ("voice_sync.align_episode", "") in s.trabajo(state="empieza"))
    s.gira(0.3)
    s.exige(s.w.sources.loading and not s.w.info, "La sincronía terminó antes de poder cerrar la app a la mitad.")
    s.cerrar(working=True)


def continuar(s, when, step):
    """Abre un proyecto a medias. No trabaja hasta que se pulsa «Continuar», y dice en qué paso se quedó."""
    from project_store import NAME

    s.abrir()
    s.w.projects.open(s.folder / NAME)
    s.listo(lambda: s.w.projects.current and s.w.flow.doc, 90, "el proyecto abierto")
    s.gira(1.0)
    s.igual(s.trabajo(state="empieza"), [], f"Trabajo al reabrir tras cerrar {when}, antes de pulsar «Continuar»")
    s.igual(s.w.flow.state["step"], step, f"Paso que falta tras cerrar {when}")
    s.comprueba(s.ofrece("resume"), f"La franja ofrece «Continuar» tras cerrar {when}")


def cierre_transcripcion(s):
    """4. Al continuar no pide otra vez los archivos. Se cierra cuando un micro ya está transcrito y queda el resto."""
    continuar(s, "durante la sincronía", "import")
    s.comprueba(not s.w.info, "Una importación a medias no deja nada en el timeline")
    s.pulsa(s.w.flow.strip.actions["resume"])
    preparar(s, hasta=lambda: s.trabajo().count(("core.transcribe", "A")) + s.trabajo().count(("core.transcribe", "B")) == 1
             and s.w.processing)
    s.gira(0.4)
    s.exige(s.w.processing, "La transcripción terminó antes de poder cerrar la app a la mitad.")
    s.igual(s.w.flow.state["step"], "transcript", "Paso en el que se cierra la app")
    importacion(s)
    s.cerrar(working=True)


def sin_sesion(s, name, other):
    """Falta la sesión de ese agente. La franja lo dice sin parar nada y con un botón se sigue con el otro."""
    flow, actions = s.w.flow, s.w.flow.strip.actions
    s.hasta(lambda: flow.lacking, 10, f"el aviso de que falta la sesión de {name}")
    text = s.franja()
    s.comprueba(f"{name} no tiene la sesión iniciada: conéctala o usa {other}" in text, "La franja avisa de la sesión al empezar",
                f"«{name} no tiene la sesión iniciada…»", f"«{text}»")
    s.comprueba(flow.running and s.ofrece("connect"), "La franja ofrece «Conectar» sin parar nada")
    s.exige(s.ofrece("use"), f"La franja no ofrece «Usar {other}».")
    s.igual([actions[k].cget("text") for k in ("connect", "use")], ["Conectar", f"Usar {other}"], "Botones de la cuenta")
    s.gira(0.6)  # La cuenta simulada contesta al momento, y otro clic tan seguido cuenta como doble clic.
    s.pulsa(actions["use"])
    text = s.franja()
    s.comprueba(flow.running and f"se envía a {other}" in text, "Al cambiar de agente dice a quién se envía",
                f"«se envía a {other}»", f"«{text}»")


def sin_franja(s):
    """En Ajustes y en Manual no hay franja: mientras se prepara, el avance y «Cancelar» están en la cabecera."""
    w = s.w
    for go, back in ((s.app._abrir_ajustes, s.app._volver_de_ajustes),
                     (lambda: s.app._cambiar_modo("Manual"), lambda: s.app._cambiar_modo("Automático"))):
        for move, there in ((go, True), (back, False)):
            move()
            s.gira(0.3)
            s.igual([bool(c.winfo_ismapped()) for c in (w.pipeline_title, w.activity.cancel)], [there] * 2,
                    f"Título y «Cancelar» en la cabecera {'sin' if there else 'con'} la franja a la vista")


def cierre_pausas(s):
    """4. Al continuar no se repite la sincronía ni el micro ya hecho. Se cierra mientras mide las pausas.

    Falta la sesión de Codex y se elige Claude antes de que haya transcripción: queda para el resto del episodio, también
    si se abre Podcast antes de que se pidan los cortes."""
    continuar(s, "a mitad de la transcripción", "transcript")
    s.slow = {"pause_analysis.measure": 4}
    s.fake.connected = {"claude"}
    s.pulsa(s.w.flow.strip.actions["resume"])
    sin_sesion(s, "Codex", "Claude")
    s.hasta(lambda: s.w.processing and s.w.flow.state["step"] in ("voices", "transcript"), 60, "la transcripción en marcha")
    sin_franja(s)
    preparar(s, hasta=lambda: ("pause_analysis.measure", "") in s.trabajo(state="empieza"))
    s.w.codex.open("Podcast")
    s.gira(0.3)
    s.igual((s.w.codex.agent, s.w.flow.agent), ("claude", "claude"), "Agente al abrir Podcast antes de los cortes")
    s.w.codex.close()
    s.exige(("pause_analysis.measure", "") not in s.trabajo(), "Las pausas se midieron antes de poder cerrar la app a la mitad.")
    s.igual(s.w.flow.state["step"], "pauses", "Paso en el que se cierra la app")
    s.sin_repetir("al continuar la transcripción")
    s.cerrar(working=True)


def cierre_propuesta(s):
    """4. Al continuar solo se miden las pausas. La app se vuelve a cerrar con la IA respondiendo.

    El agente elegido se recuerda. Ahora falta su sesión y se elige el otro con el episodio ya transcrito."""
    continuar(s, "mientras medía las pausas", "pauses")
    w = s.w
    s.igual(w.flow.agent, "claude", "Agente que se recuerda al volver")
    s.fake.delay = 20
    s.fake.connected = {"codex"}
    s.slow = {"pause_analysis.measure": 2}
    s.pulsa(w.flow.strip.actions["resume"])
    sin_sesion(s, "Claude", "Codex")
    preparar(s, hasta=lambda: w.codex.busy and w.flow.state["step"] == "proposal")
    s.igual([(c["agent"], c["kind"]) for c in s.fake.calls], [("codex", "podcast")], "A quién se piden los cortes")
    s.gira(1.5)
    s.exige(w.codex.busy, "La propuesta terminó antes de poder cerrar la app a la mitad.")
    s.igual(s.trabajo(), [("pause_analysis.measure", "")], "Trabajo al continuar en las pausas")
    s.sin_aplicar("con la propuesta a medias")
    s.cerrar(working=True)


def hecho(s):
    """{archivo: momento en que se escribió} de la transcripción y de lo que costó preparar."""
    return {p.name: p.stat().st_mtime_ns for p in (s.sequence / "editorial").rglob("*.json") if ".work" in p.parts
            or p.name.endswith(".editorial.master.json")}


def cierre_fallos(s):
    """4 y 5. Continúa en la propuesta, dos fallos de la IA conservan lo anterior y se reintenta cada uno.

    Mientras mira las cámaras, el proceso muere de golpe."""
    s.abrir_proyecto()
    w = s.w
    s.listo(w.codex.ready, 60, "la transcripción abierta")
    s.gira(1.0)
    before = hecho(s)
    s.comprueba(s.ofrece("resume"), "La franja ofrece «Continuar» tras cerrar a mitad de la propuesta")
    s.igual(len(s.fake.calls), 0, "Consultas a la IA antes de pulsar «Continuar»")

    s.fake.fail("podcast")
    s.pulsa(w.flow.strip.actions["resume"])
    s.hasta(lambda: not w.flow.running, 120, "el fallo de la IA")
    error = w.flow.doc["error"] or {}
    s.igual((error.get("step"), error.get("state")), ("proposal", "failed"), "Estado tras fallar la propuesta")
    s.comprueba(s.ofrece("retry"), "La franja ofrece «Reintentar»")
    text = s.franja()
    s.comprueba("Lo anterior se conserva" in text, "La franja dice que se conserva lo anterior",
                "«Lo anterior se conserva»", f"«{text}»")
    s.comprueba(not w.codex.review.pending, "Un fallo no deja un borrador a medias")
    s.sin_aplicar("tras el fallo de la IA")

    def looking():
        return ("camera_people.deduce", "") in s.trabajo(state="empieza")

    s.fake.fail("continuity")
    s.pulsa(w.flow.strip.actions["retry"])
    s.hasta(lambda: not w.flow.running or looking(), 180, "el final del primer reintento")
    kinds = [c["kind"] for c in s.fake.calls]
    asked = kinds.count("podcast")
    if w.flow.doc["error"]:
        draft = w.codex.review.current or {}
        s.comprueba(draft.get("document"), "Los cortes ya propuestos se conservan si falla la lectura de continuidad")
        s.gira(0.6)  # La IA simulada falla al momento, y otro clic tan seguido cuenta como doble clic.
        s.pulsa(w.flow.strip.actions["retry"])
        preparar(s, hasta=looking)
        s.igual([c["kind"] for c in s.fake.calls].count("podcast"), asked,
                "Veces que se pide la propuesta tras fallar solo la continuidad")
    else:
        s.nota("Un fallo en la lectura de continuidad no detiene el flujo: " + w.flow.message()[0])
    s.comprueba(w.codex.review.pending and w.codex.review.report, "Tras reintentar hay un borrador que revisar")
    s.sin_repetir("al continuar la propuesta")
    after = hecho(s)
    s.igual(sorted(n for n in before if before[n] != after.get(n)), [], "Resultados de la transcripción reescritos")
    s.sin_aplicar("antes de aplicar")
    s.exige(w.flow.running and s.trabajo().count(("camera_people.deduce", "")) == 0,
            "Las cámaras terminaron antes de poder cortar la app a la mitad.")
    s.state.update(antes=after, borrador=w.codex.review.current["id"])
    s.matar()


def cierre_camaras(s):
    """4. Después de morir de golpe, solo falta lo que estaba a medias."""
    s.abrir_proyecto()
    w = s.w
    s.listo(w.codex.ready, 60, "la transcripción abierta")
    s.gira(1.0)
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir tras la salida forzada, antes de pulsar «Continuar»")
    s.comprueba(w.codex.review.pending and w.codex.review.current["id"] == s.state["borrador"],
                "El borrador sobrevive a la salida forzada")
    s.comprueba(s.ofrece("resume"), "La franja ofrece «Continuar» tras la salida forzada")
    s.pulsa(w.flow.strip.actions["resume"])
    preparar(s)
    if w.flow.window:
        contestar_camaras(s)
    s.comprueba(("camera_people.deduce", "") in s.trabajo(), "Las cámaras se miran al continuar")
    s.igual([c["kind"] for c in s.fake.calls], [], "Consultas a la IA al continuar en las cámaras")
    s.sin_repetir("tras la salida forzada")
    after = hecho(s)
    s.igual(sorted(n for n, at in s.state["antes"].items() if at != after.get(n)), [],
            "Resultados reescritos tras la salida forzada")
    text = s.franja()
    s.comprueba(text.startswith("Listo para revisar"), "La franja al terminar", "«Listo para revisar…»", f"«{text}»")
    s.sin_aplicar("al terminar tras la salida forzada")
    importacion(s)
    audio_de_camara(s)
    camaras(s)
    s.cerrar()


# ---------------------------------------------------------------- otros archivos ----
def suelto(s):
    """Con «＋ Importar» y «Procesar pistas» nadie coloca nada. «Preparar episodio» lo sincroniza sin repetir a Whisper."""
    files = [name for name, row in s.archivos().items() if row["tipo"] != "ajeno"]
    s.abrir()
    w = s.w
    s.responde("askopenfilenames", tuple(row["ruta"] for row in s.truth["archivos"] if Path(row["ruta"]).name in files))
    s.responde("askdirectory", str(s.folder))
    s.pulsa(w.import_button)
    s.listo(lambda: w.info and len(w.info["pistas"]) == 2, 90, "los medios importados")
    s.gira(1.0)
    s.pulsa(w.run_button)
    s.gira(0.5)
    s.listo(lambda: w.codex.ready() and w.trims is not None, 600, "la transcripción hecha a mano")
    s.gira(1.0)
    s.comprueba({at for _, at, _ in puesto(s)["pistas"]} == {0.0}, "Transcribir a mano no coloca las cámaras")
    said = dicho(s)
    s.pulsa(w.prepare_button)
    preparar(s, contestar=True)
    colocados(s)
    s.igual(dicho(s), said, "Lo dicho tras sincronizar")
    s.igual([part for name, part in s.trabajo(state="empieza") if name == "core.transcribe"], ["A", "B"],
            "Veces que se ha transcrito cada micro")
    s.comprueba(s.franja().startswith("Listo para revisar"), "La franja al terminar", "«Listo para revisar…»", s.franja())
    s.cerrar()


def importar_y_preparar(s, files):
    """Del botón «Preparar episodio» hasta el final, sin que salga ninguna pregunta de cámaras."""
    s.responde("askopenfilenames", tuple(files))
    s.responde("askdirectory", str(s.folder))
    s.pulsa(s.w.prepare_button)
    preparar(s)
    text = s.franja()
    s.comprueba(text.startswith("Listo para revisar"), "La franja al terminar", "«Listo para revisar…»", f"«{text}»")
    s.comprueba(not s.w.flow.window and not s.w.flow.question, "Con una sola cámara no se pregunta quién sale")


def puesto(s):
    """[[archivo, desfase, escala]] y cuántas palabras tiene cada micro, para comparar antes y después de reabrir."""
    import media_sequence as seq

    rows = [[Path(row["path"]).name, *map(float, seq.timing(row))] for row in seq.tracks(s.w.info)]
    return {"pistas": sorted(rows), "palabras": palabras_por_micro(s)}


def palabras_por_micro(s):
    sounds = s.w.info["pistas"]
    return {Path(sounds[t["stream_index"]].get("source_path") or "").name: len(t["words"])
            for t in s.w.voices.master["tracks"].values()}


def partidos(s):
    """Cada micro llega en dos archivos. La cámara dice dónde va cada uno y nunca suenan dos momentos a la vez."""
    files = s.caso("partidos")
    random.Random(4).shuffle(files)
    s.abrir()
    importar_y_preparar(s, files)
    s.igual([o["path"] for o in s.w.flow.outsiders], [], "Archivos apartados con los micros partidos")
    colocados(s)
    audio_de_camara(s)
    transcripcion(s)
    s.state.update(puesto(s))
    s.comprueba(s.w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def partidos_reabrir(s):
    """Al reabrir, los cuatro trozos siguen en su sitio, también en Premiere."""
    s.caso("partidos")
    s.abrir_listo()
    s.igual(puesto(s), s.state, "Pistas y palabras al reabrir con los micros partidos")
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir")
    s.igual(s.fake.calls, [], "Consultas a la IA al reabrir")
    truth = s.archivos()
    clips = [clip for track in leer_xml(exportar_xml(s, "Exportar solo lo aplicado"))[0]["audio"] for clip in track]
    s.igual(sorted({Path(c.path).name for c in clips}), sorted(n for n, r in truth.items() if r["tipo"] == "micro"),
            "Archivos de audio del XML")
    for clip in clips:
        name = Path(clip.path).name
        s.cerca((clip.start - clip.first) / FPS, truth[name]["offset"], MARGIN / FPS, f"Sitio de {name} en el XML")
    s.cerrar()


def mudo(s):
    """Un micro que no recogió ninguna voz no detiene el episodio, y se dice."""
    files = [f for f in s.caso("anadido") if Path(f).name != "Micro A.wav"]
    s.abrir()
    importar_y_preparar(s, files)
    colocados(s)
    counts = palabras_por_micro(s)
    s.igual(counts.get("Micro C.wav"), 0, "Palabras del micro que no recogió ninguna voz")
    s.comprueba(counts.get("Micro B.wav", 0) > 20, "Palabras del otro micro", "más de 20", counts)
    log = s.w.log.get("1.0", "end")
    s.comprueba("Micro C · No se detectó voz" in log, "El Registro dice qué micro no tiene voz",
                "«Micro C · No se detectó voz…»", log[-600:])
    s.state.update(puesto(s))
    s.comprueba(s.w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def anadir(s):
    """El micro que faltaba llega con todo transcrito y busca su sitio solo. Lo que se cortó y anotó no se mueve.

    La app se cierra antes de transcribirlo."""
    files = {Path(f).name: f for f in s.caso("anadido")}
    s.abrir_listo()
    w = s.w
    s.igual(puesto(s), s.state, "Pistas y palabras al reabrir con un micro sin voz")
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir")
    s.comprueba(w.flow.doc["finished_at"], "«Preparar episodio» sigue terminado al reabrir con un micro sin voz")
    phrase = max((p for p in s.truth["frases"] if p["voz"] == "B"), key=lambda p: p["fin"] - p["ini"])
    cortar(s, phrase["ini"] + 0.5, phrase["ini"] + 1.2)
    zona(s, phrase["ini"] + 1.5, phrase["ini"] + 2, "Revisar esto", "Nota")
    mine = suyo(s)
    s.exige(len(mine["cortes"]) == len(mine["zonas"]) == 1, f"Esperaba un corte y una nota y hay {mine}.")
    s.responde("askopenfilenames", (files["Micro A.wav"],))
    s.pulsa(w.import_button)
    s.listo(lambda: "Micro A.wav" in {Path(p.get("source_path") or "").name for p in w.info["pistas"]}, 60, "el micro añadido")
    s.gira(1.2)
    colocados(s)
    s.igual({n: k for n, k in palabras_por_micro(s).items() if n != "Micro A.wav"}, s.state["palabras"],
            "Palabras de los demás tras añadir un micro")
    s.igual(suyo(s), mine, "Lo hecho a mano tras añadir un micro")
    s.comprueba(s.ofrece("resume"), "La franja ofrece «Continuar» para el micro añadido")
    s.state["suyo"] = mine
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def anadido(s):
    """Al continuar se transcribe y se propone contando con el micro añadido. Lo de la persona sigue en su sitio."""
    s.caso("anadido")
    s.abrir_listo()
    w = s.w
    s.gira(1.0)
    colocados(s)
    s.igual(suyo(s), s.state["suyo"], "Lo hecho a mano al reabrir con un micro por transcribir")
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir con un micro por transcribir")
    s.comprueba(s.ofrece("resume"), "La franja ofrece «Continuar» al reabrir con un micro por transcribir")
    s.pulsa(w.flow.strip.actions["resume"])
    preparar(s)
    # Lo que cada micro oye del otro ya se puede separar, así que los de antes se comparan y se leen otra vez.
    transcripcion(s)
    colocados(s)
    s.igual(suyo(s), s.state["suyo"], "Lo hecho a mano con el micro añadido ya transcrito")
    s.igual(palabras_por_micro(s).get("Micro C.wav"), 0, "Palabras del micro que no recogió ninguna voz, al final")
    s.comprueba(w.codex.review.pending, "Hay una propuesta que cuenta con el micro añadido")
    text = s.franja()
    s.comprueba(text.startswith("Listo para revisar"), "La franja al terminar con el micro añadido", "«Listo para revisar…»",
                f"«{text}»")
    s.cerrar()


def tarde(s):
    """Falta el micro que empezó a grabar antes, así que el episodio empieza con el otro."""
    files = [f for f in s.caso("antes") if Path(f).name != "Micro A.wav"]
    s.abrir()
    importar_y_preparar(s, files)
    colocados(s, desde=s.archivos()["Micro B.wav"]["offset"])
    s.state.update(puesto(s))
    s.comprueba(s.w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def antes(s):
    """Llega el micro que empezó antes. Queda al principio y todo lo demás, también lo hecho a mano, se mueve con él.

    Se deshace, se rehace y la app se cierra antes de transcribirlo."""
    files, lead = {Path(f).name: f for f in s.caso("antes")}, s.archivos()["Micro B.wav"]["offset"]
    s.abrir_listo()
    w = s.w
    phrase = max((p for p in s.truth["frases"] if p["voz"] == "B"), key=lambda p: p["fin"] - p["ini"])
    start = phrase["ini"] - lead
    cortar(s, start + 0.5, start + 1.2)
    zona(s, start + 1.5, start + 2, "Revisar esto", "Nota")
    mine = suyo(s)
    s.exige(len(mine["cortes"]) == len(mine["zonas"]) == 1, f"Esperaba un corte y una nota y hay {mine}.")
    here = {"dicho": dicho(s), "suyo": mine, "borrador": s.w.codex.review.report.intervals}

    def espera(there, what):
        s.listo(lambda: ("Micro A.wav" in {Path(p.get("source_path") or "").name for p in w.info["pistas"]}) == there, 60, what)
        s.gira(1.2)

    def movido(when):
        colocados(s, nuevo="Micro A.wav")
        moved = next(row[1] for row in puesto(s)["pistas"] if row[0] == "Micro B.wav")
        s.comprueba(w.codex.review.pending, f"La propuesta sigue abierta {when}")
        got = {"dicho": dicho(s), "suyo": suyo(s), "borrador": w.codex.review.report and w.codex.review.report.intervals}
        s.igual(redondo(got), redondo(here, moved), f"Lo dicho, lo hecho a mano y la propuesta {when}")

    s.responde("askopenfilenames", (files["Micro A.wav"],))
    s.pulsa(w.import_button)
    espera(True, "el micro añadido")
    status = str(s.ed.lbl_status.cget("text"))
    s.comprueba("empieza ahora" in status and "Micro A" in status, "El estado dice que el episodio empieza antes",
                "«El episodio empieza ahora … antes, con Micro A»", f"«{status}»")
    movido("tras añadir el micro que empezó antes")
    w.sources.cameras.close()
    s.comando("z")
    espera(False, "el micro quitado al deshacer")
    s.igual(redondo({"dicho": dicho(s), "suyo": suyo(s), "borrador": w.codex.review.report.intervals}), redondo(here),
            "Lo dicho, lo hecho a mano y la propuesta tras deshacer")
    s.igual(puesto(s), s.state, "Pistas y palabras tras deshacer")
    s.ed.ejecutar("edit.redo")
    espera(True, "el micro que vuelve al rehacer")
    movido("tras rehacer")
    s.comprueba(s.ofrece("resume"), "La franja ofrece «Continuar» para el micro añadido")
    s.state["suyo"] = suyo(s)
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def antes_seguir(s):
    """Al reabrir sigue todo en su sitio, y al continuar aparece lo que se dijo antes de que empezara el otro."""
    s.caso("antes")
    s.abrir_listo()
    w = s.w
    s.gira(1.0)
    colocados(s, nuevo="Micro A.wav")
    s.igual(suyo(s), s.state["suyo"], "Lo hecho a mano al reabrir con el micro que empezó antes")
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir con el micro que empezó antes")
    s.pulsa(w.flow.strip.actions["resume"])
    preparar(s)
    transcripcion(s)
    first = min(s.truth["frases"], key=lambda p: p["ini"])
    text = " ".join(x["text"] for x in frase(s, first))
    s.comprueba(first["fin"] < s.archivos()["Micro B.wav"]["offset"] and parecido(text, first["texto"]) >= 0.6,
                "Lo que se dijo antes de que empezara el otro micro", f"«{first['texto']}»", f"«{text}»")
    colocados(s, nuevo="Micro A.wav")
    s.igual(suyo(s), s.state["suyo"], "Lo hecho a mano con todo transcrito")
    s.cerrar()


def dicho(s):
    """Lo que ya está transcrito: cada palabra y cuándo se dice."""
    return [[w["text"], w["t_ini"], w["t_fin"]] for t in s.w.voices.master["tracks"].values() for w in t["words"]]


def redondo(value, more=0.0):
    """Los mismos datos con los segundos al milisegundo, `more` más tarde."""
    if isinstance(value, dict):
        return {k: redondo(v, more) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redondo(v, more) for v in value]
    return round(value + more, 3) if isinstance(value, (int, float)) else value


# ---------------------------------------------------------------- pausas ----
def quitados(s):
    """{tema: (principio, final)} de lo que el guion pone para que se corte."""
    rows = {t: [p for p in s.truth["frases"] if p["tema"] == t] for t in ("digresion", "repeticion")}
    return {t: (min(p["ini"] for p in r), max(p["fin"] for p in r)) for t, r in rows.items() if r}


def respetar(s, cuts, what):
    """Ningún corte se lleva un trozo de una frase, de una risa ni de un golpe, salvo los de los temas que sobran."""
    truth, gone = s.truth, quitados(s).values()
    sounds = [("la frase", p["texto"][:40], p["ini"], p["fin"]) for p in truth["frases"]]
    sounds += [("la risa", r["voz"], r["ini"], r["fin"]) for r in truth["risas"]]
    sounds += [("el golpe", str(p["id"]), p["golpe"]["ini"], p["golpe"]["fin"]) for p in truth["pausas"] if p.get("golpe")]
    for kind, name, a, b in sounds:
        if any(x <= a and b <= y for x, y in gone):
            continue
        shared = [(round(x, 2), round(y, 2), round(pisan(x, y, a, b), 3)) for x, y in cuts if pisan(x, y, a, b, TOUCH)]
        s.igual(shared, [], f"{what} que tocan {kind} «{name}», de {a:.2f} a {b:.2f}")


def pausas(s):
    """6. Lo que se corta de cada silencio, lo que se dice de los que se quedan y dónde se lee."""
    s.abrir_listo()
    review, truth = s.w.codex.review, s.truth
    report = review.report
    s.exige(report, "No hay ningún borrador que revisar en el proyecto preparado.")
    s.comprueba(any(p["type"] == "pause" and p["enabled"] for p in report.pieces), "El borrador corta alguna pausa",
                "al menos una", "ninguna")
    respetar(s, report.intervals, "Cortes")

    said = {row["id"]: row["action"] for row in review.current["result"]["pauses"]}
    done = {p["id"]: p["action"] for p in report.pauses}
    s.igual({n: done.get(n) for n in said}, said, "Lo que se hace con cada pausa que decidió la IA")
    s.comprueba(any(p["action"] == "keep" for p in report.pauses), "El borrador conserva alguna pausa", "al menos una", "ninguna")
    measured = leer(s.trims_file.with_name("pauses.json"))
    s.exige(measured, "No está la medida de las pausas, views/pauses.json.")
    kept = []
    for pause in truth["pausas"]:
        near = [p for p in report.pauses if pisan(p["t_ini"], p["t_fin"], pause["ini"], pause["fin"]) > 0.3]
        lost = sum(pisan(a, b, pause["ini"], pause["fin"]) for a, b in report.intervals)
        what = f"Pausa «{pause['tipo']}» de {pause['ini']:.2f} a {pause['fin']:.2f}"
        s.nota(f"{what} · se quitan {lost:.2f} s · " + " / ".join(f"{p['action']} · {p['reason']}" for p in near)[:200])
        s.igual([p["reason"] for p in near if p["reason"] != pause["por_que"]], [], f"{what} · motivos que no son el suyo")
        if pause["tipo"] in ("aire_muerto", "principio", "final"):
            s.comprueba(lost > 0.2, what, "quitarla o acortarla", f"solo se quitan {lost:.2f} s")
        elif pause["tipo"] == "con_golpe":
            s.comprueba(near, what, "medida", "no se midió")
        else:
            # Una pausa corta para el ritmo elegido se mide, pero no se propone ni se enseña: se queda entera.
            brief = [p["id"] for p in measured["brief"] if pisan(p["t_ini"], p["t_fin"], pause["ini"], pause["fin"]) > 0.3]
            s.comprueba(all(p["action"] == "keep" for p in near) if near else brief, what, "conservarla, o medida como breve",
                        f"{[(p['id'], p['action']) for p in near]}, breves {brief}")
            s.comprueba(lost < 0.002, what, "entera", f"se quitan {lost:.2f} s")
            kept += [(p, pause["por_que"]) for p in near]
    for topic, (x, y) in quitados(s).items():
        rows = [p for p in truth["frases"] if p["tema"] == topic]
        gone = sum(pisan(a, b, p["ini"], p["fin"]) for p in rows for a, b in report.intervals)
        total = sum(p["fin"] - p["ini"] for p in rows)
        s.comprueba(gone > 0.8 * total, f"Tema «{topic}» de {x:.2f} a {y:.2f}", "quitado",
                    f"se quitan {gone:.1f} de {total:.1f} s")
    leer_motivos(s, kept)
    s.sin_aplicar("con el borrador sin aplicar")
    s.cerrar()


def leer_motivos(s, kept):
    """El motivo de cada pausa que se queda se lee en «Por revisar» y al pasar el ratón por su carril."""
    w, ed, lista = s.w, s.ed, s.w.review_list
    s.pulsa(w.flow.strip.actions["review"])
    s.gira(0.3)
    listed = {item["id"] for item in lista.items()}
    with s.paso("leer el motivo de cada pausa que se queda"):
        for pause, why in kept:
            what = f"Motivo de la pausa de {pause['t_ini']:.2f}"
            s.comprueba("pause:" + pause["key"] in listed, f"{what}: está en «Por revisar»")
            lista.go("pause:" + pause["key"])
            s.gira(0.1)
            text = "" if s.oculto(lista.detail) else str(lista.detail.cget("text"))
            s.comprueba(why in text, f"{what}, en «Por revisar»", f"«{why}»", f"«{text}»")
            g = s.encuadra(pause["t_ini"] - 3, pause["t_fin"] + 3)
            top, high = s.carril("codex:draft")
            x = round(ed._t2x((pause["t_ini"] + pause["t_fin"]) / 2, g))
            text = ""
            for step in range(8):  # La ayuda se borra si el timeline se redibuja. Una mano sigue moviéndose y vuelve a salir.
                ed.tl.event_generate("<Motion>", x=x + step, y=round(top + high - 9))
                text = " ".join(str(ed.tl.itemcget(i, "text")) for i in ed.tl.find_withtag("codex-draft-tooltip")
                                if ed.tl.type(i) == "text")
                if text:
                    break
                s.gira(0.1)
            s.comprueba(why in " ".join(text.split()), f"{what}, en la ayuda del carril", f"«{why}»", f"«{text}»")


# ---------------------------------------------------------------- revisión ----
def foto(s):
    """Lo que la persona ha decidido, para comparar antes y después."""
    review, angles = s.w.codex.review, s.w.angles
    return {"ajustes": json.loads(json.dumps(review.edits["edits"])),
            "cortes": [[p["key"], p["t_ini"], p["t_fin"], p["enabled"]] for p in review.report.pieces],
            "camaras": json.loads(json.dumps(angles.doc["fixes"])),
            "planos": [[round(x.t_ini, 3), round(x.t_fin, 3), x.camera] for x in angles.track.shots]}


def tirar(s, carril, a, b, borde, destino):
    """Arrastra con el ratón un borde de un corte hasta un segundo. Devuelve lo que vale un píxel, en segundos."""
    ed = s.ed
    g = s.encuadra(a - 4, b + 4)
    top, high = s.carril(carril)
    inside = 2 if borde == "t_ini" else -2  # La mano cae un poco dentro del corte.
    x0, x1 = ed._t2x({"t_ini": a, "t_fin": b}[borde], g) + inside, ed._t2x(destino, g)
    s.arrastra(x0, x1, top + high - 9)
    return ed.view[1] / g[1]


def revisar(s):
    """7. Recorre la lista, arrastra bordes y un cambio de cámara con el ratón, conserva, deshace y guarda.

    Lo que hizo la mano queda anotado en `revisado.json`, para comparar con ello lo que se exporta."""
    s.abrir_listo()
    w, ed, review, lista = s.w, s.ed, s.w.codex.review, s.w.review_list
    s.exige(review.pending and review.report, "No hay ningún borrador que revisar en el proyecto preparado.")
    states, first = [foto(s)], {p["key"]: dict(p) for p in review.report.pieces}
    hand = {}  # {clave: {borde: segundo}} de lo que se arrastra.

    s.pulsa(w.flow.strip.actions["review"])
    s.gira(0.3)
    items = lista.items()
    kinds = sorted({item["type"] for item in items})
    s.comprueba({"cut", "pause"} <= set(kinds), "Tipos de «Por revisar»", "cortes y pausas, al menos", kinds)
    s.igual(w.flow.count, sum(not i["seen"] for i in items), "Cuenta de la franja")

    speech = sorted(p["ini"] for p in s.truth["frases"])
    cuts = [p for p in first.values() if p["enabled"]]

    def room(p):  # Hasta la frase que sigue al corte.
        return next((t for t in speech if t > p["t_fin"] - 0.05), p["t_fin"]) - p["t_fin"]
    piece = max((p for p in cuts if p["type"] == "content" and room(p) > 0.1), key=lambda p: p["t_fin"] - p["t_ini"])
    # Las del principio y el final no tienen dos bordes que mover.
    quiet = [p for p in cuts if p["type"] == "pause" and p["t_ini"] > 1 and p["t_fin"] < s.truth["duracion"] - 1]
    quiet.sort(key=lambda p: p["t_fin"] - p["t_ini"])
    s.exige(len(quiet) > 1, f"El borrador corta solo {len(quiet)} pausas y hacen falta dos.")
    pause, other = quiet[0], quiet[-1]
    drags = [("el principio de un corte, hacia dentro", piece, "t_ini", piece["t_ini"] + 0.6),
             ("el final de ese corte, hacia fuera", piece, "t_fin", piece["t_fin"] + room(piece) / 2),
             ("el final de una pausa, hacia dentro", pause, "t_fin", pause["t_fin"] - 0.3)]
    worst = 0.0
    for what, row, side, wanted in drags:
        with s.paso("arrastrar " + what):
            lista.go(("cut:" if row["type"] == "content" else "pause:") + row["key"])
            now, far = review.find(row["key"]), "t_fin" if side == "t_ini" else "t_ini"
            pixel = tirar(s, "codex:draft", now["t_ini"], now["t_fin"], side, wanted)
            moved = review.find(row["key"])
            s.exige(moved, "El corte arrastrado ha desaparecido del borrador.")
            s.cerca(moved[side], wanted, 1.5 * pixel + 0.002, f"Al arrastrar {what}")
            s.igual(moved[far], now[far], f"Al arrastrar {what}, el otro borde")
            s.comprueba(moved["edited"], "El corte arrastrado queda marcado como ajustado")
            hand.setdefault(row["key"], {})[side] = wanted
            worst = max(worst, pixel)
        states.append(foto(s))

    with s.paso("conservar otro corte"):
        lista.go("pause:" + other["key"])
        s.gira(0.2)
        s.pulsa(lista.buttons["keep"][0])
        s.gira(0.2)
        kept = review.find(other["key"])
        s.comprueba(kept and not kept["enabled"] and kept["kept"], "El corte conservado deja de cortarse",
                    "enabled=False y kept=True", kept and (kept["enabled"], kept["kept"]))
    states.append(foto(s))
    same = [[p["key"], p["t_ini"], p["t_fin"], p["enabled"]] for p in first.values() if p["key"] not in (*hand, other["key"])]
    s.igual([row for row in states[-1]["cortes"] if row[0] not in (*hand, other["key"])], same, "Los cortes que nadie tocó")
    wanted = [[hand.get(p["key"], {}).get(side, p[side]) for side in ("t_ini", "t_fin")]
              for p in cuts if p["key"] != other["key"]]

    with s.paso("mover un cambio de cámara"):
        shots, delta = w.angles.track.shots, 0.6
        margin = [(a - 0.5, b + 0.5) for a, b in (*wanted, (other["t_ini"], other["t_fin"]))]

        def calm(n):  # Lejos de los cortes, para que el cambio se vea entero.
            return not any(pisan(shots[n].t_ini, shots[n].t_ini + delta, a, b) for a, b in margin)
        i = max(filter(calm, range(1, len(shots))),
                key=lambda n: min(shots[n - 1].t_fin - shots[n - 1].t_ini, shots[n].t_fin - shots[n].t_ini))
        change, target = shots[i].t_ini, shots[i].t_ini + delta
        g = s.encuadra(shots[i - 1].t_ini, shots[i].t_fin)
        top, high = s.carril("angles")
        s.arrastra(ed._t2x(change, g), ed._t2x(target, g), top + high / 2)
        near = min((x.t_ini for x in w.angles.track.shots[1:]), key=lambda t: abs(t - target), default=None)
        s.cerca(near, target, 1.5 * ed.view[1] / g[1] + 0.002, f"Cambio de cámara de {change:.2f} tras moverlo con el ratón")
        s.comprueba(w.angles.doc["fixes"], "La corrección de cámara queda guardada")
        worst = max(worst, ed.view[1] / g[1])
    states.append(foto(s))

    with s.paso("deshacer y rehacer"):
        for n in reversed(range(len(states) - 1)):
            s.comando("z") if n % 2 else ed.ejecutar("edit.undo")  # Con el teclado y con el menú.
            s.gira(0.15)
            s.igual(foto(s), states[n], f"Estado tras deshacer {len(states) - 1 - n} veces")
        for n in range(1, len(states)):
            ed.ejecutar("edit.redo")
            s.gira(0.15)
            s.igual(foto(s), states[n], f"Estado tras rehacer {n} veces")

    with s.paso("recorrer «Por revisar»"):
        lista.show(None)
        visited, limit = [], len(lista.items()) + 5
        lista.selected, lista._place = None, (-1, 0.0)
        s.pulsa(lista.buttons["next"][0])
        while lista.selected and lista.count and len(visited) < limit:
            item = lista.find(lista.selected)
            visited.append(item["id"])
            s.cerca(ed.source_time(), item["t"], 0.06, f"El cabezal va a «{item['title']}»")
            s.pulsa(lista.buttons["seen"][0])
            s.gira(0.03)
        s.igual(lista.count, 0, "Lo que queda sin ver tras recorrer la lista")
        s.igual(len(visited), len(set(visited)), "Cada fila se visita una vez")
        s.nota(f"«Por revisar» tenía {len(visited)} cosas: "
               + ", ".join(f"{sum(i['type'] == k for i in lista.items())} {k}" for k in kinds))

    s.sin_aplicar("tras revisar sin aplicar")
    ed._set_playhead(piece["t_ini"] - 1)
    s.state.update(foto=states[-1], cabezal=ed.t_play)
    anotar(s.work / "revisado.json", {
        "cortes": sorted(wanted), "conservado": [other["t_ini"], other["t_fin"]], "margen": 1.5 * worst + 0.002,
        "cambio": {"antes": change, "t": target, "camaras": [shots[i - 1].camera, shots[i].camera]}})
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


# ---------------------------------------------------------------- a mano ----
def zona(s, a, b, text, state):
    """Arrastra en el carril de la persona y rellena la ventana que sale."""
    import customtkinter as ctk

    w, ed = s.w, s.ed
    g = s.encuadra(a - 3, b + 3)
    top, high = s.carril("autor")
    s.arrastra(ed._t2x(a, g), ed._t2x(b, g), top + high / 2)
    window = w.layers.window
    s.exige(window is not None and window.winfo_exists(),
            f"Al arrastrar en el carril de la persona con «{w.layers.tool}» no se abre la ventana de la zona.")
    s.gira(0.2)
    controls = window.winfo_children()
    next(c for c in controls if isinstance(c, ctk.CTkTextbox)).insert("1.0", text)
    s.pulsa(next(c for c in controls if isinstance(c, ctk.CTkSegmentedButton))._buttons_dict[state])
    s.pulsa(s.boton(window, "Guardar zona"))
    s.gira(0.3)


def herramienta(s, key, name):
    """Elige una herramienta con su tecla. Otra app puede quitar el foco en ese momento, así que se insiste un poco."""
    end = time.monotonic() + 2
    while s.w.layers.tool != name and time.monotonic() < end:
        s.ed.tl.focus_force()
        s.gira(0.05)
        s.ed.tl.event_generate("<KeyPress>", keysym=key)
        s.gira(0.05)
    s.exige(s.w.layers.tool == name, f"La tecla {key.upper()} no elige su herramienta: sigue «{s.w.layers.tool}».")


def cortar(s, a, b):
    """La herramienta Corte, con su tecla y arrastrando en el carril de los recortes."""
    ed = s.ed
    herramienta(s, "c", "cut")
    g = s.encuadra(a - 4, b + 4)
    top, high = s.carril("trims:main")
    s.arrastra(ed._t2x(a, g), ed._t2x(b, g), top + high / 2)
    herramienta(s, "v", "select")
    s.gira(0.3)
    return 1.5 * ed.view[1] / g[1] + 0.002


def suyo(s):
    """Lo que la persona puso encima de la propuesta: sus cortes, sus zonas y sus notas."""
    import codex_podcast

    return {"cortes": [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"]],
            "zonas": [[z["state"], z["comment"], z["ranges"][0]["t_ini"], z["ranges"][0]["t_fin"]]
                      for z in codex_podcast.author_zones(s.w.layers.all())]}


def quita(s, a, b):
    """Segundos de un rato que se quitan ahora mismo, entre lo aplicado y lo propuesto."""
    import editorial_trims

    report = s.w.codex.review.report
    cuts = editorial_trims.enabled_intervals(report.document if report else s.w.trims)
    return sum(pisan(x, y, a, b) for x, y in cuts)


def respeta(s, when):
    """La propuesta cuenta con lo que decidió la persona, sea la que sea."""
    review, mine = s.w.codex.review, s.state["mio"]
    (a, b), (c, d) = mine["corte"], mine["zona"]
    s.comprueba(quita(s, a, b) > b - a - 0.01, f"El corte a mano de {a:.2f} a {b:.2f}, {when}", "quitado",
                f"se quitan {quita(s, a, b):.2f} s")
    s.comprueba(quita(s, c, d) < TOUCH, f"La zona protegida de {c:.2f} a {d:.2f}, {when}", "entera",
                f"se quitan {quita(s, c, d):.2f} s")
    kept = review.find(mine["conservada"])
    s.comprueba(kept and kept["kept"] and not kept["enabled"], f"La pausa que se conservó, {when}", "conservada",
                kept and (kept["kept"], kept["enabled"]))
    moved = review.find(mine["movido"])
    s.cerca(moved and moved["t_ini"], mine["borde"], mine["margen"], f"El borde que se movió, {when}")


def a_mano(s):
    """Con la propuesta abierta la persona corta, protege y anota. La propuesta sigue ahí y cuenta con ello."""
    s.abrir_listo()
    w, review, lista = s.w, s.w.codex.review, s.w.review_list
    s.exige(review.pending and review.report, "No hay ningún borrador que revisar en el proyecto preparado.")
    draft, first = review.current["id"], [dict(p) for p in review.report.pieces if p["enabled"]]
    gone = quitados(s)

    def about(topic):  # El corte que propone quitar un tema.
        return next(p for p in first if p["type"] == "content" and pisan(p["t_ini"], p["t_fin"], *gone[topic]) > 1)
    moved, shielded = about("digresion"), about("repeticion")
    kept = max((p for p in first if p["type"] == "pause" and 1 < p["t_ini"] and p["t_fin"] < s.truth["duracion"] - 1),
               key=lambda p: p["t_fin"] - p["t_ini"])
    phrase = max((p for p in s.truth["frases"] if p["tema"] not in gone and not quita(s, p["ini"], p["fin"])),
                 key=lambda p: p["fin"] - p["ini"])

    s.pulsa(w.flow.strip.actions["review"])
    s.gira(0.3)
    lista.go("pause:" + kept["key"])
    s.gira(0.2)
    s.pulsa(lista.buttons["keep"][0])
    lista.go("cut:" + moved["key"])
    margin = 1.5 * tirar(s, "codex:draft", moved["t_ini"], moved["t_fin"], "t_ini", moved["t_ini"] + 0.6) + 0.002

    def stays(when):
        s.comprueba(review.pending and review.current["id"] == draft and review.lane.lanes(),
                    f"La propuesta sigue abierta {when}", "abierta y en el timeline", s.ed.lbl_status.cget("text"))

    with s.paso("cortar a mano"):
        a, b = phrase["ini"] + 1, phrase["ini"] + 2.5
        near = cortar(s, a, b)
        stays("al cortar a mano")
        mine = suyo(s)["cortes"]
        s.exige(len(mine) == 1, f"Al cortar a mano esperaba un corte y hay {mine}.")
        s.cerca(mine[0][0], a, near, "Principio del corte a mano")
        s.cerca(mine[0][1], b, near, "Final del corte a mano")
    with s.paso("proteger una zona y dejar una nota"):
        x, y = gone["repeticion"]
        zona(s, x - 0.1, y + 0.1, "Esto se queda", "Incluir")
        stays("al proteger una zona")
        before = quita(s, 0, s.truth["duracion"])
        c = phrase["ini"] + 3
        zona(s, c, c + 1, "Subir el volumen aquí", "Nota")
        stays("al dejar una nota")
        s.cerca(quita(s, 0, s.truth["duracion"]), before, 0.001, "Lo que se quita tras dejar una nota")
    zones = suyo(s)["zonas"]
    s.igual([[z[0], z[1]] for z in zones], [["proposed", "Subir el volumen aquí"], ["accepted", "Esto se queda"]],
            "Zonas guardadas")
    shield = next((z[2:] for z in zones if z[0] == "accepted"), None)
    s.exige(shield, "La zona protegida no se ha guardado.")
    s.comprueba(shielded["key"] not in {p["key"] for p in review.report.pieces if p["enabled"]},
                "El corte propuesto encima de la zona protegida se aparta")
    s.state["mio"] = {"corte": mine[0], "zona": shield, "conservada": kept["key"], "movido": moved["key"],
                      "borde": moved["t_ini"] + 0.6, "margen": margin}
    respeta(s, "con la propuesta abierta")

    s.pulsa(w.program.button._buttons_dict["Con cortes"])
    pieces = w.program.map.pieces
    s.cerca(sum(p["source_fin"] - p["source_ini"] for p in pieces), s.truth["duracion"] - quita(s, 0, s.truth["duracion"]),
            0.01, "Duración de Con cortes con lo propuesto y lo cortado a mano")
    s.pulsa(w.program.button._buttons_dict["Original"])
    with s.paso("deshacer y rehacer lo hecho a mano"):
        after = suyo(s), foto(s)
        for _ in range(3):
            s.comando("z")
        s.igual(suyo(s), {"cortes": [], "zonas": []}, "Lo hecho a mano tras deshacerlo")
        stays("al deshacer lo hecho a mano")
        for _ in range(3):
            s.ed.ejecutar("edit.redo")
        s.gira(0.3)
        s.igual((suyo(s), foto(s)), after, "Lo hecho a mano tras rehacerlo")
    s.state.update(suyo=after[0], foto=after[1], borrador=draft, quita=quita(s, 0, s.truth["duracion"]))
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def igual_que_antes(s, when):
    review = s.w.codex.review
    s.comprueba(review.pending and review.report and review.current["id"] == s.state["borrador"],
                f"La propuesta sigue abierta al reabrir {when}")
    s.igual((suyo(s), foto(s)), (s.state["suyo"], s.state["foto"]), f"Lo decidido al reabrir {when}")
    s.igual(s.trabajo(state="empieza"), [], f"Trabajo al reabrir {when}")
    s.igual(s.fake.calls, [], f"Consultas a la IA al reabrir {when}")


def otro_ritmo(s):
    """Todo sigue ahí al reabrir. Se pide la propuesta con otro ritmo y la app se cierra con la IA respondiendo."""
    import episode_flow

    s.abrir_listo()
    s.gira(1.0)
    igual_que_antes(s, "con un corte, una zona y una nota")
    strip = s.w.flow.strip
    label = "Ritmo · " + episode_flow.PACES["lively"]
    s.comprueba(not s.oculto(strip.pace), "La franja enseña el ritmo")
    s.comprueba(label in strip.pace.cget("values"), "El menú tiene el ritmo ágil", label, strip.pace.cget("values"))
    strip.pace._dropdown_callback(label)
    s.gira(0.3)
    text = s.franja()
    s.comprueba("El ritmo ahora es" in text, "La franja al elegir otro ritmo", "«El ritmo ahora es…»", f"«{text}»")
    s.comprueba(s.ofrece("resume") and strip.actions["resume"].cget("text") == "Pedir otra propuesta",
                "La franja ofrece «Pedir otra propuesta»")
    s.igual(foto(s), s.state["foto"], "La propuesta de antes al elegir otro ritmo")
    s.igual(s.fake.calls, [], "Consultas a la IA al elegir otro ritmo")
    s.fake.delay = 20
    s.pulsa(strip.actions["resume"])
    s.hasta(lambda: s.w.codex.busy and s.fake.calls, 60, "la consulta a la IA")
    s.gira(0.5)
    s.exige(s.w.codex.busy, "La propuesta terminó antes de poder cerrar la app a la mitad.")
    s.cerrar(working=True)


def otra_propuesta(s):
    """La propuesta nueva usa el otro ritmo y conserva lo decidido. Al aplicarla sale todo junto."""
    s.abrir_listo()
    s.gira(1.0)
    igual_que_antes(s, "con otra propuesta a medias")
    w, review = s.w, s.w.codex.review
    s.exige(s.ofrece("resume"), "La franja no deja continuar la propuesta que se quedó a medias.")
    s.pulsa(w.flow.strip.actions["resume"])
    preparar(s)
    s.igual([job for job in s.trabajo(state="empieza") if job[0] != "pause_analysis.measure"], [],
            "Trabajo repetido al pedir otra propuesta")
    s.exige(review.pending and review.report, "La propuesta nueva no se puede revisar.")
    s.comprueba(review.current["id"] != s.state["borrador"], "Hay una propuesta nueva")
    s.igual(review.current["turn"]["options"].get("pauses"), "lively", "Ritmo de la propuesta nueva")
    s.igual(suyo(s), s.state["suyo"], "Cortes, zonas y notas con la propuesta nueva")
    respeta(s, "en la propuesta nueva")
    total = quita(s, 0, s.truth["duracion"])
    s.comprueba(total > s.state["quita"], "Lo que quita la propuesta ágil", f"más de {s.state['quita']:.2f} s", f"{total:.2f} s")
    respetar(s, review.report.intervals, "Cortes de la propuesta nueva")

    with s.paso("aplicar desde la franja"):
        for item in w.review_list.items():
            w.review_list.mark(item["id"])
        s.gira(1.2)
        s.exige(s.ofrece("apply"), f"La franja no ofrece «Aplicar cortes»: «{s.franja()}»")
        s.pulsa(w.flow.strip.actions["apply"])
        s.gira(0.5)
    s.comprueba(not review.pending, "La propuesta deja de estar pendiente al aplicarla")
    respeta_aplicado(s, total)
    ver_todo(s)
    text = s.franja()
    s.comprueba(text.startswith("Todo revisado. Ya puedes exportar el episodio y sacar los shorts"), "La franja tras aplicar",
                "«Todo revisado. Ya puedes exportar…»", f"«{text}»")
    s.exige(s.ofrece("export") and s.ofrece("shorts"), "Tras aplicar, la franja no ofrece «Exportar…» y «Shorts…».")
    s.pulsa(w.inspector_button)  # Con el panel cerrado también lleva a Salida, y con Montaje a la vista, al episodio.
    w.set_mode("montage")
    s.gira(0.2)
    s.pulsa(w.flow.strip.actions["export"])
    s.gira(0.2)
    s.comprueba(not s.oculto(w.exchange_buttons[".xml"]), "«Exportar…» enseña los formatos de Salida")
    s.igual((w.montage.mode, str(w.exchange_buttons[".xml"].cget("state"))), ("source", "normal"), "Lo que «Exportar…» deja listo")
    s.igual(suyo(s)["zonas"], s.state["suyo"]["zonas"], "Zonas y notas tras aplicar")
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def ver_todo(s):
    """Da por vistas las filas que queden, como los planos que cambian al aplicar los cortes."""
    lista = s.w.review_list
    for item in lista.items():
        if not item["seen"]:
            lista.mark(item["id"])
    s.gira(1.2)


def respeta_aplicado(s, total):
    (a, b), (c, d) = s.state["mio"]["corte"], s.state["mio"]["zona"]
    s.cerca(quita(s, 0, s.truth["duracion"]), total, 0.01, "Lo que se quita al aplicar")
    s.comprueba(quita(s, a, b) > b - a - 0.01, "El corte a mano, aplicado con la propuesta", "quitado", f"{quita(s, a, b):.2f} s")
    s.comprueba(quita(s, c, d) < TOUCH, "La zona protegida, tras aplicar", "entera", f"se quitan {quita(s, c, d):.2f} s")


def tramos(cuts, end):
    """Los tramos que quedan al quitar unos cortes, calculados aquí y no por la app."""
    pieces, at, line = [], 0.0, 0.0
    for a, b in [*sorted(cuts), (end, end)]:
        if a > at:
            pieces.append({"seq_ini": line, "seq_fin": line + a - at, "source_ini": at, "source_fin": a})
            line += a - at
        at = max(at, b)
    return pieces


def parejo(s, got, wanted, margin, what):
    """Dos listas de rangos iguales, salvo por el píxel con el que se arrastró."""
    got, wanted = [[round(float(v), 3) for v in row] for row in got], [[round(float(v), 3) for v in row] for row in wanted]
    fine = len(got) == len(wanted) and all(abs(x - y) <= margin for a, b in zip(got, wanted) for x, y in zip(a, b))
    s.comprueba(fine, what, f"{wanted} ± {margin:.3f}", got)


def reabrir(s):
    """7. Todo lo revisado sigue ahí al volver a abrir."""
    s.abrir_listo()
    w, review = s.w, s.w.codex.review
    s.comprueba(review.pending and review.report, "El borrador sigue pendiente al reabrir")
    s.exige(review.report, "El borrador no se puede leer al reabrir.")
    s.igual(foto(s), s.state["foto"], "Lo revisado al reabrir")
    s.cerca(s.ed.source_time(), s.state["cabezal"], 0.05, "Cabezal al reabrir")
    s.igual(w.review_list.count, 0, "Cosas sin ver al reabrir")
    s.comprueba(w.flow.doc and w.flow.doc["finished_at"], "«Preparar episodio» sigue terminado al reabrir")
    s.igual(s.trabajo(state="empieza"), [], "Trabajo al reabrir")
    s.igual(s.fake.calls, [], "Consultas a la IA al reabrir")
    s.sin_aplicar("al reabrir")
    s.cerrar()


# ---------------------------------------------------------------- vista ----
def fotograma(path, t):
    """Una imagen de un vídeo, muy pequeña: basta para saber de qué cámara es."""
    from PIL import Image

    data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
                           "-frames:v", "1", "-vf", "scale=16:9:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                          capture_output=True).stdout
    return Image.frombytes("RGB", (16, 9), data) if len(data) == 16 * 9 * 3 else None


def color(image):
    return image.convert("RGB").resize((1, 1), 4).getpixel((0, 0)) if image else None  # 4: la media de toda la imagen.


def instante(s, camera, t, image, reach=2.0):
    """Segundos que separan una imagen del segundo `t` de Fuente: los del fotograma más parecido de lo que grabó esa cámara.

    None si no estaba grabando. Quien habla mueve la boca y la cabeza, así que cada fotograma es distinto."""
    truth = s.archivos()
    for part in s.w.info["videos"][camera]["parts"]:
        row = truth[Path(part["path"]).name]
        local = (t - row["offset"]) / row["escala"]
        if 0 <= local < row["duracion"]:
            return round(min(cuadros(row["ruta"], local, reach), key=lambda f: abs(f[1] - image).mean())[0], 2)
    return None


def pequena(image):
    """La imagen del monitor, lista para compararla."""
    return limpia(image.convert("L").resize((80, 45), 4)) if image else None


def de_quien(s, image):
    """Cámara a la que se parece una imagen. Cada una se grabó con su fondo."""
    if not hasattr(s, "colores"):
        s.colores = [color(fotograma(v["parts"][0]["path"], 6)) for v in s.w.info["videos"]]
        apart = sum(abs(a - b) for a, b in zip(*s.colores[:2]))
        s.exige(apart > 60, f"Las cámaras de los medios se parecen demasiado para distinguirlas: {s.colores}")
    found = color(image)
    return found and min(range(len(s.colores)), key=lambda n: sum(abs(a - b) for a, b in zip(found, s.colores[n])))


def vista(s):
    """8. Original y Con cortes en el mismo punto, y la reproducción de una unión con sus cámaras."""
    s.abrir_listo()
    ed, program = s.ed, s.w.program
    switch = program.button._buttons_dict
    s.igual(program.on, False, "La vista al abrir")
    kept = [(p["source_ini"], p["source_fin"]) for p in program.map.pieces]
    s.exige(len(kept) > 2, f"El borrador deja solo {len(kept)} tramos y no hay uniones que probar.")
    spent = {"Con cortes": [], "Original": []}

    def cambia(name):
        """Pulsa y espera a que la ventana vuelva a responder."""
        start = time.monotonic()
        s.pulsa(switch[name])
        s.app.update()
        spent[name].append(time.monotonic() - start)

    with s.paso("alternar Original y Con cortes"):
        for a, b in sorted(kept, key=lambda p: p[0] - p[1])[:4]:
            t = (a + b) / 2
            ed._set_playhead(t)
            view = list(ed.view)
            cambia("Con cortes")
            s.gira(0.1)
            s.comprueba(program.on, "El botón enciende «Con cortes»")
            s.cerca(ed.source_time(), t, 0.001, f"Instante de Con cortes desde {t:.2f}")
            s.cerca(ed.t_play, program.to_program(t), 0.001, f"Posición en el programa de {t:.2f}")
            cambia("Original")
            s.gira(0.1)
            s.cerca(ed.t_play, t, 0.001, f"Instante al volver a Original desde {t:.2f}")
            s.comprueba(max(abs(x - y) for x, y in zip(ed.view, view)) < 0.01, "La vista de Original vuelve igual", view, ed.view)
        a, b = next(row for row in program.cuts if row[1] - row[0] > 1)
        middle = (a + b) / 2
        ed._set_playhead(middle)
        cambia("Con cortes")
        s.cerca(ed.t_play, program.to_program(a), 0.001, "Dentro de un corte se va a su unión")
        cambia("Original")
        s.cerca(ed.t_play, middle, 0.001, "Y al volver se está otra vez dentro del corte")
    for name, rows in spent.items():  # La mejor, para que no cuente lo ocupado que esté el Mac.
        s.comprueba(min(rows) <= QUICK, f"Cambiar a «{name}» es inmediato", f"menos de {QUICK} s", f"{min(rows):.2f} s")
    s.nota("Cambiar de vista tarda " + " y ".join(f"{min(rows) * 1000:.0f} ms a «{name}»" for name, rows in spent.items()))

    s.pulsa(switch["Con cortes"])
    with s.paso("reproducir cruzando una unión"):
        joints = [j for j in program.map.joints if 2.2 < j[0] < program.map.extent - 2.2 and j[2] - j[1] > 0.4]
        s.exige(joints, "No hay ninguna unión con dos segundos a cada lado.")
        reproducir(s, max(joints, key=lambda j: j[2] - j[1]), program.map.pieces, en_programa(s))
    s.sin_aplicar("tras mirar la vista con cortes")
    # Cerrar con la reproducción en marcha no deja nada sonando.
    ed._set_playhead(2.0)
    ed.btn_play.invoke()
    s.hasta(lambda: ed.repro.playing() and ed.t_play > 2.2, 15, "la reproducción en marcha")
    s.cerrar()


def en_programa(s):
    """La cámara que toca en cada posición de Con cortes."""
    program = s.w.program
    return lambda line: program.camera(program.to_source(max(0.0, line)))


class Oido:
    """Se queda con una copia de lo que la app manda al altavoz."""

    def __init__(self, sink):
        self.sink, self.data = sink, []

    def write(self, data):
        self.data.append(bytes(data))
        return self.sink.write(data)

    def __getattr__(self, name):
        return getattr(self.sink, name)

    def sonido(self):
        """Lo escrito, a 8 kHz. La cabecera WAV va aparte, en la primera escritura."""
        head, body = self.data[0], b"".join(self.data[1:])
        at = head.index(b"fmt ") + 8
        kind, channels, rate = (int.from_bytes(head[at + i:at + i + n], "little") for i, n in ((0, 2), (2, 2), (4, 4)))
        bits = int.from_bytes(head[at + 14:at + 16], "little")
        return sonido(body, "-f", f"f{bits}le" if kind == 3 else f"s{bits}le", "-ar", str(rate), "-ac", str(channels))


def reproducir(s, joint, pieces, camera, *, before=2.0, after=1.8):
    """Un solo sonido que cruza la unión sin parar y es el de los micros, y la imagen de la cámara y el instante que tocan.

    `pieces` son los tramos que deben sonar y `camera(posición)`, la cámara de cada momento."""
    ed = s.ed
    at, a, b = joint
    plays, seen, jumps, ears, photos, again, feed = [], [], [], [], [], ed._play, ed.repro._feed
    de_quien(s, None)

    def restart(*args, **kwargs):
        jumps.append(f"de {ed.t_play:.2f} a {kwargs.get('desde', ed.t_play):.2f}")
        return again(*args, **kwargs)
    names = [n for n in ("play", "play_pieces") if hasattr(ed.repro, n)]
    real = {n: getattr(ed.repro, n) for n in names}

    def count(name):
        def run(*args, **kwargs):
            plays.append(name)
            return real[name](*args, **kwargs)
        return run

    def hear(sink, *args):
        ears.append(Oido(sink))
        return feed(ears[-1], *args)

    def look():
        image = ed._frame_pil
        seen.append((time.monotonic(), ed.t_play, ed.source_time(), de_quien(s, image)))
        if image and (not photos or ed.t_play > photos[-1][0] + 0.2):
            photos.append((ed.t_play, ed.source_time(), pequena(image)))

    for name in names:
        setattr(ed.repro, name, count(name))
    ed.repro._feed = hear
    ed._play = restart  # El botón conserva el método de siempre. Por aquí solo pasa la app cuando salta sola.
    try:
        ed._mover_playhead(at - before)
        s.gira(0.6)
        still, begin = pequena(ed._frame_pil), ed.t_play
        ed.btn_play.invoke()
        s.hasta(lambda: ed.t_play > at - before + 0.15, 15, "la reproducción en marcha")
        start = time.monotonic(), ed.t_play
        s.hasta(lambda: ed.t_play > at + after or not ed._playback_activo(), 25, "cruzar la unión", look)
    finally:
        del ed._play, ed.repro._feed
        for name in names:
            setattr(ed.repro, name, real[name])
        if ed._playback_activo():
            ed.btn_play.invoke()
    s.gira(0.2)
    s.comprueba(seen[-1][1] > at + after - 0.2, "La reproducción pasa de la unión", f"{at + after:.2f}", f"{seen[-1][1]:.2f}")
    s.igual(jumps, [], "Saltos que da la app sola al reproducir la vista con cortes")
    s.igual(len(plays), 1, "Veces que arranca el sonido al cruzar la unión")
    back = [(round(x[1], 2), round(y[1], 2)) for x, y in zip(seen, seen[1:]) if y[1] < x[1] - 0.08]
    s.igual(back, [], "Saltos atrás del cabezal")
    wall, played = seen[-1][0] - start[0], seen[-1][1] - start[1]
    s.cerca(played, wall, 0.35, "Segundos de programa reproducidos en ese tiempo de reloj")
    inside = [round(x[2], 2) for x in seen if a + 0.05 < x[2] < b - 0.05]
    s.igual(inside[:5], [], f"Instantes de lo cortado ({a:.2f}–{b:.2f}) que se llegan a ver")
    s.comprueba(any(x[2] <= a + 0.05 for x in seen) and any(x[2] >= b - 0.05 for x in seen), "Se ven los dos lados de la unión")
    # Un cambio de cámara puede tardar unos fotogramas en verse: solo cuenta lo que ya lleva medio segundo.
    wrong = []
    for _, line, src, shown in seen:
        near = {camera(max(0.0, line - back)) for back in (0, 0.15, 0.3, 0.5)}
        if line > at - before + 0.6 and shown not in near:
            wrong.append((round(line, 2), round(src, 2), shown, sorted(near, key=str)))
    s.igual(wrong[:4], [], "Instantes con otra cámara en el monitor")

    # Lo que suena: los dos micros a la vez, solo con los tramos que quedan.
    if s.comprueba(len(ears) == 1 and len(ears[0].data) > 1, "La app manda sonido al altavoz", "una vez", len(ears)):
        heard, sounds = ears[0].sonido(), list(s.sonidos().values())
        mix = recorta(sum(x[:min(map(len, sounds))] for x in sounds) / len(sounds), pieces)[round(begin * HEAR):]
        for name, x, y in (("antes", 0, before - 0.05), ("después", before + 0.05, before + after)):
            x, y = round(x * HEAR), round(y * HEAR)
            suena(s, heard[x:y], mix[x:y], f"Lo que se oye {name} de la unión de {at:.2f}")
    # Lo que se ve, parado y en marcha. En marcha una imagen puede llegar unos fotogramas tarde.
    there = next(p for p in reversed(pieces) if p["seq_ini"] <= begin)
    s.cerca(instante(s, camera(begin), there["source_ini"] + begin - there["seq_ini"], still), 0, PICTURE,
            f"Diferencia, en segundos, de la imagen parada en {begin:.2f}")
    steady = [x for x in photos if x[0] > begin + 0.5 and not at - 0.1 < x[0] < at + 0.4
              and len({camera(max(0.0, x[0] - back)) for back in (0, 0.2, 0.4)}) == 1]
    shifts = [(round(line, 2), instante(s, camera(line), src, image, 3.5)) for line, src, image in steady]
    off = [row for row in shifts if row[1] is not None and abs(row[1]) > MOVING]
    s.comprueba(steady and len(off) <= 0.1 * len(steady),
                f"Imágenes del monitor a menos de {MOVING} s de su instante, al reproducir", "todas", off or "ninguna imagen")
    s.nota(f"Al reproducir, la imagen va de {min((d for _, d in shifts if d is not None), default=0):+.2f} a "
           f"{max((d for _, d in shifts if d is not None), default=0):+.2f} s respecto a su instante")


def suena(s, got, wanted, what):
    late, like = desfase(got, wanted)
    s.comprueba(late is not None and abs(late) <= LATE and like >= ALIKE, what, "los micros en su sitio",
                "nada" if late is None else f"{late:+.3f} s de desfase y un parecido de {like:.2f}")


# ---------------------------------------------------------------- exportar ----
def exportar(s):
    """8 y 9. Aplica lo revisado al exportar y compara Premiere y el render con lo que hizo la mano, no con lo que dice la app."""
    s.abrir_listo()
    w, program, hand = s.w, s.w.program, leer(s.work / "revisado.json")
    s.exige(hand, "Falta revisado.json, con lo que se ajustó a mano. Repite la parte «revision».")
    s.exige(w.codex.review.pending, "No hay ningún borrador que aplicar en el proyecto preparado.")
    switch, margin = program.button._buttons_dict, hand["margen"]
    wanted = tramos(hand["cortes"], s.truth["duracion"])

    def quedan(rows):
        return [[p["source_ini"], p["source_fin"]] for p in rows]

    def activos():
        return [[c["t_ini"], c["t_fin"]] for c in sorted(s.cortes(), key=lambda c: c["t_ini"]) if c["enabled"]]

    s.pulsa(switch["Con cortes"])
    parejo(s, quedan(program.map.pieces), quedan(wanted), margin, "Tramos de Con cortes con lo ajustado a mano")
    pieces = [dict(p) for p in program.map.pieces]
    cameras = [program.on_air(i) for i in range(len(pieces))]
    extent = wanted[-1]["seq_fin"]

    with s.paso("aplicar y exportar el XML"):
        target = exportar_xml(s, "Aplicar y exportar")
    s.comprueba(not w.codex.review.pending, "El borrador deja de estar pendiente al aplicarlo")
    exportado(s, target)
    applied = s.cortes()
    parejo(s, activos(), hand["cortes"], margin, "Cortes de trims.json tras aplicar")
    respetar(s, activos(), "Cortes aplicados")
    a, b = hand["conservado"]
    s.igual([c["enabled"] for c in applied if abs(c["t_ini"] - a) < 0.002 and abs(c["t_fin"] - b) < 0.002], [False],
            f"El corte conservado de {a:.2f} a {b:.2f}, en trims.json")
    s.igual(quedan(program.map.pieces), quedan(pieces), "Tramos de Con cortes tras aplicar")

    sequences = leer_xml(target)
    s.igual(len(sequences), 1, "Secuencias del XML")
    shots = comparar(s, sequences[0], pieces, cameras, "XML del episodio")
    change = hand["cambio"]
    at = next(p["seq_ini"] + change["t"] - p["source_ini"] for p in wanted
              if p["source_ini"] <= change["t"] < p["source_fin"]) * FPS
    near = min(zip(shots, shots[1:]), key=lambda pair: abs(pair[1][0] - at), default=None)
    s.comprueba(near and abs(near[1][0] - at) <= 1.01 + margin * FPS and [near[0][2], near[1][2]] == change["camaras"],
                f"El cambio de cámara que se movió de {change['antes']:.2f} a {change['t']:.2f}, en el XML",
                f"de la cámara {change['camaras'][0]} a la {change['camaras'][1]} en el fotograma {at:.1f}", near)

    with s.paso("deshacer y rehacer la aplicación"):
        s.comando("z")
        s.comprueba(w.codex.review.pending, "Al deshacer, el borrador vuelve a estar pendiente")
        s.igual(activos(), [], "Cortes activos tras deshacer la aplicación")
        s.igual(quedan(program.map.pieces), quedan(pieces), "Tramos de Con cortes tras deshacer la aplicación")
        s.ed.ejecutar("edit.redo")
        s.gira(0.2)
        s.comprueba(not w.codex.review.pending, "Al rehacer, el borrador queda aplicado")
        s.igual(s.cortes(), applied, "Cortes de trims.json tras rehacer")
    ajustar_aplicado(s, activos)
    s.igual(s.cortes(), applied, "Cortes tras deshacer el último ajuste")
    if not program.on:
        s.pulsa(switch["Con cortes"])
    saltar_recortes(s)

    with s.paso("render corto"):
        s.pulsa(switch["Original"])
        w.inspector.select("Salida")
        s.gira(0.2)
        s.pulsa(w.trim_export_button)
        s.listo(lambda: w._export_child, 300 if not s.full else 1200, "el render")
    with s.paso("mirar y oír el render"):
        mirar_render(s, Path(w._export_child[0]), pieces, cameras, extent)
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def exportado(s, target):
    """La franja dice qué se ha exportado y lo enseña en Finder, que aquí no se abre."""
    ver_todo(s)
    text = s.franja()
    s.comprueba(text.startswith(f"Exportado · {target.name}. En Premiere: Archivo → Importar"), "La franja tras exportar el XML",
                "«Exportado · Episodio.xml…»", f"«{text}»")
    s.exige(s.ofrece("finder") and s.ofrece("shorts"), "Tras exportar, la franja no ofrece «Mostrar en Finder» y «Shorts…».")
    s.comprueba(s.oculto(s.w.flow.strip.actions["export"]), "Con lo mismo ya exportado no se vuelve a ofrecer «Exportar…»")
    with patch("dialogs.reveal") as shown:
        s.pulsa(s.w.flow.strip.actions["finder"])
    s.igual([str(c.args[0]) for c in shown.call_args_list], [str(target)], "Archivo que se enseña en Finder")


def exportar_xml(s, answer):
    """Exporta a Premiere con un borrador sin aplicar y contesta el aviso con uno de sus botones."""
    import project_ui

    w = s.w
    target = w.projects.exports("XML") / "Episodio.xml"
    target.parent.mkdir(parents=True, exist_ok=True)
    s.responde("asksaveasfilename", str(target))

    def ask(dialog):
        def press():
            button = s.boton(dialog, answer)
            s.comprueba(button and not s.oculto(button), f"El aviso ofrece «{answer}»")
            button.invoke()
        dialog.after(250, press)
        return s.pregunta(dialog)

    w.inspector.select("Salida")
    s.gira(0.2)
    with patch.object(project_ui.DraftDialog, "ask", ask):
        s.pulsa(w.exchange_buttons[".xml"])
    s.listo(lambda: target.is_file(), 60, "el XML de Premiere")
    return target


def ajustar_aplicado(s, activos):
    """Un corte ya aplicado también se arrastra, en su carril. ⌘Z lo devuelve."""
    w, program = s.w, s.w.program
    with s.paso("arrastrar un corte ya aplicado"):
        s.pulsa(program.button._buttons_dict["Original"])
        rows = {i["item_id"]: layer["layer_id"] for layer in w.layers.all() if layer["layer_id"].startswith("trims")
                for i in layer["items"]}
        cut = max((c for c in s.cortes() if c["enabled"] and c["cut_id"] in rows), key=lambda c: c["t_fin"] - c["t_ini"],
                  default=None)
        s.exige(cut, "Ningún corte aplicado está en su carril.")
        before, wanted = activos(), cut["t_ini"] + 0.5
        pixel = tirar(s, rows[cut["cut_id"]], cut["t_ini"], cut["t_fin"], "t_ini", wanted)
        now = next((c for c in s.cortes() if c["cut_id"] == cut["cut_id"]), None)
        s.cerca(now and now["t_ini"], wanted, 1.5 * pixel + 0.002, "Principio del corte aplicado, en trims.json tras arrastrarlo")
        s.igual(now and now["t_fin"], cut["t_fin"], "El otro borde del corte aplicado")
        ver_todo(s)
        s.comprueba(s.ofrece("export") and s.oculto(w.flow.strip.actions["finder"]),
                    "Con un corte cambiado, la franja vuelve a ofrecer «Exportar…»", "«Exportar…»", f"«{s.franja()}»")
        s.pulsa(program.button._buttons_dict["Con cortes"])
        parejo(s, [[p["source_ini"], p["source_fin"]] for p in program.map.pieces],
               [[p["source_ini"], p["source_fin"]] for p in tramos(
                   [[wanted, b] if a == cut["t_ini"] else [a, b] for a, b in before], s.truth["duracion"])],
               1.5 * pixel + 0.002, "Tramos de Con cortes tras arrastrar un corte aplicado")
        s.comando("z")
        s.igual(activos(), before, "Cortes tras deshacer con ⌘Z")


def mirar_render(s, path, pieces, cameras, extent):
    """El vídeo exportado suena como los micros cortados y cada imagen es la de su instante."""
    import medios

    movie = medios.inspeccionar(path)
    s.cerca(movie["duracion"], extent, 0.1, "Duración del render")
    names = [s.archivos()[Path(p.get("source_path") or "").name]["voz"] for p in s.w.info["pistas"]]
    s.igual(len(movie["pistas"]), len(names), "Pistas de audio del render")
    for i, voice in enumerate(names[:len(movie["pistas"])]):
        suena(s, sonido(path, "-map", f"0:a:{i}"), recorta(s.sonidos()[voice], pieces),
              f"Pista {i + 1} del render, con el micro {voice}")
    s.comprueba(movie.get("video"), "El render tiene imagen")
    wrong, shifts = [], []
    for piece, rows in zip(pieces, cameras):
        for a, b, camera in rows:
            for part in (0.25, 0.75) if b - a > 1 else (0.5,) if b - a > 0.3 else ():
                source = a + (b - a) * part
                line = piece["seq_ini"] + source - piece["source_ini"]
                if (found := de_quien(s, fotograma(path, line))) != camera:
                    wrong.append((round(line, 2), found, camera))
                    continue
                late, image = cuadros(path, line)[0]  # El fotograma empezó un poco antes de `line`.
                shifts.append((round(line, 2), instante(s, camera, source + late, image), camera))
    s.igual(wrong, [], "Planos del render con otra cámara (posición, la que sale, la que toca)")
    off = [row for row in shifts if row[1] is None or abs(row[1]) > PICTURE]
    s.comprueba(shifts and not off, f"Imágenes del render a menos de {PICTURE} s de su instante, de {len(shifts)}", "todas", off)
    for camera in sorted({row[2] for row in shifts}):
        mean = np.mean([d for _, d, n in shifts if n == camera and d is not None] or [0])
        s.cerca(mean, 0, CENTERED, f"Desfase medio de la cámara {camera + 1} del render respecto a los micros")
        s.nota(f"La cámara {camera + 1} del render va {mean:+.3f} s de media respecto a los micros")


def saltar_recortes(s):
    """Con «Saltar recortes» marcado, la vista con cortes no salta: su reloj ya no los tiene."""
    w, program = s.w, s.w.program
    if not program.on:
        s.pulsa(program.button._buttons_dict["Con cortes"])
    marked = bool(w.skip_check.get())
    if not marked:
        w.skip_check.select()
    # Un punto del programa cuyo segundo cae, leído como si fuera de Fuente, dentro de un corte aplicado.
    joints = program.map.joints
    found = [j for j in joints if j[0] > 2.2 and any(x < t < y for x, y in w._skip_intervals
                                                    for t in (j[0] + d / 10 for d in range(-18, 17)))]
    if found:
        with s.paso("reproducir con «Saltar recortes» marcado"):
            print("Con «Saltar recortes» marcado:", flush=True)
            reproducir(s, found[0], program.map.pieces, en_programa(s))
    else:
        s.nota("Ninguna unión permite probar «Saltar recortes» en la vista con cortes.")
    if not marked:
        w.skip_check.deselect()


def comparar(s, sequence, pieces, cameras, what):
    """El XML, tramo a tramo y cámara a cámara, con lo que enseña la app y con verdad.json.

    `pieces` son [{seq_ini, seq_fin, source_ini, source_fin}] y `cameras`, las cámaras en antena de cada tramo.
    Devuelve los planos del XML: [(fotograma, final, cámara)]."""
    truth = {Path(row["ruta"]).resolve(): row for row in s.truth["archivos"]}
    end = pieces[-1]["seq_fin"] * FPS
    s.cerca(sequence["duracion"], end, 1.01, f"{what} · duración en fotogramas")
    micros = {p for p, row in truth.items() if row["tipo"] == "micro"}
    s.igual(len(sequence["audio"]), len(micros), f"{what} · pistas de audio")
    s.igual({Path(c.path).resolve() for track in sequence["audio"] for c in track}, micros, f"{what} · archivos de audio")
    pictures = {Path(c.path).resolve() for track in sequence["video"] for c in track}
    s.comprueba(all(truth.get(p, {}).get("tipo") == "camara" for p in pictures), f"{what} · archivos de vídeo",
                "solo las cámaras", sorted(p.name for p in pictures))
    bad = []
    for clip in (c for tracks in (sequence["audio"], sequence["video"]) for track in tracks for c in track):
        row = truth.get(Path(clip.path).resolve())
        if not row:
            continue
        real, used = row["duracion"] * FPS, (clip.end - clip.start) / (row["escala"] or 1)
        if (abs(clip.out - clip.first - used) > 1.01 or not 0 <= clip.first < clip.out <= clip.media
                or max(abs(clip.media - real), abs(clip.total - real)) > 1.01):
            bad.append((*clip[:4], clip.total, clip.media, round(real, 1), Path(clip.path).name))
    s.igual(bad[:4], [], f"{what} · clips con otra salida u otra duración (start, end, in, out, clip, archivo, real)")

    def source(frame):
        """Segundo de Fuente que toca en un fotograma del programa: el tramo empieza donde lo hace en los micros."""
        i = max((i for i, c in enumerate(sequence["audio"][0][:len(pieces)]) if c.start <= frame), default=0)
        return pieces[i]["source_ini"] + (frame - sequence["audio"][0][i].start) / FPS

    for n, track in enumerate(sequence["audio"], 1):
        s.igual(len(track), len(pieces), f"{what} · tramos del micro {n}")
        at = 0
        for clip, piece in zip(track, pieces):
            s.igual(clip.start, at, f"{what} · el micro {n} sigue sin huecos")
            s.cerca(clip.end, piece["seq_fin"] * FPS, 1.01, f"{what} · final del tramo del micro {n}")
            s.cerca(clip.first, piece["source_ini"] * FPS, 1.01, f"{what} · entrada del tramo del micro {n}")
            s.comprueba(clip.on, f"{what} · el micro {n} está activo")
            at = clip.end
        s.igual(at, sequence["duracion"], f"{what} · el micro {n} llega al final")

    shown = sorted((c.start, c.end, n) for n, track in enumerate(sequence["video"]) for c in track if c.on)
    joined = []
    for a, b, n in shown:
        if joined and joined[-1][2] == n and joined[-1][1] == a:
            joined[-1] = (joined[-1][0], b, n)
        else:
            joined.append((a, b, n))
    s.comprueba(joined and joined[0][0] == 0 and joined[-1][1] == sequence["duracion"]
                and all(x[1] == y[0] for x, y in zip(joined, joined[1:])),
                f"{what} · una sola cámara en cada fotograma", "sin huecos ni solapes", joined)
    if cameras is not None:
        wanted = []
        for piece, rows in zip(pieces, cameras):
            for a, b, camera in rows:
                a, b = ((piece["seq_ini"] + t - piece["source_ini"]) * FPS for t in (a, b))
                if wanted and wanted[-1][2] == camera:
                    wanted[-1] = (wanted[-1][0], b, camera)
                elif round(b) > round(a):
                    wanted.append((a, b, camera))
        fine = len(wanted) == len(joined) and all(
            x[2] == y[2] and abs(x[0] - y[0]) <= 1.01 and abs(x[1] - y[1]) <= 1.01 for x, y in zip(joined, wanted))
        s.comprueba(fine, f"{what} · cámaras en antena", [(round(a), round(b), c) for a, b, c in wanted], joined)
    worst = 0.0
    for track in sequence["video"]:
        for clip in track:
            row = truth.get(Path(clip.path).resolve())
            if row and row["tipo"] == "camara":
                should = max(0.0, (source(clip.start) - row["offset"]) / row["escala"] * FPS)
                worst = max(worst, abs(clip.first - should))
                s.cerca(clip.first, should, MARGIN, f"{what} · entrada de {Path(clip.path).name} en el fotograma {clip.start}")
    s.nota(f"{what}: {len(pieces)} tramos, {len(joined)} planos, {sequence['duracion'] / FPS:.1f} s. "
           f"Mayor diferencia de una cámara: {worst:.2f} fotogramas")
    return joined


# ---------------------------------------------------------------- shorts ----
LIMITS = ({"minimum": 1, "maximum": 6, "min_seconds": 4, "max_seconds": 45},
          {"minimum": 2, "maximum": 8, "min_seconds": 6, "max_seconds": 60})  # Con los medios cortos y con los largos.


def abrir_shorts(s):
    """La ventana de shorts sobre el episodio ya cortado."""
    s.abrir_listo()
    s.exige(s.cortes() and not s.w.codex.review.pending, "El proyecto preparado no tiene los cortes aplicados.")
    s.fake.gone = quitados(s)  # Si la IA vuelve a oír lo cortado, no entiende la petición.
    controller = s.w.shorts
    with s.paso("abrir la ventana de shorts"):
        controller.open()
        s.hasta(lambda: controller.window and controller.catalog(), 20, "los modelos de la cuenta")
        s.gira(0.3)
    return controller, controller.window


def shorts_cierre(s):
    """10 y 4. La app se cierra a mitad de la búsqueda, con la segunda consulta en marcha."""
    controller, window = abrir_shorts(s)
    for key, value in LIMITS[s.full].items():
        window.fields[key].delete(0, "end")
        window.fields[key].insert(0, str(value))
    s.fake.answer("shorts_explore", functools.partial(con_dos_tramos, s), times=None)
    s.pulsa(window.search)
    s.hasta(lambda: controller.snapshot()["state"] == "searching", 10, "la búsqueda en marcha")
    s.hasta(lambda: len(s.fake.calls) > 1 or not controller.job, 60, "la segunda consulta de la búsqueda")
    s.gira(0.4)
    s.exige(controller.job and s.fake.calls[0]["answer"] and not s.fake.calls[-1]["answer"],
            "La búsqueda de shorts terminó antes de poder cerrar la app a la mitad.")
    s.state["contestado"] = [c["prompt"] for c in s.fake.calls if c["answer"]]
    peticiones(s)
    s.cerrar(working=True)


def shorts(s):
    """10. Continuar la búsqueda, armado, ajuste, vuelta, exportación y aviso de que el episodio cambió."""
    controller, window = abrir_shorts(s)
    w, limits = s.w, LIMITS[s.full]
    s.igual(s.fake.calls, [], "Consultas a la IA al reabrir, antes de continuar la búsqueda")
    follow = s.boton(window, "Continuar")
    s.exige(follow, "La ventana de shorts no ofrece «Continuar» tras cerrar la app a mitad de la búsqueda.")
    with s.paso("continuar la búsqueda de shorts"):
        s.fake.delay = 0.2
        s.pulsa(follow)
        s.hasta(lambda: controller.snapshot()["state"] == "searching", 10, "la búsqueda en marcha")
        s.hasta(lambda: s.libre() and not controller.job, 180, "el final de la búsqueda")
    state = controller.snapshot()
    s.igual(state["error"], "", "Error de la búsqueda")
    s.exige(state["shorts"], "La búsqueda terminó sin ningún short. "
            + str({k: state[k] for k in ("summary", "shortfall", "notice")}))
    kinds = [c["kind"] for c in s.fake.calls]
    s.igual([c["kind"] for c in s.fake.calls if c["prompt"] in s.state["contestado"]], [],
            "Consultas ya contestadas que se repiten al continuar")
    s.comprueba("shorts_explore" not in kinds and "shorts_blind" in kinds, "Consultas al continuar la búsqueda",
                "shorts_blind, y shorts_explore no", kinds)
    s.igual({(c["agent"], c["model"], c["effort"]) for c in s.fake.calls if c["kind"].startswith("shorts")},
            {("claude", "claude-opus-5-6", "high")}, "Agente, modelo y razonamiento de los shorts")
    peticiones(s)
    temas(s, state["shorts"])
    s.comprueba(any(len(r["segments"]) > 1 for r in state["shorts"]), "Un short une varios tramos", "alguno con dos tramos",
                [len(r["segments"]) for r in state["shorts"]])
    for short in state["shorts"]:
        s.comprueba(limits["min_seconds"] - 0.05 <= short["seconds"] <= limits["max_seconds"] + 0.05,
                    f"Duración de «{short['title']}»", f"{limits['min_seconds']}–{limits['max_seconds']} s",
                    short["seconds"])
        for a, b, _ in short["pieces"]:
            for x, y in w._skip_intervals:
                s.comprueba(not pisan(a, b, x, y, 0.001), f"«{short['title']}» no recupera lo cortado", "0 s",
                            f"{pisan(a, b, x, y):.2f} s de {x:.2f}–{y:.2f}")

    ajustar_short(s, window)
    rows = controller.snapshot()["shorts"]
    if len(rows) > 1:
        window._pick(rows[-1]["short_id"])
        s.pulsa(window.discard)
    window._pick(rows[0]["short_id"])
    s.pulsa(window.accept)
    s.igual(controller.snapshot()["shorts"][0]["state"], "accepted", "Estado del short aceptado")
    exportar_shorts(s, window, mirar_shorts(s, window))
    cambiar_episodio(s, window)
    s.state["shorts"] = controller.snapshot()["shorts"]
    s.comprueba(w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def peticiones(s):
    """La IA que busca shorts lee el episodio ya cortado: todas sus palabras y nada de lo que se quitó."""
    cuts, words = s.w._skip_intervals, sorted((w for track in s.w.voices.master["tracks"].values() for w in track["words"]),
                                              key=lambda w: w["t_ini"])

    def cut(word):
        return any(x <= (word["t_ini"] + word["t_fin"]) / 2 < y for x, y in cuts)

    def grams(rows):  # Cinco palabras seguidas: menos pueden salir también en las instrucciones.
        said = [plain for w in rows for plain in palabras(w["text"])]
        return {" ".join(said[i:i + 5]) for i in range(len(said) - 4)}
    gone = [[w for w in words if x <= (w["t_ini"] + w["t_fin"]) / 2 < y] for x, y in cuts]
    own = set().union(*map(grams, gone)) - grams([w for w in words if not cut(w)])
    s.exige(own, "Los cortes aplicados no quitan ninguna palabra y no se puede probar lo que lee la IA.")
    numbers = set()
    for call in (c for c in s.fake.calls if c["kind"].startswith("shorts")):
        text = " ".join(palabras(re.sub(r"(?<!\S)\d+:|\[[^\]\n]*\]", " ", call["prompt"])))
        back = sorted(g for g in own if f" {g} " in f" {text} ")
        s.igual(back[:5], [], f"Palabras ya cortadas en la consulta {call['kind']}")
        if call["kind"] == "shorts_explore":
            numbers |= {int(n) for n in re.findall(r"(?<!\S)(\d+):\S", call["prompt"])}
    if numbers:  # Una palabra que cae justo en un corte puede contarse a un lado o al otro.
        s.cerca(len(numbers), sum(not cut(w) for w in words), len(cuts), "Palabras del episodio cortado que lee la IA")


def temas(s, rows):
    """Los shorts salen de la anécdota, la opinión y la respuesta corta."""
    ranges = {}
    for phrase in s.truth["frases"]:
        a, b = ranges.get(phrase["tema"], (phrase["ini"], phrase["fin"]))
        ranges[phrase["tema"]] = min(a, phrase["ini"]), max(b, phrase["fin"])
    found = set()
    for short in rows:
        shared = {t: sum(pisan(a, b, *r) for a, b, _ in short["pieces"]) for t, r in ranges.items()}
        topic = max(shared, key=shared.get)
        found.add(topic)
        s.nota(f"Short «{short['title']}» · {short['seconds']:.1f} s · {len(short['pieces'])} tramos · {topic}")
    s.comprueba(found & {"anecdota", "opinion", "respuesta_corta"}, "Temas de los shorts",
                "la anécdota, la opinión o la respuesta corta", sorted(found))


def ajustar_short(s, window):
    """Arma el short en el timeline, mueve un borde con el ratón, lo deshace, lo rehace y vuelve."""
    w, ed, controller = s.w, s.ed, s.w.shorts
    if w.program.on:
        s.pulsa(w.program.button._buttons_dict["Original"])
    s.encuadra(20, 50)
    ed._set_playhead(31.0)
    before = w.montage.mode, ed.t_play, [round(v, 3) for v in ed.view], w.program.on
    own = json.dumps(w.montage.own)
    row = max(controller.snapshot()["shorts"], key=lambda r: r["seconds"])
    with s.paso("armar, ajustar y cerrar un short"):
        window._pick(row["short_id"])
        s.pulsa(window.see)
        s.gira(0.3)
        s.igual(controller.opened, row["short_id"], "Short abierto en el timeline")
        s.igual(w.montage.mode, "montage", "Vista con un short abierto")
        s.cerca(ed._dur(), row["seconds"], 0.05, "Duración del timeline con el short")
        clips = sorted(w.montage.doc["clips"], key=lambda c: c["seq_ini"])
        s.igual([[c["source_ini"], c["source_fin"]] for c in clips], [[a, b] for a, b, _ in row["pieces"]],
                "Tramos en el timeline")

        last = clips[-1]
        g, trim = s.encuadra(0, ed._dur()), min(0.8, (last["source_fin"] - last["source_ini"]) / 3)
        y = w.montage._lane_y[last["track_id"]] + w.montage.lane_height / 2
        snap, w.montage.snap = w.montage.snap, False
        edge = ed._t2x(last["seq_ini"] + last["source_fin"] - last["source_ini"], g)
        s.arrastra(edge - 1, edge - 1 - trim * g[1] / ed.view[1], y)
        w.montage.snap = snap
        new = next(r for r in controller.snapshot()["shorts"] if r["short_id"] == row["short_id"])
        s.cerca(new["seconds"], row["seconds"] - trim, 3 * ed.view[1] / g[1] + 0.01,
                "Duración del short tras arrastrar su final")
        disk = leer(s.sequence / "editorial" / "views" / "shorts.json") or {"shorts": []}
        saved = next((r for r in disk["shorts"] if r["short_id"] == row["short_id"]), None)
        s.igual(saved and saved["segments"], new["segments"], "Tramos del short en shorts.json")
        ed.ejecutar("edit.undo")
        s.gira(0.2)
        undone = next(r for r in controller.snapshot()["shorts"] if r["short_id"] == row["short_id"])
        s.igual(undone["pieces"], row["pieces"], "Tramos del short al deshacer")
        ed.ejecutar("edit.redo")
        s.gira(0.2)
        redone = next(r for r in controller.snapshot()["shorts"] if r["short_id"] == row["short_id"])
        s.igual(redone["pieces"], new["pieces"], "Tramos del short al rehacer")
        window._escape()
        s.gira(0.3)
    after = w.montage.mode, ed.t_play, [round(v, 3) for v in ed.view], w.program.on
    s.igual(controller.opened, None, "Short abierto tras volver")
    s.igual(after, before, "Vista, cabezal y zoom al cerrar el short")
    s.igual(json.dumps(w.montage.own), own, "El Montaje de la persona no cambia")
    s.igual([[c["t_ini"], c["t_fin"]] for c in s.cortes()], [[c["t_ini"], c["t_fin"]] for c in w.trims["cuts"]],
            "Los cortes del episodio no cambian al ajustar un short")


def con_dos_tramos(s, prompt):
    """La respuesta de siempre, pero la anécdota se salta una frase de en medio y queda en dos tramos.

    La consulta siguiente ya no contesta, para cerrar la app con ella a medias."""
    answer = s.fake.reply("shorts_explore", prompt)
    s.fake.delay = 60
    said = {int(n): word for n, word in re.findall(r"(?<!\S)(\d+):(\S+)", prompt)}
    for row in answer["candidates"]:
        first, last = row["segments"][0]["first"], row["segments"][-1]["last"]
        ends = [n for n in range(first, last) if said.get(n, "").endswith((".", "?", "!"))]
        if len(row["segments"]) == 1 and len(ends) >= 4:
            k = len(ends) // 2
            row["segments"] = [{"first": first, "last": ends[k - 1], "role": "Historia"},
                               {"first": ends[k] + 1, "last": last, "role": "Remate"}]
            break
    return answer


def mirar_shorts(s, window):
    """{short: [(segundo, cámara)]} de lo que enseña el monitor con cada short abierto. El de varios tramos se reproduce."""
    ed, controller, shown, played = s.ed, s.w.shorts, {}, False
    with s.paso("mirar cada short en el monitor"):
        for row in [r for r in controller.snapshot()["shorts"] if r["state"] != "disabled"]:
            window._pick(row["short_id"])
            s.pulsa(window.see)
            s.gira(0.3)
            s.igual(controller.opened, row["short_id"], "Short abierto en el timeline")
            rows = shown[row["short_id"]] = []
            for k in range(int(ed._dur() / 0.12)):
                ed._set_playhead((k + 0.5) * 0.12)
                rows.append((ed.t_play, (ed._program or ed.info)["sequence"]["camera"]))
                if k % 10 == 0:
                    s.gira()
            pieces = [dict(p) for p in ed.mapa_tiempo.pieces]
            if len(pieces) > 1 and not played:
                played = True
                x, y = pieces[:2]
                reproducir(s, (x["seq_fin"], x["source_fin"], y["source_ini"]), pieces,
                           lambda line, rows=rows: min(rows, key=lambda r: abs(r[0] - line))[1],
                           before=min(2.0, x["seq_fin"] - 0.1), after=min(1.8, y["seq_fin"] - y["seq_ini"] - 0.3))
            window._escape()
            s.gira(0.3)
    s.comprueba(played, "Se reproduce un short de varios tramos")
    s.comprueba(any(len({c for _, c in rows}) > 1 for rows in shown.values()), "Algún short cambia de cámara en el monitor")
    return shown


def exportar_shorts(s, window, shown):
    controller = s.w.shorts
    with s.paso("exportar los shorts"):
        s.pulsa(window.export_button)
        s.listo(lambda: not controller.job and controller.snapshot()["exported"], 60, "los shorts exportados")
    state = controller.snapshot()
    folder = Path(state["exported"]["folder"])
    s.igual(folder, s.folder / "Exports" / "Shorts", "Carpeta de los shorts")
    s.igual(state["exported"]["warnings"], [], "Avisos de la exportación")
    rows = [r for r in state["shorts"] if r["state"] != "disabled"]
    sequences = leer_xml(folder / "Shorts.xml")
    s.igual(len(sequences), len(rows), "Secuencias de Shorts.xml, una por short sin descartar")
    captions = {d["short_id"]: d for p in folder.glob("*.json") if (d := leer(p) or {}).get("schema") == "shorts-captions/1"}
    s.igual(sorted(captions), sorted(r["short_id"] for r in rows), "Archivos de subtítulos, uno por short")
    for row, sequence in zip(rows, sequences):
        pieces, at = [], 0.0
        for a, b, _ in row["pieces"]:
            pieces.append({"seq_ini": at, "seq_fin": at + b - a, "source_ini": a, "source_fin": b})
            at += b - a
        s.comprueba(row["title"][:20] in sequence["nombre"], "Nombre de la secuencia", row["title"], sequence["nombre"])
        shots = comparar(s, sequence, pieces, None, f"Short «{row['title']}»")
        wrong = [(round(t, 2), camera, [n for a, b, n in shots if a <= t * FPS < b]) for t, camera in shown[row["short_id"]]
                 if not any(a - 1.5 <= t * FPS <= b + 1.5 and n == camera for a, b, n in shots)]
        s.igual(wrong[:6], [], f"Cámaras de «{row['title']}» en el XML que no son las del monitor (segundo, monitor, XML)")
        if row["short_id"] in captions:
            subtitulos(s, row, captions[row["short_id"]], sequence)


def subtitulos(s, row, doc, sequence):
    """Lo que se lee en el .json es lo que se dice, en su orden, y suena donde dice, según el XML del short y verdad.json."""
    import premiere_json

    name, blocks, total = row["title"], doc["blocks"], doc["duration_seconds"]
    s.cerca(total, sequence["duracion"] / FPS, 1.01 / FPS, f"Duración de los subtítulos de «{name}»")
    words = [w for block in blocks for w in block["words"]]
    s.exige(words, f"El short «{name}» no tiene ninguna palabra.")
    s.igual([[x["source_start"], x["source_end"]] for x in doc["segments"]], [[a, b] for a, b, _ in row["pieces"]],
            f"Tramos de los subtítulos de «{name}»")
    s.igual([w["short_start"] for w in words], sorted(w["short_start"] for w in words), f"Orden de los subtítulos de «{name}»")
    ids = [(w["track_id"], w["word_id"]) for w in words]
    said_at = {w["word_id"]: w["t_ini"] for w in premiere_json.spoken(s.w.layers.store.master).rows}
    s.igual(sorted({x for x in ids if ids.count(x) > 1}), [], f"Palabras repetidas en los subtítulos de «{name}»")
    s.igual([(w["text"], w["short_start"], w["short_end"]) for w in words if w["short_end"] - w["short_start"] > WORD_LONG], [],
            f"Palabras de «{name}» de más de {WORD_LONG} s")
    s.igual([(w["text"], w["start"]) for w in words if not habla(s, s.micro(w["track_id"]), w["start"], w["end"])], [],
            f"Palabras de «{name}» de alguien que calla")

    # Lo que se enseña son los bloques: su texto y sus tiempos.
    bad = []
    for block, following in zip(blocks, [*blocks[1:], None]):
        segment = doc["segments"][block["segment_index"] - 1]
        until = {following["start"] if following else total, segment["end"]}
        first, said = block["words"][0]["short_start"], " ".join(w["text"] for w in block["words"])
        if block["text"].split() != said.split() or abs(block["start"] - first) > 0.005 or min(abs(block["end"] - t) for t in until) > 0.006:
            bad.append((block["start"], block["end"], block["text"], first, sorted(until), said))
    s.igual(bad[:4], [], f"Bloques de «{name}» con otro texto u otros tiempos que sus palabras "
            "(empieza, acaba, texto, y lo que toca)")

    for word in words:
        # El micro del XML, en ese segundo del short, está justo en el segundo de Fuente de la palabra.
        # En una unión valen los dos tramos, por el redondeo a fotogramas.
        at = word["short_start"] * FPS
        places = [(c.first + at - c.start) / FPS for c in sequence["audio"][0] if c.start - 1 <= at <= c.end + 1]
        heard = min(places, key=lambda t: abs(t - word["start"]), default=None)
        s.cerca(heard, word["start"], MARGIN / FPS, f"«{word['text']}» en el XML del short")

    checked, off = 0, []
    for segment in doc["segments"]:
        a, b = segment["source_start"], segment["source_end"]
        for phrase in s.truth["frases"]:
            x, y = max(a, phrase["ini"]), min(b, phrase["fin"])
            if y - x < 0.3:
                continue
            said = [w for w in words if s.micro(w["track_id"]) == phrase["voz"] and a - 0.05 <= w["start"] < b
                    and phrase["ini"] - 0.35 <= said_at[w["word_id"]] < phrase["fin"] - 0.02]
            text = " ".join(w["text"] for w in said)
            if x > phrase["ini"] + 0.05 or y < phrase["fin"] - 0.05:  # Solo un trozo de la frase.
                want, got, share = palabras(phrase["texto"]), palabras(text), (y - x) / (phrase["fin"] - phrase["ini"])
                same = sum(m.size for m in difflib.SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks())
                if same < 0.6 * len(got) or abs(len(got) - share * len(want)) > 2 + 0.25 * len(want):
                    off.append((phrase["id"], f"trozo del {share:.0%}", text[:60]))
                continue
            checked += 1
            if parecido(text, phrase["texto"]) < 0.6:
                off.append((phrase["id"], "texto", text[:60]))
                continue
            starts, ends = (segment["start"] + phrase[k] - a for k in ("ini", "fin"))
            # Lo que se dice a la vez se lee seguido: cada voz cede a la otra, como mucho, lo que se pisan.
            crossed = sum(pisan(p["ini"], p["fin"], phrase["ini"], phrase["fin"])
                          for p in s.truth["frases"] if p["voz"] != phrase["voz"])
            if (abs(said[0]["short_start"] - starts) > WORD_START + crossed
                    or abs(said[-1]["short_end"] - ends) > WORD_END + crossed):
                off.append((phrase["id"], round(said[0]["short_start"] - starts, 2), round(said[-1]["short_end"] - ends, 2)))
    s.comprueba(checked, f"Alguna frase entera de «{name}» que comprobar", "al menos una", "ninguna")
    s.comprueba(len(off) <= (0.1 * checked if s.full else 0), f"Frases de «{name}» con sus subtítulos en la voz "
                f"(± {WORD_START} s al empezar y {WORD_END} s al terminar)", "todas", off)
    s.nota(f"«{name}»: {len(words)} palabras y {checked} frases enteras en su sitio" + (f", fuera {off}" if off else ""))


def cambiar_episodio(s, window):
    """Un corte del episodio cambia: los shorts lo avisan, no se exportan sin preguntar y se actualizan."""
    w, ed, controller = s.w, s.ed, s.w.shorts
    lane = next(layer for layer in w.layers.all() if layer["layer_id"].startswith("trims") and layer["items"]) \
        if any(layer["layer_id"].startswith("trims") for layer in w.layers.all()) else None
    cuts = [c for c in s.cortes() if c["enabled"]]
    spans = [(a, b) for r in controller.snapshot()["shorts"] for x in r["segments"] for a, b in [(x["t_ini"], x["t_fin"])]]
    cut = max(cuts, key=lambda c: (any(pisan(c["t_ini"], c["t_fin"], a, b) for a, b in spans), c["t_fin"] - c["t_ini"]))
    with s.paso("cambiar un corte del episodio"):
        if lane:
            w.layers.select([(lane["layer_id"], cut["cut_id"], 0)])
        s.exige(lane and w.layers.selected_items(), "No se puede seleccionar el corte en su carril.")
        ed.ejecutar("edit.toggle")
        s.gira(0.8)
        s.comprueba(not next(c for c in s.cortes() if c["cut_id"] == cut["cut_id"])["enabled"],
                    "El corte del episodio se desactiva")
        s.comprueba(controller.stale, "Los shorts saben que el episodio cambió")
        texts = [text for text in s.textos(window) if text]
        s.comprueba(any("El episodio cambió" in text for text in texts), "Aviso de la ventana de shorts",
                    "«El episodio cambió…»", texts[:12])
        s.responde("askyesno", False)
        s.pulsa(window.export_button)
        s.comprueba(controller.stale and not controller.job, "Exportar pregunta antes y, si se dice que no, no exporta")
        update = s.boton(window, "Actualizar")
        s.exige(update, "La ventana de shorts no enseña el botón «Actualizar».")
        s.pulsa(update)
        s.gira(0.3)
    s.comprueba(not controller.stale, "«Actualizar» pone los shorts al día")
    touched = any(pisan(cut["t_ini"], cut["t_fin"], a, b) > 0.05 for a, b in spans)
    noticed = [r["title"] for r in controller.snapshot()["shorts"] if r["notice"]]
    s.comprueba(bool(noticed) == touched, "Shorts con aviso tras actualizar", "alguno" if touched else "ninguno", noticed)


def shorts_reabrir(s):
    """Los shorts siguen ahí al volver a abrir."""
    s.abrir_listo()
    s.igual(s.w.shorts.snapshot()["shorts"], s.state["shorts"], "Shorts al reabrir")
    s.comprueba(not s.w.shorts.stale, "Los shorts siguen al día al reabrir")
    s.igual(s.fake.calls, [], "Consultas a la IA al reabrir")
    s.cerrar()


# ---------------------------------------------------------------- partes ----
# parte: (sesiones, copia de la que parte, copia que deja)
PARTS = {
    "directo": ((directo,), None, "listo"),
    "cierres": ((cierre_sincronia, cierre_transcripcion, cierre_pausas, cierre_propuesta, cierre_fallos, cierre_camaras),
                None, None),
    "suelto": ((suelto,), None, None),
    "partidos": ((partidos, partidos_reabrir), None, None),
    "anadido": ((mudo, anadir, anadido), None, None),
    "antes": ((tarde, antes, antes_seguir), None, None),
    "pausas": ((pausas,), "listo", None),
    "revision": ((revisar, reabrir), "listo", "revisado"),
    "mano": ((a_mano, otro_ritmo, otra_propuesta), "listo", None),
    "vista": ((vista,), "listo", None),
    "exportar": ((exportar,), "revisado", "aplicado"),
    "shorts": ((shorts_cierre, shorts, shorts_reabrir), "aplicado", None),
}
MADE_BY = {"listo": "directo", "revisado": "revision", "aplicado": "exportar"}
SESSIONS = {fn.__name__: fn for sessions, *_ in PARTS.values() for fn in sessions}


def copiar(source, target):
    """Copia un proyecto entero. En APFS no ocupa ni tarda."""
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/bin/cp", "-Rc", str(source), str(target)], check=True)


def lanzar(part, order, limit):
    """Una sesión de la app en su propio proceso, con su propio grupo. Devuelve su resultado."""
    logs, name = Path(order["logs"]), order["session"]
    request, log = logs / f"{part}-{name}-encargo.json", logs / f"{part}-{name}.log"
    result = logs / f"{part}-{name}.json"
    result.unlink(missing_ok=True)
    anotar(request, order)
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "SDL_AUDIODRIVER": "dummy", "PYTHONUNBUFFERED": "1"}
    start = time.monotonic()
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--sesion", str(request)],
                                   stdout=stream, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            code = process.wait(limit)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            code = "límite de tiempo" if isinstance(error, subprocess.TimeoutExpired) else "interrumpido"
    end = time.monotonic() + 4
    while (left := procesos("pgid", process.pid)) and time.monotonic() < end:
        time.sleep(0.1)
    data = leer(result) or {"failures": [f"La sesión no llegó a escribir su resultado. Mira {log}"], "checks": 0,
                            "times": [], "notes": [], "state": order["state"]}
    killed = data.get("matada") and code == -signal.SIGKILL  # Lo pidió el ensayo.
    if code not in (0, 1) and not killed:
        data["failures"].append(f"El proceso de la app terminó mal: {code}. Mira {log}")
    if left:
        if not killed:  # Quien muere de golpe no puede despedir a nadie.
            data["failures"].append(f"Procesos que sobreviven a la app: esperaba ninguno y salió {left}")
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    data["seconds"] = round(time.monotonic() - start, 1)
    return data


def guardar(s, **more):
    """El resultado de la sesión, para el proceso que la lanzó."""
    failures = s.failures + [text for text in (*s.errors, *s.loose) if not any(text in f or repr(text) in f for f in s.failures)]
    anotar(Path(s.order["logs"]) / f"{s.order['part']}-{s.name}.json",
           {"failures": failures, "checks": s.checks, "times": s.times, "notes": s.notes, "state": s.state, **more})
    return failures


def sesion(request):
    """Dentro del proceso de la app."""
    order = leer(request)
    s = Sesion(order["session"], order)
    try:
        SESSIONS[s.name](s)
    except BaseException as error:
        traceback.print_exc()
        s.failures.append(str(error) if isinstance(error, AssertionError) else traceback.format_exc(limit=-4))
        s.answers.clear()
        if s.app:
            with contextlib.suppress(Exception):
                s.cerrar(working=True)
    failures = guardar(s)
    with contextlib.suppress(Exception):
        s._stack.close()
    return 1 if failures else 0


def main():
    base = Path(tempfile.gettempdir()) / "transcriptor-ensayo-episodio"
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--full", action="store_true", help="usa los medios largos")
    parser.add_argument("--only", default="", help="partes separadas por comas: " + ", ".join(PARTS))
    parser.add_argument("--media", type=Path, default=base / "medios", help="carpeta de caché de los medios")
    parser.add_argument("--logs", type=Path, default=base / "registros", help="carpeta de los registros")
    parser.add_argument("--work", type=Path, default=base / "trabajo", help="carpeta de los proyectos y sus copias")
    parser.add_argument("--model", default=MODEL, help="modelo de Whisper, de los que ya están descargados")
    parser.add_argument("--fresh", action="store_true", help="olvida los proyectos ya preparados")
    parser.add_argument("--sesion", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sesion:
        return sesion(args.sesion)
    chosen = [p.strip() for p in args.only.split(",") if p.strip()] or list(PARTS)
    unknown = [p for p in chosen if p not in PARTS]
    if unknown:
        parser.error(f"No existe la parte {', '.join(unknown)}. Las hay: {', '.join(PARTS)}.")
    size = "largo" if args.full else "corto"
    made = size if args.model == MODEL else f"{size}-{args.model}"  # Un proyecto de otro modelo no se reutiliza.
    media, logs, work = (p.expanduser().resolve() / name for p, name in
                         ((args.media, size), (args.logs, made), (args.work, made)))
    for folder in (media, logs, work):
        if folder.is_relative_to(REPO):
            parser.error(f"{folder} está dentro del repositorio.")
        folder.mkdir(parents=True, exist_ok=True)
    if args.fresh:
        shutil.rmtree(work)
        work.mkdir()

    def say(text):
        print(text, file=sys.stderr, flush=True)

    from tools import episode_media

    start = time.monotonic()
    episode_media.build(media, quick=not args.full)
    short = media.with_name("corto")  # Los casos sueltos se recortan siempre de los medios cortos.
    if {"partidos", "anadido", "antes"} & set(chosen):
        episode_media.cases(short, episode_media.build(short, quick=True))
    say(f"{time.monotonic() - start:7.1f} s · medios en {media}")
    # Una parte que necesita una copia que no existe la prepara antes.
    order = []
    for part in chosen:
        need = PARTS[part][1]
        while need and not (work / need).is_dir() and MADE_BY[need] not in order:
            order.insert(0, MADE_BY[need])
            need = PARTS[MADE_BY[need]][1]
        if part not in order:
            order.append(part)
    order.sort(key=list(PARTS).index)

    failed, checks, spent = [], 0, {}
    for part in order:
        sessions, needs, leaves = PARTS[part]
        folder, state = work / part / "Episodio", {}
        # El proyecto guarda rutas, así que cada copia vuelve siempre a la carpeta en la que nació.
        if needs or leaves:
            folder = work / "Episodio"
        for stale in (*logs.glob(f"{part}-*"), work / f"{part}-estado"):
            shutil.rmtree(stale) if stale.is_dir() else stale.unlink(missing_ok=True)
        if needs and not (work / needs).is_dir():
            failed.append(part)
            say(f"\n{part} · no se puede probar: falta el proyecto que deja «{MADE_BY[needs]}»")
            continue
        shutil.rmtree(folder, ignore_errors=True)
        folder.parent.mkdir(parents=True, exist_ok=True)
        if needs:
            copiar(work / needs, folder)
        say(f"\n{part}")
        begun, fine = time.monotonic(), True
        for fn in sessions:
            data = lanzar(part, {"part": part, "session": fn.__name__, "full": args.full, "model": args.model,
                                 "truth": str(media / "verdad.json"), "cases": str(short), "logs": str(logs), "work": str(work),
                                 "project": str(folder), "state": state,
                                 "state_dir": str(work / f"{part}-estado")}, 3600 if args.full else 1200)
            state, checks = data["state"], checks + data["checks"]
            say(f"{data['seconds']:7.1f} s · {fn.__name__} · {data['checks']} comprobaciones, {len(data['failures'])} fallos")
            for name, seconds in data["times"]:
                say(f"          {seconds:7.1f} s · {name}")
            for text in data["notes"]:
                say("          · " + text)
            for text in data["failures"]:
                say("     FALLO  " + text.strip().replace("\n", "\n            "))
            if data["failures"]:
                fine = False
                if fn is not sessions[-1] and any("no llegó" in f or "Traceback" in f for f in data["failures"]):
                    break
        spent[part] = round(time.monotonic() - begun, 1)
        if leaves and (fine or (folder / "Sequences").is_dir()):
            copiar(folder, work / leaves)
        if not fine:
            failed.append(part)
    if failed:
        say(f"\nFallan: {', '.join(failed)}. Registros en {logs}")
        return 1
    print(f"EPISODIO OK · {checks} comprobaciones · " + " · ".join(f"{p} {t:.0f} s" for p, t in spent.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
