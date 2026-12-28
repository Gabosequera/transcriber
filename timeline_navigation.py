"""Timeline input, in Tk coordinates. Wheel events and two-axis trackpads share the same view."""

import math
import tkinter as tk

import keymap


def unpack_scroll(packed):
    """Tk 9 packs two signed 16-bit displacements in %D, including negative X."""

    def signed(value):
        return ((value + 32768) & 65535) - 32768

    return signed(packed >> 16), signed(packed)


def scroll_action(dx, dy, state, *, aqua, precise, overflow, horizontal=False):
    """Return a zoom factor or a displacement in screen pixels. Respect the OS scroll direction."""
    option = state & (
        0x10 if aqua else (keymap.STATE_ALT_LINUX | keymap.STATE_ALT_WINDOWS)
    )
    command = aqua and state & 8
    dominant = dx if abs(dx) > abs(dy) else dy
    if not dominant:
        return None, 0
    if option and state & keymap.STATE_SHIFT and not command:
        return "frames", -dominant / 8 if precise else -dominant
    if option or state & keymap.STATE_CONTROL:
        # A detent changes the scale by 30%. Smooth trackpad events retain their magnitude.
        steps = dominant / 44 if precise else dominant
        if command and option:
            steps *= 0.4
        return "zoom", 1.3 ** max(-3, min(3, steps))
    if (
        horizontal
        and not precise
        and overflow
        and state & keymap.STATE_SHIFT
        and not command
    ):
        return "tracks", -dy * 36
    if (
        command
        or state & keymap.STATE_SHIFT
        or abs(dx) > abs(dy)
        or not overflow
        or (horizontal and not precise)
    ):
        return "time", -dominant * (1 if precise else 72)
    return "tracks", -dy * (1 if precise else 36)


def navigator(widget):
    while widget is not None:
        if hasattr(widget, "_timeline_nav"):
            return widget._timeline_nav
        widget = getattr(widget, "master", None)


def install_bindings(top, aqua):
    """One toplevel binding covers the ruler, lanes, rail and nested CTk controls."""
    if getattr(top, "_timeline_bindings", False):
        return
    top._timeline_bindings = True

    def wheel(event):
        nav = navigator(event.widget)
        if nav is None:
            return
        step = {4: 1, 5: -1}.get(event.num)
        if step is None:
            step = (
                event.delta / 120
                if abs(event.delta) >= 120 or not aqua
                else event.delta
            )
        nav.scroll(0, step, event.state, event.widget.winfo_rootx() + event.x, False)
        return "break"

    top.bind("<MouseWheel>", wheel, add=True)
    if top.tk.call("tk", "windowingsystem") == "x11":
        top.bind("<Button-4>", wheel, add=True)
        top.bind("<Button-5>", wheel, add=True)
    if top.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):

        def precise(path, packed, state, x):
            try:
                widget = top.nametowidget(path)
            except KeyError:
                return 0
            nav = navigator(widget)
            if nav is None:
                return 0
            dx, dy = unpack_scroll(int(packed))
            nav.scroll(dx, dy, int(state), widget.winfo_rootx() + int(x), True)
            return 1

        name = top.register(precise)
        top.tk.call(
            "bind",
            top._w,
            "<TouchpadScroll>",
            "+if {[" + name + " %W %D %s %x]} {break}",
        )
    if aqua:
        install_pinch(top)


def install_pinch(top):
    """Tk 9 Aqua has no Magnify binding. Listen only to gestures delivered to this application."""
    try:
        from AppKit import (
            NSEvent,
            NSEventMaskMagnify,
            NSEventMaskSmartMagnify,
            NSScreen,
        )
    except ImportError:
        return

    def gesture(event):
        try:
            window = event.window()
            if not window or not window.isVisible() or top.grab_current():
                return event
            point = window.convertPointToScreen_(event.locationInWindow())
            x, y = (
                round(point.x),
                round(NSScreen.screens()[0].frame().size.height - point.y),
            )
            nav = navigator(top.winfo_containing(x, y))
            if nav is None or not nav.editor.info:
                return event
            if 1 << event.type() == NSEventMaskSmartMagnify:
                nav.toggle_fit()
            else:
                nav.zoom_at(
                    x, math.exp(max(-1.0, min(1.0, event.magnification())) * 1.8)
                )
            return None
        except (KeyError, tk.TclError, RuntimeError):
            return event

    monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
        NSEventMaskMagnify | NSEventMaskSmartMagnify, gesture
    )
    if monitor is not None:

        def cleanup(event):
            if event.widget is top:
                NSEvent.removeMonitor_(monitor)

        top.bind("<Destroy>", cleanup, add=True)


class TimelineNavigation:
    def __init__(self, editor, container):
        self.editor = editor
        container._timeline_nav = self
        self.viewport = getattr(editor, "timeline_view", None)
        self.pending = None
        self.scrub_remainder = 0
        self.browsing = False
        self.full_hint = False
        self.drag = None
        self.hand = False
        self.previous = {}
        self.help_window = None
        self.bar = None
        install_bindings(container.winfo_toplevel(), editor.aqua)
        if self.viewport is not None:
            hint = (
                "⌥ Zoom    ⌘ Tiempo    Gestos  ?"
                if editor.aqua
                else "Alt Zoom    Mayús Tiempo    Gestos  ?"
            )
            self.help_link = tk.Label(
                container,
                text=hint,
                bg="#171c22",
                fg="#a9bbcc",
                font=("TkDefaultFont", 10),
                cursor="hand2",
                anchor="w",
                padx=10,
            )
            self.help_link.grid(row=1, column=0, sticky="nsew")
            self.help_link.bind("<Button-1>", self.show_help)
            self.bar = ZoomBar(container, self)

    def show_help(self, event=None):
        if self.help_window and self.help_window.winfo_exists():
            self.help_window.lift()
            self.help_window.focus_set()
            return "break"
        import toolbar_ui

        ed = self.editor
        top = ed.tl.winfo_toplevel()
        win = self.help_window = tk.Toplevel(top, bg="#151b22")
        win.title("Controles del timeline")
        win.transient(top)
        win.resizable(False, False)
        option, pan = ("⌥", "⌘ o ⇧") if ed.aqua else ("Alt", "Mayús")

        def shortcut(*actions):
            return "  /  ".join(
                keymap.pretty_chord(chords[0])
                if (chords := keymap.current().chords(action))
                else "Sin atajo"
                for action in actions
            )

        mouse = [
            ("Dos dedos  ↔  /  ↕", "Recorrer el tiempo o las pistas"),
            (f"{pan} + rueda", "Recorrer el tiempo al ampliar"),
            (f"{option} + rueda", "Ampliar o reducir bajo el puntero"),
            (f"{option} ⇧ + rueda", "Mover el cabezal por fotogramas"),
            ("Botón central + arrastre", "Mover la vista en ambos ejes"),
            ("Barra inferior", "Arrastrar el centro o ajustar los extremos"),
        ]
        if ed.aqua:
            mouse[2:2] = [
                ("Pellizco", "Ampliar o reducir bajo el puntero"),
                ("⌥⌘ + rueda", "Ajustar el zoom con precisión"),
            ]
        review = [
            (shortcut("edit.toggle"), "Conservar"),
            (shortcut("edit.activate"), "Quitar"),
            (shortcut("edit.accept", "edit.accept_next"), "Visto / Visto y siguiente"),
            (shortcut("edit.delete"), "Volver a la propuesta"),
            (shortcut("edit.item_next", "edit.item_prev"), "Siguiente / anterior"),
            (shortcut("edit.trim_start", "edit.trim_end"), "Llevar el inicio / el fin al cabezal"),
            (shortcut("view.program"), "Original / Con cortes"),
        ]
        keyboard = [
            (shortcut("transport.play_pause"), "Reproducir o pausar"),
            (shortcut("tools.hand", "tools.select"), "Mano / Selección"),
            (shortcut("view.toggle_fit", "view.zoom_sel"), "Vista completa o anterior / Ver selección"),
            (shortcut("view.page_prev", "view.page_next"), "Pantalla anterior / siguiente"),
            (shortcut("view.audio_up", "view.audio_down"), "Cambiar altura del audio"),
            (shortcut("view.video_up", "view.video_down"), "Cambiar altura del video"),
            (shortcut("nav.frame_prev", "nav.frame_next"), "Mover el cabezal"),
            (shortcut("edit.nudge_prev", "edit.nudge_next"), "Mover la selección"),
            (shortcut("montage.slip_left", "montage.slip_right"), "Deslizar el contenido del clip en Montaje"),
            ("", "Añade Mayús a las flechas para mover 5 fotogramas."),
        ]
        # En una sola columna no cabe en la pantalla de un portátil.
        for side, blocks in enumerate(((("REVISAR CORTES", review), ("RATÓN Y TRACKPAD", mouse)),
                                       (("TECLADO", keyboard),))):
            column = tk.Frame(win, bg="#151b22")
            column.grid(row=0, column=side, sticky="n", padx=(6, 6))
            rows = [row for title, block in blocks for row in ((title, ""), *block)]
            for row, (keys, label) in enumerate(rows):
                for col, value in enumerate((keys, label)):
                    tk.Label(
                        column,
                        text=value,
                        anchor="w",
                        bg="#151b22",
                        fg="#76d9ad" if not label else "#f1f6fc" if not col else "#c5d3e1",
                        font=(
                            "TkDefaultFont",
                            11 if not label else 12,
                            "normal" if col else "bold",
                        ),
                    ).grid(
                        row=row,
                        column=col,
                        padx=12,
                        pady=(10 if not label else 2, 2),
                        sticky="w",
                    )
        tk.Label(
            win,
            text="Puedes cambiar las teclas en Ajustes → Atajos del editor.",
            bg="#151b22",
            fg="#96adbe",
            font=("TkDefaultFont", 11),
        ).grid(row=1, columnspan=2, sticky="w", padx=18, pady=12)

        def close(event=None):
            toolbar_ui.close_editor_dialog(win, ed.tl)
            return "break"

        win.bind("<Escape>", close)
        win.protocol("WM_DELETE_WINDOW", close)
        win.focus_set()
        return "break"

    def manual_view(self):
        ed = self.editor
        self.full_hint = False
        start, span = ed.view
        self.browsing = (
            ed._playback_activo() and not start <= ed.t_play < start + 0.92 * span
        )

    def redraw(self):
        self.manual_view()
        # Change the view immediately, but blit the waveforms only once per display interval.
        if self.pending is None:
            self.pending = self.editor.tl.after(12, self._paint)

    def _paint(self):
        self.pending = None
        self.editor._dibujar_timeline()

    def zoom_at(self, screen_x, factor):
        ed = self.editor
        geo = ed._tl_geo()
        if not geo or factor == 1:
            return
        x = screen_x - ed.tl.winfo_rootx()
        anchor = ed._x2t(x, geo) if 0 <= x < ed.tl.winfo_width() else None
        ed._zoom(factor, centro=anchor, defer=True)

    def scroll(self, dx, dy, state, screen_x, precise):
        import hardware

        ed = self.editor
        overflow = self.viewport and self.viewport.yview() != (0.0, 1.0)
        kind, value = scroll_action(
            dx,
            dy,
            state,
            aqua=ed.aqua,
            precise=precise,
            overflow=overflow,
            horizontal=hardware.load().get("horizontal_wheel", False),
        )
        if kind == "frames" and ed.info:
            self.scrub_remainder += value
            frames = math.trunc(self.scrub_remainder)
            if frames:
                self.scrub_remainder -= frames
                ed._paso_fotograma(frames)
            return
        self.scrub_remainder = 0
        if kind == "tracks":
            self.viewport.yview_scroll(round(value), "units")
        elif kind == "zoom":
            self.zoom_at(screen_x, value)
        elif kind == "time" and ed._tl_geo():
            if ed.view[1] >= ed._dur():
                if not self.full_hint:
                    self.full_hint = True
                    modifier = "⌥" if ed.aqua else "Alt"
                    ed.status(
                        f"Ya ves toda la secuencia. Amplía con {modifier} + rueda para recorrerla "
                        f"o mueve el cabezal con {modifier} + Mayús + rueda."
                    )
                return
            ed._pan(value * ed.view[1] / ed._tl_geo()[1], defer=True)

    def toggle_fit(self):
        ed = self.editor
        if not ed.info or ed._dur() <= 0:
            return
        key = ed.mapa_tiempo is not None
        if ed.view[1] < ed._dur() - 1e-6:
            self.previous[key] = ed.view.copy()
            ed._fit()
        elif key in self.previous:
            ed.view = self.previous.pop(key)
            ed._clamp_view()
            self.manual_view()
            ed._dibujar_timeline()
        else:
            ed._zoom(4)

    def grab(self, event):
        ed = self.editor
        if not ed._tl_geo():
            return
        ed.tl.focus_set()
        self.drag = (
            event.x_root,
            event.y_root,
            ed.view[0],
            self.viewport.yview()[0] if self.viewport else 0,
        )

    def move(self, event):
        ed = self.editor
        geo = ed._tl_geo()
        if self.drag and geo:
            x, y, start, top = self.drag
            ed.view[0] = start + (x - event.x_root) * ed.view[1] / geo[1]
            ed._clamp_view()
            if self.viewport:
                lo, hi = self.viewport.yview()
                self.viewport.yview_moveto(
                    top
                    + (y - event.y_root)
                    * (hi - lo)
                    / max(1, self.viewport.winfo_height())
                )
            self.redraw()

    def release(self, event):
        if self.drag:
            self.move(event)
            self.drag = None


class ZoomBar(tk.Canvas):
    """A draggable window on the whole program. The ends resize around the opposite edge."""

    def __init__(self, parent, nav):
        super().__init__(parent, height=19, width=1, highlightthickness=0, bg="#171c22")
        self.grid(row=1, column=0, sticky="ew", padx=(nav.editor._ancho_ctl + 12, 8))
        self.nav = nav
        self.drag = None
        self.bind("<Configure>", self.draw)
        self.bind("<Button-1>", self.press)
        self.bind("<B1-Motion>", self.move)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Double-Button-1>", self.toggle)
        self.bind("<Motion>", self.hover)
        from toolbar_ui import Tooltip

        self.tooltip = Tooltip(
            self,
            "Arrastra el centro para recorrer el tiempo o los extremos para ampliar. "
            "Doble clic para ajustar o volver al zoom anterior.",
        )

    def geometry_bar(self):
        ed = self.nav.editor
        width = max(1, self.winfo_width() - 14)
        dur = max(ed._dur(), ed.min_span)
        start, span = ed.view
        thumb = min(width, max(32, span * width / dur))
        left = 7 + (width - thumb) * start / max(1e-9, dur - span)
        return left, left + thumb, width, dur

    def draw(self, event=None):
        self.delete("all")
        if not self.nav.editor.info:
            return
        a, b, w, _ = self.geometry_bar()
        self.create_line(7, 9, w + 7, 9, fill="#394451", width=5, capstyle="round")
        self.create_line(a, 9, b, 9, fill="#66798e", width=9, capstyle="round")
        for x in (a, b):
            self.create_oval(x - 5, 4, x + 5, 14, fill="#b9c9db", outline="#364658")

    def region(self, x):
        a, b, _, _ = self.geometry_bar()
        if abs(x - a) <= 9:
            return "left"
        if abs(x - b) <= 9:
            return "right"
        return "body" if a < x < b else "jump"

    def hover(self, event):
        if self.drag is None:
            self.configure(
                cursor="sb_h_double_arrow"
                if self.region(event.x) in ("left", "right")
                else "hand2"
            )

    def toggle(self, event):
        self.drag = None
        self.nav.toggle_fit()

    def press(self, event):
        ed = self.nav.editor
        if not ed.info:
            return
        ed.tl.focus_set()
        kind = self.region(event.x)
        a, b, width, total = self.geometry_bar()
        if kind == "jump":
            ed._pan((event.x - 7) * total / width - ed.view[0] - ed.view[1] / 2)
            kind = "body"
        self.drag = kind, event.x, *ed.view, width, total, b - a

    def move(self, event):
        ed = self.nav.editor
        if not self.drag or not ed.info:
            return
        kind, x, start, span, width, total, thumb = self.drag
        dt = (event.x - x) * total / width
        if kind == "left":
            dt = max(-start, min(dt, span - ed.min_span))
            ed.view = [start + dt, span - dt]
        elif kind == "right":
            ed.view = [start, min(total - start, max(ed.min_span, span + dt))]
        else:
            ed.view = [
                start + (event.x - x) * (total - span) / max(1, width - thumb),
                span,
            ]
        ed._clamp_view()
        self.nav.redraw()

    def release(self, event):
        self.move(event)
        self.drag = None
