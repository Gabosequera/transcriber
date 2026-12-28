"""Common inspector controls. Placement belongs to the view."""

import customtkinter as ctk
from customtkinter.windows.widgets.core_rendering import CTkCanvas

from toolbar_ui import Tooltip

from .theme import (
    ACCENT,
    ACCENT_HOVER,
    BODY,
    BORDER,
    CONTROL,
    DISABLED,
    FOCUS,
    GAP,
    LABEL,
    MUTED,
    SURFACE_RAISED,
    TEXT,
    TITLE,
)

# En customtkinter==6.0.0, cada menú y cada barra de desplazamiento repinta la app entera al dibujarse. Solo lo piden
# así `ctk_optionmenu.py` y `ctk_scrollbar.py`, y Tk lo pinta igual en cuanto queda libre. Al subir de versión, comprobarlo.
CTkCanvas.update_idletasks = lambda self: None


def heading(parent, text):
    return ctk.CTkLabel(
        parent,
        text=text,
        anchor="w",
        height=24,
        text_color=TEXT,
        font=ctk.CTkFont(size=TITLE, weight="bold"),
    )


def note(parent, text):
    label = ctk.CTkLabel(
        parent,
        text=text,
        width=1,
        height=20,
        wraplength=220,
        anchor="w",
        justify="left",
        text_color=MUTED,
        font=ctk.CTkFont(size=BODY),
    )

    def wrap(event):
        scale = ctk.ScalingTracker.get_widget_scaling(label)
        width = max(80, int(event.width / scale) - 2)
        if width != label.cget("wraplength"):
            label.configure(wraplength=width)

    # Bind the frame itself, not the internal label which sizes to its text.
    import tkinter as tk

    tk.Frame.bind(label, "<Configure>", wrap, add=True)
    return label


def button(parent, text, command, *, primary=False, width=1, tip=None):
    control = ctk.CTkButton(
        parent,
        text=text,
        command=command,
        width=width,
        height=36 if primary else CONTROL,
        fg_color=ACCENT if primary else SURFACE_RAISED,
        corner_radius=5,
        hover_color=ACCENT_HOVER if primary else BORDER,
        text_color=TEXT,
        text_color_disabled=DISABLED,
        font=ctk.CTkFont(size=LABEL, weight="bold" if primary else "normal"),
    )
    if tip:
        Tooltip(control, tip)
    return control


def grid_when(control, visible, **layout):
    """CTk restores grid_remove() on DPI changes. Forget and restore logical units."""
    if bool(control.winfo_manager()) == bool(visible):
        return
    if visible:
        control.grid(**layout)
    else:
        control.grid_forget()


def enabled(control, available):
    state = "normal" if available else "disabled"
    if control.cget("state") != state:
        control.configure(state=state)


def lead(control, on):
    """Azul si es lo que toca hacer ahora. Gris si solo está disponible."""
    color = ACCENT if on else SURFACE_RAISED
    if control.cget("fg_color") != color:
        control.configure(fg_color=color, hover_color=ACCENT_HOVER if on else BORDER)


def primary_enabled(control, available):
    enabled(control, available)
    lead(control, available)


def check(parent, text, command=None):
    return ctk.CTkCheckBox(
        parent,
        text=text,
        command=command,
        height=26,
        checkbox_width=17,
        checkbox_height=17,
        corner_radius=4,
        border_width=2,
        border_color=MUTED,
        fg_color=ACCENT,
        hover_color=ACCENT_HOVER,
        text_color=TEXT,
        font=ctk.CTkFont(size=LABEL),
    )


def menu(parent, values, command=None, width=120):
    return ctk.CTkOptionMenu(
        parent,
        values=values,
        command=command,
        height=CONTROL,
        width=width,
        dynamic_resizing=False,
        fg_color=SURFACE_RAISED,
        button_color=BORDER,
        button_hover_color=ACCENT,
        corner_radius=5,
        font=ctk.CTkFont(size=LABEL),
    )


class Disclosure(ctk.CTkFrame):
    """Expand in place. Descendants retain their focus-independent state."""

    def __init__(self, parent, text, *, expanded=False):
        super().__init__(parent, fg_color="transparent", corner_radius=0)
        self.grid_columnconfigure(0, weight=1)
        self.title = text
        self.toggle = button(self, "", lambda: self.set_open(not self.expanded))
        self.toggle.configure(
            anchor="w",
            fg_color="transparent",
            text_color=FOCUS,
            font=ctk.CTkFont(size=LABEL, weight="bold"),
        )
        self.toggle.grid(row=0, column=0, sticky="ew")
        self.body = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.body.grid_columnconfigure(0, weight=1)
        self.set_open(expanded)

    def set_open(self, expanded):
        self.expanded = expanded
        self.toggle.configure(text=("▾   " if expanded else "▸   ") + self.title)
        grid_when(self.body, expanded, row=1, column=0, sticky="ew", pady=(4, GAP))
