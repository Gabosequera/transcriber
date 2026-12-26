"""Navigation and geometry. Each page owns a canvas for its entire lifetime."""

import tkinter as tk

import customtkinter as ctk

import hardware
from review_list import ReviewList

from .ai import AIView
from .audio import AudioView
from .components import button, enabled, grid_when
from .editing import EditingView
from .export import ExportView
from .state import DEFAULT_WIDTH, SASH_WIDTH, fitted_width
from .theme import ACCENT, BORDER, MUTED, SELECTED, SURFACE, TEXT


class Page(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=SURFACE)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            self, bg=SURFACE, width=100, height=100, highlightthickness=0, borderwidth=0, yscrollincrement=1
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ctk.CTkScrollbar(self, width=12, command=self.canvas.yview)
        self.grid_columnconfigure(1, minsize=12)
        self.canvas.configure(yscrollcommand=self._scrollbar)
        self.content = ctk.CTkFrame(self.canvas, fg_color=SURFACE, corner_radius=0)
        self.content.grid_columnconfigure(0, weight=1)
        self.item = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.canvas.bind("<Configure>", self._fit)
        tk.Frame.bind(self.content, "<Configure>", self._measure, add=True)

    def _fit(self, event):
        self.canvas.itemconfigure(self.item, width=event.width)

    def _measure(self, event):
        self.canvas.configure(scrollregion=(0, 0, event.width, event.height))

    def _scrollbar(self, start, end):
        self.scrollbar.set(float(start), float(end))
        # Preserve the gutter so a wrapping label cannot oscillate across the threshold.
        grid_when(self.scrollbar, float(end) - float(start) < 0.99999, row=0, column=1, sticky="ns")


class Inspector:
    def __init__(self, w):
        self.w = w
        self.body = w.body
        prefs = hardware.load()
        self.preferred = prefs.get("automatico_panel_width", DEFAULT_WIDTH)
        self.visible = prefs.get("automatico_panel_visible", True)
        self.width = fitted_width(self.preferred, 0)
        self.frame = ctk.CTkFrame(self.body, width=self.width, height=1, fg_color=SURFACE, corner_radius=6)
        self.frame.grid_propagate(False)
        self.frame.grid_columnconfigure(0, weight=1)
        self.frame.grid_rowconfigure(1, weight=1)
        self._build_sash()
        head = ctk.CTkFrame(self.frame, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=6, pady=6)
        head.grid_columnconfigure((0, 1, 2, 3, 4), weight=1)
        self.tabs = {}
        self.pages = {}
        self.active = None
        w.review_list = ReviewList(w)
        for i, title in enumerate(("Audio", "Edición", "IA", "Salida", "Revisar")):
            tab = button(head, title, lambda name=title: self.select(name))
            tab.configure(
                font=ctk.CTkFont(size=13, weight="bold"), fg_color="transparent", text_color=MUTED
            )
            tab.grid(row=0, column=i, sticky="ew", padx=1)
            self.tabs[title] = tab
            self.pages[title] = w.review_list.build(self.frame) if title == "Revisar" else Page(self.frame)
        self.audio = AudioView(w, self.pages["Audio"])
        self.editing = EditingView(w, self.pages["Edición"].content)
        self.ai = AIView(w, self.pages["IA"].content)
        self.export = ExportView(w, self.pages["Salida"].content)
        self.select("Audio")
        self._display()
        tk.Frame.bind(self.body, "<Configure>", self._fit, add=True)

    def refresh(self, state):
        self.audio.refresh()
        self.ai.refresh(state)
        self.export.refresh(state)
        self.editing.refresh_selection()
        self.w.review_list.refresh()
        enabled(self.w.view_button, state.review)
        enabled(self.w.chunks_button, state.review and state.plan)
        enabled(self.w.silence_button, state.review)
        enabled(self.w.layers_button, state.layers and not state.busy)

    @property
    def page(self):
        return self.pages[self.active]

    def _restore_focus(self):
        widget = self.frame.focus_get()
        while widget:
            if widget is self.frame:
                self.w.editor.tl.focus_set()
                break
            widget = widget.master

    def select(self, name):
        if self.active == name:
            return
        if self.active:
            self._restore_focus()
            self.page.grid_forget()
            self.tabs[self.active].configure(fg_color="transparent", text_color=MUTED)
        self.active = name
        self.tabs[name].configure(fg_color=SELECTED, text_color=TEXT)
        self.page.grid(row=1, column=0, sticky="nsew")

    def _display(self):
        self.w.inspector_button.configure(fg_color=SELECTED if self.visible else "transparent")
        if not self.visible:
            self._restore_focus()
        grid_when(self.frame, self.visible, row=0, column=2, sticky="nsew")
        grid_when(self.sash, self.visible, row=0, column=1, sticky="ns")

    def toggle(self):
        self.visible = not self.visible
        self._display()
        hardware.set_(automatico_panel_visible=self.visible)

    def _build_sash(self):
        self.drag = None
        self.sash = ctk.CTkFrame(
            self.body, width=SASH_WIDTH, fg_color="transparent", cursor="sb_h_double_arrow"
        )
        self.grip = ctk.CTkFrame(
            self.sash, width=3, height=40, corner_radius=2, fg_color=BORDER, cursor="sb_h_double_arrow"
        )
        self.grip.place(relx=0.5, rely=0.5, anchor="center")
        for widget in (self.sash, self.grip):
            widget.bind("<Enter>", lambda e: self.grip.configure(fg_color=ACCENT))
            widget.bind("<Leave>", self._leave)
            widget.bind("<Button-1>", self._press)
            widget.bind("<B1-Motion>", self._move)
            widget.bind("<ButtonRelease-1>", self._release)
            widget.bind("<Double-Button-1>", self.reset)

    def _leave(self, event=None):
        if self.drag is None:
            self.grip.configure(fg_color=BORDER)

    def _press(self, event):
        self.drag = (event.x_root, self.width)

    def _move(self, event):
        if self.drag:
            x, width = self.drag
            self.resize(width + (x - event.x_root) / ctk.ScalingTracker.get_widget_scaling(self.body))

    def _release(self, event):
        if self.drag:
            self.drag = None
            self._leave()
            self.preferred = self.width
            hardware.set_(automatico_panel_width=self.width)

    def reset(self, event=None):
        self.drag = None
        self.preferred = DEFAULT_WIDTH
        self.resize(self.preferred)
        hardware.set_(automatico_panel_width=self.preferred)

    def _fit(self, event):
        if not self.drag and event.width > 1:
            self.resize(self.preferred)

    def resize(self, requested):
        units = self.body.winfo_width() / ctk.ScalingTracker.get_widget_scaling(self.body)
        width = fitted_width(requested, units)
        if width != self.width:
            self.width = width
            self.frame.configure(width=width)
