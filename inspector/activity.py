"""Activity remains available in the app header when the inspector is hidden."""

import tkinter as tk

import customtkinter as ctk

from toolbar_ui import Tooltip

from .components import button, grid_when
from .theme import ACCENT, BG, BODY, ERROR, MUTED, SURFACE, TEXT, WARNING

OPERATIONS = {
    "pipeline": "Procesando pistas…",
    "codex": "IA · Preparando revisión…",
    "silence": "Analizando silencios…",
    "export:blocks": "Exportando bloques…",
    "export:timeline": "Exportando secuencia editable…",
    "export:trims": "Exportando con recortes…",
    "export:montage": "Exportando montaje…",
    "export:timeline-ai": "Guardando Markdown…",
    "import:timeline-ai": "Importando respuesta de IA…",
    "load:project": "Cargando proyecto editorial…",
    "review": "Abriendo bloques…",
    "shorts": "Buscando shorts…",
    "export:shorts": "Exportando shorts…",
}
# These operations pass the cancellation event to their worker.
CANCELLABLE = {
    "pipeline",
    "media",
    "sync",
    "codex",
    "silence",
    "export:blocks",
    "export:timeline",
    "export:trims",
    "export:montage",
    "export:timeline-ai",
    "shorts",
    "export:shorts",
}


class Activity:
    def __init__(self, w, parent):
        self.w = w
        self.hushed = self.stoppable = self.measured = False
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)
        w.pipeline_title = ctk.CTkLabel(
            parent,
            text="",
            text_color=MUTED,
            anchor="e",
            width=1,
            height=24,
            font=ctk.CTkFont(size=BODY),
        )
        w.pipeline_title._label.configure(anchor="w")  # Si no cabe, se pierde el final y no el principio.
        Tooltip(w.pipeline_title, lambda: w.pipeline_title.cget("text"))
        w.progress = ctk.CTkProgressBar(parent, progress_color=ACCENT, width=96, height=6)
        w.progress.set(0)
        self.percent = ctk.CTkLabel(parent, text="", width=44, text_color=TEXT)
        self.cancel = button(parent, "Cancelar", self.request_cancel, width=88)
        self.cancel.configure(text_color=WARNING)
        self.codex = button(
            parent, "Ver actividad", w.codex.open, width=104, tip="Ver la actividad del pedido en curso."
        )
        self.details = button(parent, "Registro", self.show, width=78, tip="Ver el registro de actividad.")
        self.details.grid(row=0, column=4, padx=4)
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title("Registro de actividad · Transcriptor")
        self.window.geometry("680x390")
        self.window.protocol("WM_DELETE_WINDOW", self.window.withdraw)
        self.window.bind("<Escape>", lambda e: self.window.withdraw())
        w.log = ctk.CTkTextbox(
            self.window,
            wrap="word",
            fg_color=BG,
            bg_color=SURFACE,
            state="disabled",
            font=ctk.CTkFont(size=13),
        )
        w.log.pack(fill="both", expand=True)
        self.set_busy(False)

    def show(self):
        self.window.deiconify()
        self.window.lift()
        self.w.log.see("end")

    def hush(self, on):
        """Calla el título, el avance y «Cancelar» mientras una franja cuenta lo mismo a la vista. «Registro» no se mueve."""
        if self.hushed != bool(on):
            self.hushed = bool(on)
            self._arrange()

    def _arrange(self):
        w, heard = self.w, not self.hushed
        grid_when(w.pipeline_title, heard, row=0, column=0, sticky="ew", padx=8)
        grid_when(w.progress, heard and self.measured, row=0, column=1, padx=4)
        grid_when(self.percent, heard and self.measured, row=0, column=2)
        grid_when(self.cancel, heard and self.stoppable, row=0, column=3, padx=4)

    def set_busy(self, busy):
        w = self.w
        label = w._worker_label
        self.measured, self.stoppable = False, busy and label in CANCELLABLE
        self._arrange()
        # Un pedido sin ventana cuenta su avance en la propia barra.
        watching = busy and label == "codex" and w.codex.busy and w.codex.win
        grid_when(self.codex, watching, row=0, column=1, padx=4)
        if busy:
            w.progress.set(0)
            w.pipeline_title.configure(text_color=TEXT)
            if label not in ("media", "sync"):
                title = OPERATIONS.get(label)
                if not title:
                    title = (
                        "Importando propuesta…" if str(label).startswith("import") else "Preparando pedido…"
                    )
                w.pipeline_title.configure(text=title)
            if label in CANCELLABLE:
                self.cancel.configure(text="Cancelar", state="normal")
        elif label and label not in ("media", "sync", "codex"):
            w.pipeline_title.configure(text="Operación terminada", text_color=MUTED)

    def update_progress(self, fraction):
        if self.w.processing and self.w._worker_label != "codex":
            self.w.progress.set(fraction)
            self.percent.configure(text=f"{fraction:.0%}")
            self.measured = True
            self._arrange()

    def request_cancel(self):
        if self.w.processing:
            self.w.cancel.set()
            self.cancel.configure(text="Cancelando…", state="disabled")

    def error(self, cancelled):
        self.w.pipeline_title.configure(
            text="Cancelado" if cancelled else "Error · Ver registro",
            text_color=WARNING if cancelled else ERROR,
        )
