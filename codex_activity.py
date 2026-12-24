"""Actividad efímera de una petición editorial. Solo se actualiza desde Tk."""

from __future__ import annotations

import time

import customtkinter as ctk

from agent_process import Update
from inspector.theme import FOCUS, MUTED, SUCCESS, SURFACE, TEXT, WARNING

PHASES = {
    "prepare": "Preparación",
    "proposal": "Propuesta",
    "validation": "Validación",
    "review": "Continuidad",
    "correction": "Corrección",
    "approved": "Revisión lista",
    "cancel": "Cancelando",
}
CALLS = {"proposal", "review", "correction"}
SIGNALS = {"started", "summary", "completed", "retry"}


def elapsed(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02d}:{seconds:02d}"


class ActivityFeed(ctk.CTkFrame):
    def __init__(self, studio, mode, options, agent):
        super().__init__(studio.composer, fg_color="transparent")
        self.studio = studio
        self.agent = agent
        self.start = time.monotonic()
        self.last_signal = None
        self.last_tick = None
        self.calls = 0
        self.phase = "Preparación"
        self.cancelling = False
        self.follow = True
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        title = f"Actividad · {mode}"
        if mode == "Podcast":
            title += f" · {options['editorial_pass']}"
        ctk.CTkLabel(
            self, text=title, text_color=TEXT, font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.clock = ctk.CTkLabel(self, text="00:00", text_color=FOCUS, font=ctk.CTkFont(size=14))
        self.clock.grid(row=0, column=1, sticky="e", pady=(0, 5))
        font = ctk.CTkFont(size=13)
        self.feed = ctk.CTkTextbox(
            self, fg_color=SURFACE, text_color=TEXT, wrap="word", state="disabled",
            font=font, border_spacing=10,
        )
        self.feed.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.feed.tag_config("time", foreground=MUTED)
        self.feed.tag_config("signal", foreground=FOCUS)
        self.feed.tag_config("warn", foreground=WARNING)
        self.feed.tag_config("ready", foreground=SUCCESS)
        margin = font.measure("00:00   ")
        self.feed.tag_config("body", lmargin1=margin, lmargin2=margin)
        self.feed.bind("<Configure>", self._resized, add=True)
        self.append(Update("prepare", "Preparando la conversación y las decisiones del timeline"), self.start)

    def _resized(self, _event):
        if self.follow:
            self.feed.see("end")

    def append(self, event, now):
        kind, text = event.kind, event.text
        if kind == "pulse":
            # Sigue vivo aunque todavía no tenga nada que contar.
            self.last_signal = now
            return
        self.phase = PHASES.get(kind, self.phase)
        self.last_tick = None
        if kind in CALLS:
            self.calls += 1
            self.last_signal = None
        if kind in SIGNALS:
            self.last_signal = now
        stamp = elapsed(now - self.start)
        tag = "time" if kind in {"context", "started", "completed"} else "normal"
        if kind in CALLS:
            text = f"Llamada {self.calls} · {text}"
            tag = "signal"
        elif kind == "summary":
            text = f"Resumen de {self.agent}\n" + text
            tag = "signal"
        elif kind in {"retry", "revision", "error", "cancel"}:
            tag = "warn"
        elif kind in {"approved", "success"}:
            tag = "ready"
        # Keep the reader's place if they scrolled back to an earlier decision.
        if self.feed.winfo_ismapped():
            self.follow = self.feed.yview()[1] >= 0.99
        self.feed.configure(state="normal")
        self.feed.insert("end", stamp + "   ", "time")
        headline, _, description = text.strip().partition("\n")
        self.feed.insert("end", headline + "\n", tag)
        if description:
            self.feed.insert("end", description + "\n", "body")
        self.feed.insert("end", "\n")
        self.feed.configure(state="disabled")
        if self.follow:
            self.feed.see("end")
        self.clock.configure(text=stamp)
        # Public summaries and draft content stay out of the technical log and chat context.
        if kind in CALLS or kind in {"prepare", "validation", "approved", "retry", "cancel"}:
            self.studio.w._append_log(f"{self.agent} · {stamp} · {text}")
            self.studio.w.editor.status(f"{self.agent} · {text}")

    def tick(self):
        """Use the existing event pump. A local clock is never a new signal from the agent."""
        studio = self.studio
        now = time.monotonic()
        if studio.w.cancel.is_set() and not self.cancelling:
            self.cancelling = True
            self.append(Update("cancel", "Cancelación solicitada"), now)
            studio.send_btn.configure(state="disabled", text="Cancelando…")
        seconds = int(now - self.start)
        if seconds == self.last_tick:
            return
        self.last_tick = seconds
        stamp = elapsed(seconds)
        self.clock.configure(text=stamp)
        color = MUTED
        if self.cancelling:
            detail = "Esperando el cierre del turno"
        elif self.last_signal is None:
            detail = f"Esperando la primera señal de {self.agent}" if self.calls else "Preparando el contexto"
        else:
            quiet = now - self.last_signal
            detail = f"Última señal de {self.agent} hace {elapsed(quiet)}"
            if quiet >= 60:
                detail += " · Sin nuevas actualizaciones"
                color = WARNING
        studio.message.configure(text=f"{self.phase} · {detail}", text_color=color)
        studio.w.pipeline_title.configure(text=f"{self.agent} · {self.phase} · {stamp}", text_color=color)
