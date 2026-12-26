"""One question: who appears in each camera, with a picture of each one.

It is asked only when the picture does not make it certain. The pictures are read in a thread that
knows nothing about Tk, so closing the window or the app in the middle leaves nothing behind."""

from __future__ import annotations

import math
import queue
import threading

import customtkinter as ctk

import media_sequence as seq
from angles_control import color
from angles_window import BACK, BUTTON, CARD, FAINT, PANEL, TEXT, join, microphone
from cameras_ui import MUTED, WARNING
from editorial_layers import clock

PICTURE = 300  # Width of a picture, in points.
PRIVATE = "Las imágenes se leen en este Mac y no salen de él."


def moments(camera, evidence, length, count=6):
    """[(time, voice or None)] to look at: where someone speaks if it is known, or spread over the recording."""
    known = [(float(t), voice) for t, voice in (evidence or {}).get("moments") or ()]
    if known:
        return known
    spans = [(max(0.0, a), min(length, b)) for _, a, b in seq.spans(camera["parts"])]
    spans = [(a, b) for a, b in spans if b > a] or [(0.0, length)]
    return [(a + (b - a) * (n + 0.5) / count, None) for n in range(count)
            for a, b in [spans[n * len(spans) // count]]]


def _reader(jobs, results, stop):
    """Read the pictures that are asked for until the window closes."""
    import camera_people

    while (job := jobs.get()) and not stop.is_set():
        index, turn, camera, t = job
        try:
            image = camera_people.still(camera, t, stop.is_set, 2 * PICTURE)
        except Exception:
            image = None  # A camera that cannot be read is still worth asking about.
        results.put((index, turn, image))


class CameraQuestion(ctk.CTkToplevel):
    """`guess` is what `camera_people.deduce` returned, or only the list of voices of each camera.

    `on_answer` receives once [[voice id…]…], or None if the user closes or prefers not to say. It is
    not called when the app itself destroys the window."""

    def __init__(self, parent, info, voices, guess, on_answer):
        super().__init__(parent, fg_color=BACK)
        guess = guess if isinstance(guess, dict) else {"cameras": guess or []}
        self.cameras, self.voices, self.on_answer = info["videos"], list(voices), on_answer
        self.names = {row["id"]: row["label"] for row in self.voices}
        evidence = {row["camera"]: row for row in guess.get("evidence") or ()}
        self.moments = [moments(camera, evidence.get(i), info["duracion"]) for i, camera in enumerate(self.cameras)]
        self.turns = [0] * len(self.cameras)
        self.closed, self._timer, self._raised = False, None, False
        self._jobs, self._results, self._stop = queue.Queue(), queue.Queue(), threading.Event()
        self.title("¿Quién sale en cada cámara?")
        self.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.bind("<Escape>", lambda _e: self.dismiss())
        self._build(guess)
        self._changed()
        threading.Thread(target=_reader, args=(self._jobs, self._results, self._stop), name="preguntar-camaras",
                         daemon=True).start()
        for i in range(len(self.cameras)):
            self._ask(i)
        self._timer = self.after(60, self._collect)

    # ---- layout ----
    def _build(self, guess):
        k = ctk.ScalingTracker.get_window_scaling(self)
        wide, tall = self.winfo_screenwidth() / k - 90, self.winfo_screenheight() / k - 330
        columns = max(1, min(len(self.cameras), 3, int(wide // (PICTURE + 38))))
        if len(self.cameras) == 4:
            columns = min(columns, 2)
        rows = math.ceil(len(self.cameras) / columns)
        width = columns * (PICTURE + 38)
        room = max(420, width - 20)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(14, 8))
        ctk.CTkLabel(head, text="¿Quién sale en cada cámara?", font=ctk.CTkFont(size=17, weight="bold")).pack(anchor="w")
        why = " ".join(filter(None, (guess.get("why"), "Marca quién aparece en cada imagen.")))
        ctk.CTkLabel(head, text=why, text_color=MUTED, justify="left", wraplength=room).pack(anchor="w", pady=(2, 0))

        # The bottom is packed first: on a small screen, the cards give way.
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(side="bottom", fill="x", padx=18, pady=(4, 14))
        self.accept_button = ctk.CTkButton(foot, text="Usar estas cámaras", width=150, command=self.accept)
        self.accept_button.pack(side="right")
        ctk.CTkButton(foot, text="Ahora no", width=90, fg_color=BUTTON, command=self.dismiss).pack(side="right", padx=8)
        ctk.CTkLabel(foot, text=PRIVATE, text_color=FAINT, font=ctk.CTkFont(size=11), justify="left", anchor="w",
                     wraplength=max(150, room - 270)).pack(side="left")
        self.warning = ctk.CTkLabel(self, text="", text_color=WARNING, justify="left", anchor="w", wraplength=room)
        self.warning.pack(side="bottom", fill="x", padx=18)

        needed = rows * (PICTURE * 9 / 16 + 116 + 28 * len(self.voices))
        bench = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=8) if needed <= tall else ctk.CTkScrollableFrame(
            self, fg_color=PANEL, corner_radius=8, width=width, height=max(260, tall))
        bench.pack(fill="both", expand=True, padx=14)
        for column in range(columns):
            bench.grid_columnconfigure(column, weight=1)
        self.pictures, self.captions, self.marks = [], [], []
        proposed = guess["cameras"] + [[]] * len(self.cameras)
        for i, camera in enumerate(self.cameras):
            self._card(bench, i, camera, proposed[i]).grid(row=i // columns, column=i % columns, padx=7, pady=7,
                                                          sticky="nsew")
        self.resizable(False, False)

    def _card(self, bench, i, camera, proposed):
        card = ctk.CTkFrame(bench, fg_color=CARD, corner_radius=8)
        title = ctk.CTkFrame(card, fg_color="transparent")
        title.pack(fill="x", padx=10, pady=(8, 4))
        ctk.CTkFrame(title, width=10, height=10, corner_radius=5, fg_color=color(i)).pack(side="left", padx=(0, 7))
        ctk.CTkLabel(title, text=f"Cámara {i + 1}", height=20, font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        file = camera["label"] if len(camera["label"]) <= 26 else camera["label"][:25] + "…"
        ctk.CTkLabel(title, text=file, height=20, text_color=FAINT, font=ctk.CTkFont(size=11)).pack(side="right")
        picture = ctk.CTkLabel(card, text="", text_color=MUTED, width=PICTURE, height=round(PICTURE * 9 / 16),
                               fg_color="black", corner_radius=0)
        picture.pack(padx=10)
        below = ctk.CTkFrame(card, fg_color="transparent")
        below.pack(fill="x", padx=10, pady=(4, 2))
        caption = ctk.CTkLabel(below, text="", text_color=MUTED, height=22, font=ctk.CTkFont(size=11))
        caption.pack(side="left")
        if len(self.moments[i]) > 1:
            ctk.CTkButton(below, text="Otro momento", width=94, height=22, fg_color=BUTTON, font=ctk.CTkFont(size=11),
                          command=lambda: self.another(i)).pack(side="right")
        marks = {}
        for row in self.voices:
            line = ctk.CTkFrame(card, fg_color="transparent")
            line.pack(fill="x", padx=10, pady=2)
            marks[row["id"]] = mark = ctk.CTkCheckBox(line, text=row["label"], text_color=TEXT, checkbox_width=18,
                                                      checkbox_height=18, height=22, command=self._changed)
            if row["id"] in proposed:
                mark.select()
            mark.pack(side="left")
            if row.get("microphone") and row["microphone"] != row["label"]:
                ctk.CTkLabel(line, text=microphone(row), text_color=FAINT, height=22,
                             font=ctk.CTkFont(size=11)).pack(side="right")
        if self.voices:
            ctk.CTkButton(card, text="Salen todos", width=94, height=24, fg_color=BUTTON,
                          command=lambda: self.everyone(i)).pack(anchor="w", padx=10, pady=(4, 10))
        self.pictures.append(picture)
        self.captions.append(caption)
        self.marks.append(marks)
        return card

    # ---- pictures ----
    def _ask(self, i):
        t, voice = self.moments[i][self.turns[i] % len(self.moments[i])]
        self.captions[i].configure(text=clock(t) + (f" · habla {self.names[voice]}" if voice in self.names else ""))
        self.pictures[i].configure(text="Leyendo la imagen…")
        self._jobs.put((i, self.turns[i], self.cameras[i], t))

    def another(self, i):
        """The next moment of a camera."""
        self.turns[i] += 1
        self._ask(i)

    def _collect(self):
        if not self._raised:
            self._raised = True
            self.lift()  # The main window may take the front while this one is being built.
        while not self._results.empty():
            i, turn, image = self._results.get_nowait()
            if turn != self.turns[i]:
                continue  # Another moment was asked for in the meantime.
            if image is None:
                self.pictures[i].configure(text="No se puede leer esta imagen.", image=_blank())
                continue
            scale = min(PICTURE / image.width, PICTURE * 9 / 16 / image.height)
            size = max(1, round(image.width * scale)), max(1, round(image.height * scale))
            self.pictures[i].configure(text="", image=ctk.CTkImage(image, size=size))
        self._timer = self.after(60, self._collect)

    # ---- answer ----
    @property
    def answer(self):
        return [[voice for voice, mark in marks.items() if mark.get()] for marks in self.marks]

    def everyone(self, i):
        for mark in self.marks[i].values():
            mark.select()
        self._changed()

    def _changed(self):
        """What is missing. Only an answer without anyone at all cannot be used."""
        answer = self.answer
        lost = [name for voice, name in self.names.items() if not any(voice in seen for seen in answer)]
        empty = [str(i + 1) for i, seen in enumerate(answer) if not seen]
        some = any(answer)
        if not some:
            text = "Marca al menos una persona."
        elif lost:
            text = f"{join(lost)} no {'sale' if len(lost) == 1 else 'salen'} en ninguna cámara. Puedes seguir así."
        elif empty:
            text = (f"La cámara {empty[0]} se queda sin nadie." if len(empty) == 1 else
                    f"Las cámaras {join(empty)} se quedan sin nadie.") + " Puedes seguir así."
        else:
            text = ""
        self.warning.configure(text=text)
        self.accept_button.configure(state="normal" if some else "disabled")

    def accept(self):
        answer = self.answer
        if any(answer):
            self._finish(answer)

    def dismiss(self):
        self._finish(None)

    def _finish(self, answer):
        if self.closed:
            return
        self.destroy()
        self.on_answer(answer)

    def destroy(self):
        self.closed = True
        self._stop.set()
        self._jobs.put(None)
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        super().destroy()


def _blank():
    """Takes the place of a picture that cannot be read. A label does not let go of its image."""
    from PIL import Image

    return ctk.CTkImage(Image.new("RGB", (2, 2)), size=(1, 1))
