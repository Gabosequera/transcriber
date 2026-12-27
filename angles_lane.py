"""The PLANOS lane: which camera is on air at every instant, and how to correct it by hand."""

from __future__ import annotations

import tkinter as tk
from bisect import bisect_right
from collections import Counter

from angle_director import PACES
from angles_control import color
from editorial_angles import MIN_FIX, Track
from editorial_layers import clock

NAME = "angles"
HEIGHT = 32
SWATCH = "#89bcfb"
BG, LINE = "#161a20", "#282e35"
INK, PALE = "#0d1117", "#f4faff"
EDGE = 5  # px at each side of a change where it can be grabbed.
ROOM = 10  # px. A narrower shot is only selected, because its edges would take all of it.
CLICK = 3  # px. A shorter drag is a click.
TOOLTIP = "angles-tooltip"
FONT = ("TkDefaultFont", 10, "bold")

REASONS = {"exchange": "Diálogo rápido", "turns": "Varias personas se turnan", "quiet": "Pausa", "variety": "Cambio para variar un plano largo",
           "manual": "Elegido por ti", "picture": "La otra cámara no tiene imagen", "hold": "Sin cambios"}


def shade(value, amount):
    """The colour of a camera, darkened towards the background of the lane."""
    pairs = zip(bytes.fromhex(value[1:]), bytes.fromhex(BG[1:]))
    return "#" + "".join(f"{round(a * amount + b * (1 - amount)):02x}" for a, b in pairs)


def moved(before, after, t):
    """Where the change between two shots lands when it is dragged to `t`.

    A leftover too short to be seen goes away with the change, and a move as short is none."""
    t = round(max(before.t_ini, min(after.t_fin, t)), 3)
    if t - before.t_ini < MIN_FIX:
        t = before.t_ini
    elif after.t_fin - t < MIN_FIX:
        t = after.t_fin
    return after.t_ini if abs(t - after.t_ini) < MIN_FIX else t


def correction(before, after, t, shortest):
    """[(start, end, camera)] that leave the change exactly at `t`.

    Besides the stretch in between, a shortest shot of each camera is fixed at both sides. Otherwise
    the director would arrange its other changes around the new one and might take it away. A shot put
    there for variety is fixed whole, with both of its changes: no voice asks for it, so it would move
    somewhere else. The same camera is always at both sides of it."""
    rows = [(max(before.t_ini, min(t - shortest, after.t_ini)), t, before.camera),
            (t, min(after.t_fin, max(t + shortest, after.t_ini)), after.camera)]
    if before.reason == "variety":
        rows[0] = before.t_ini, t, before.camera
        rows.insert(0, (max(0.0, before.t_ini - shortest), before.t_ini, after.camera))
    if after.reason == "variety":
        rows[-1] = t, after.t_fin, after.camera
        rows.append((after.t_fin, after.t_fin + shortest, before.camera))
    return [row for row in rows if row[1] - row[0] >= MIN_FIX]


class AnglesLane:
    def __init__(self, controller):
        self.a = controller
        self.selected = None  # A time of Fuente, because every change derives the shots again.
        self.drag = None
        self._inside = self._bound = False
        self._runs = None

    def reset(self):
        self.selected = self.drag = self._runs = None

    def action(self, action):
        """Commands of the editor while a shot is selected. True if it was for the shot."""
        if action not in ("edit.deselect", "edit.delete") or not self.a.active or self.chosen() is None:
            return False
        if action == "edit.deselect":
            self.selected = None
            self.editor._dibujar_timeline()
        else:
            self.editor.status("Los planos no se borran · Clic derecho para usar otra cámara o volver al automático")
        return True

    @property
    def editor(self):
        return self.a.w.editor

    def lanes(self):
        if not self.a.track.shots:
            return []
        return [{"nombre": NAME, "title": "PLANOS", "swatch": SWATCH, "alto": HEIGHT,
                 "dibujar": self.draw, "gesto": self.gesture}]

    # ---- what is on air ----
    def track(self):
        """The shots, with the change that is being dragged already in its new place."""
        track = self.a.track
        if self.drag and self.drag.get("preview") and self.drag["track"] is track:
            return self.drag["preview"]
        return track

    def runs(self, g):
        """[(x, end, shot index, removed by a cut)] of the visible pixels.

        There are never more rows than pixels, so an entire episode costs the same as a minute."""
        editor, track = self.editor, self.track()
        view = (*editor.view, *g)
        if self._runs and self._runs[0] is track and self._runs[1] == view:
            return self._runs[2]
        cuts, rows = self.a.cuts, []
        x = g[0]
        last = min(sum(g), round(editor._t2x(track.shots[-1].t_fin, g))) if track.shots else x
        while x < last:
            t = editor._x2t(x + 0.5, g)
            shot, cut = track.index(t), self._cut(t)
            border = cuts[cut + 1][0] if cut + 1 < len(cuts) else float("inf")
            removed = cut >= 0 and t < cuts[cut][1]
            if removed:
                border = cuts[cut][1]
            stop = max(x + 1, min(last, round(editor._t2x(min(border, track.shots[shot].t_fin), g))))
            if rows and rows[-1][2:] == (shot, removed):
                rows[-1] = (rows[-1][0], stop, shot, removed)
            else:
                rows.append((x, stop, shot, removed))
            x = stop
        self._runs = (track, view, rows)
        return rows

    def _cut(self, t):
        """Index of the last active cut that starts before a time."""
        return bisect_right(self.a.cuts, (t, float("inf"))) - 1

    def on_air(self, camera, g):
        """[(x, end)] of the visible pixels where a camera reaches the final video."""
        shots, spans = self.track().shots, []
        for x, stop, shot, removed in self.runs(g):
            if removed or shots[shot].camera != camera:
                continue
            if spans and spans[-1][1] == x:
                spans[-1] = (spans[-1][0], stop)
            else:
                spans.append((x, stop))
        return spans

    def chosen(self):
        """Index of the selected shot. Selecting something in another lane takes its place."""
        w = self.a.w
        if self.selected is None or (w.layers.selected and w.layers.selected[1]) or w.voices.selection:
            return None
        return self.a.track.index(self.selected)

    def corrected(self, start, end):
        return any(f["t_ini"] < end and f["t_fin"] > start for f in self.a.doc["fixes"])

    # ---- names ----
    def name(self, camera):
        """The person of a camera, or its file when it shows several or nobody."""
        assigned = self.a.doc["cameras"][camera] if camera < len(self.a.doc["cameras"]) else ()
        people = [row["label"] for row in self.a.voices if row["id"] in assigned]
        if len(people) == 1:
            return people[0]
        video = self.a.cameras[camera]
        return (video.get("parts") or [video])[0]["label"]

    def heard(self, shot, seen=True):
        """Names of who speaks during a shot, the most present first: those of its camera, or of none."""
        step = (shot.t_fin - shot.t_ini) / 24
        count = Counter(v for i in range(24) for v in self.a.speaking(shot.t_ini + step * (i + 0.5)))
        cameras = self.a.doc["cameras"]
        those = cameras[shot.camera] if shot.camera < len(cameras) else ()
        if not seen:
            those = {row["id"] for row in self.a.voices}.difference(*cameras)
        labels = {row["id"]: row["label"] for row in self.a.voices}
        return [labels[v] for v, _ in count.most_common() if v in those and v in labels]

    def why(self, shot):
        if shot.reason == "quiet" and self.heard(shot, seen=False):
            return f"Habla {self.heard(shot, seen=False)[0]}, que no sale en ninguna cámara"
        if shot.reason not in ("voice", "together"):
            return REASONS.get(shot.reason, "")
        names = self.heard(shot)
        if shot.reason == "voice":
            return "Habla " + (names[0] if names else "alguien de esta cámara")
        if len(names) < 2:
            return "Varias personas hablan a la vez"
        return ", ".join(names[:-1]) + f" y {names[-1]} hablan a la vez"

    # ---- drawing ----
    def draw(self, canvas, g, y):
        editor, shots = self.editor, self.track().shots
        left, right = g[0], sum(g)
        top, bottom = y + 3, y + HEIGHT - 5  # The marks of the corrections go below.
        canvas.create_rectangle(left, y, right, y + HEIGHT, fill=BG, outline=LINE)
        spans, places = {}, {}  # Pixels of each shot, and its best stretch for the name.
        for x, stop, shot, removed in self.runs(g):
            fill = color(shots[shot].camera)
            canvas.create_rectangle(x, top, stop, bottom, fill=shade(fill, 0.28) if removed else fill,
                                    outline="", tags="angles-shot")
            spans.setdefault(shot, [x, stop])[1] = stop
            places[shot] = max(places.get(shot, (False,)), (not removed, stop - x, x))
        for shot, (x, stop) in spans.items():
            if stop - x >= 4 and x > left:
                canvas.create_line(x, top, x, bottom, fill=BG)
            kept, width, x = places[shot]
            room = int((width - 8) / 7)
            if room >= 2:
                camera = shots[shot].camera
                label = f"V{camera + 1} · {self.name(camera)}"
                canvas.create_text(x + 6, (top + bottom) / 2, anchor="w", font=FONT, fill=INK if kept else PALE,
                                   text=label if len(label) <= room else f"V{camera + 1}", tags="angles-name")
        edge = left
        for fix in self.a.doc["fixes"]:
            x, stop = max(edge, editor._t2x(fix["t_ini"], g)), min(right, editor._t2x(fix["t_fin"], g))
            if stop > edge and x < right:
                stop = max(x + 2, stop)
                canvas.create_rectangle(x, bottom + 1, stop, bottom + 3, fill=PALE, outline="", tags="angles-fix")
                edge = stop
        chosen = self.chosen()
        if chosen in spans:
            x, stop = spans[chosen]
            canvas.create_rectangle(x + 1, top + 1, stop - 1, bottom - 1, outline="#ffffff", width=2,
                                    tags="angles-selected")
        if self.drag and self.drag.get("preview"):
            x = editor._t2x(self.drag["t"], g)
            canvas.create_line(x, y, x, y + HEIGHT, fill="#ffffff", width=3)

    # ---- pointer ----
    def border(self, x, g):
        """Index of the shot that starts at the change of camera under `x`, or None."""
        editor, track = self.editor, self.a.track
        near = track.index(editor._x2t(x, g))
        best = None
        for i in (near, near + 1) if near is not None else ():
            if not 0 < i < len(track.shots):
                continue
            before, after = track.shots[i - 1], track.shots[i]
            a, b, c = (editor._t2x(t, g) for t in (before.t_ini, after.t_ini, after.t_fin))
            distance = abs(x - b)
            if min(b - a, c - b) >= ROOM and distance <= EDGE and (best is None or distance < best[0]):
                best = (distance, i)
        return best and best[1]

    def _over(self, event):
        """Geometry of the timeline if the pointer is on this lane."""
        editor = self.editor
        if event is None or getattr(event, "widget", editor.tl) is not editor.tl:
            return None
        lane, g = editor._carril_en(event.y), editor._tl_geo()
        return g if lane and g and lane[0]["nombre"] == NAME else None

    def hover(self, event):
        g = self._over(event)
        if not g:
            if self._inside:
                self.leave()
            return False
        w, canvas = self.a.w, self.editor.tl
        if not self._inside:
            self._inside = True
            w.layers.leave()  # The other lanes do not know that the pointer left them.
        w.layers._set_cursor("hand2" if self.border(event.x, g) is None else "sb_h_double_arrow")
        t = self.editor._x2t(event.x, g)
        shot = self.a.track.at(t)
        cut = self._cut(t)
        notes = [f"V{shot.camera + 1} · {self.name(shot.camera)} · {shot.t_fin - shot.t_ini:.1f} s", self.why(shot)]
        if shot.reason != "manual" and self.corrected(shot.t_ini, shot.t_fin):
            notes.append("Tiene correcciones tuyas")
        if cut >= 0 and t < self.a.cuts[cut][1]:
            notes.append("Este tramo está recortado")
        canvas.delete(TOOLTIP)
        text = canvas.create_text(
            max(10, min(event.x + 5, canvas.winfo_width() - 250)), max(4, event.y - 58), anchor="nw", width=240,
            fill="#ffffff", tags=TOOLTIP, text="\n".join(notes))
        x1, y1, x2, y2 = canvas.bbox(text)
        canvas.tag_lower(canvas.create_rectangle(x1 - 5, y1 - 3, x2 + 5, y2 + 3, fill="#1f2630", outline="#4b5b70",
                                                 tags=TOOLTIP), text)
        return True

    def leave(self):
        if self._inside:
            self._inside = False
            self.editor.tl.delete(TOOLTIP)
            self.a.w.layers._set_cursor("arrow")

    def select(self, t):
        w = self.a.w
        if w.layers.selected or w.voices.selection or w.layers.draft.selected:
            w.layers.clear_selection()
            w.layers.sync_detail()
        self.selected = t
        self.editor._dibujar_timeline()

    def gesture(self, phase, event, g, y):
        if phase == "press":
            self._press(event, g)
        elif phase == "motion":
            self._motion(event, g)
        elif phase == "release":
            self._release(event, g)
        elif phase == "doble":
            self.a.open()
        return True

    def _press(self, event, g):
        index = self.border(event.x, g)
        if index is None:
            self._pick(event, g)
            self.drag = {"kind": "scrub"}
            return
        track = self.a.track
        self.drag = {"kind": "border", "track": track, "index": index, "x": event.x,
                     "t": track.shots[index].t_ini, "preview": None}
        if not self._bound:
            self._bound = True
            self.editor.tl.bind("<Escape>", lambda _: "break" if self.cancel() else None, add=True)

    def _pick(self, event, g):
        self.select(self.editor._x2t(event.x, g))
        self.editor._scrub(event, g)
        self.editor.status("Clic derecho para usar otra cámara en este plano · Arrastra un borde para mover el "
                           "cambio · Doble clic para elegir quién sale en cada cámara")

    def _motion(self, event, g):
        drag, editor = self.drag, self.editor
        if not drag:
            return
        if drag["kind"] == "scrub":
            editor._scrub(event, g)
            return
        if drag["track"] is not self.a.track:
            self.cancel()
            return
        if not drag["preview"] and abs(event.x - drag["x"]) < CLICK:
            return
        shots, i = drag["track"].shots, drag["index"]
        before, after = shots[i - 1], shots[i]
        t = drag["t"] = moved(before, after, after.t_ini + (event.x - drag["x"]) * editor.view[1] / g[1])
        drag["preview"] = Track([*shots[:i - 1], before._replace(t_fin=t), after._replace(t_ini=t), *shots[i + 1:]])
        editor.status(f"Cambio a V{after.camera + 1} en {clock(t)} · {t - after.t_ini:+.2f} s · Esc cancela")
        editor._dibujar_timeline()

    def _release(self, event, g):
        drag, self.drag = self.drag, None
        if not drag or drag["kind"] == "scrub":
            return
        if not drag["preview"]:
            self._pick(event, g)
            return
        shots, i = drag["track"].shots, drag["index"]
        if drag["track"] is self.a.track and drag["t"] != shots[i].t_ini:
            shortest = PACES[self.a.doc["pace"]].shortest
            self._fix(correction(shots[i - 1], shots[i], drag["t"], shortest), "mover el cambio", drag["t"])
        else:
            self.editor.status("El cambio sigue en su sitio.")
            self.editor._dibujar_timeline()

    def cancel(self):
        """Give up the change being dragged. True if there was one."""
        if not self.drag or self.drag["kind"] != "border":
            return False
        self.drag = None
        self.editor.status("Movimiento cancelado.")
        self.editor._dibujar_timeline()
        return True

    # ---- corrections ----
    def _fix(self, fixes, label, selected=None):
        try:
            self.selected = (fixes[0][0] + fixes[0][1]) / 2 if selected is None else selected
            self.a.fix(fixes, label)
            self.editor.status("Plano corregido · Deshacer lo recupera" if fixes[0][2] is not None
                               else "Este tramo vuelve a seguir a las voces")
        except (ValueError, OSError) as error:
            self.editor.status(str(error))
            self.editor._dibujar_timeline()

    def menu(self, event, menu):
        g = self._over(event)
        if not g:
            return False
        t = self.editor._x2t(event.x, g)
        shot = self.a.track.at(t)
        self.select(t)
        menu.add_command(label=f"Plano · {clock(shot.t_ini)} – {clock(shot.t_fin)}", state="disabled")
        self.choices(menu, shot.t_ini, shot.t_fin, shot.camera)
        if self.editor.loop:
            choices = tk.Menu(menu, tearoff=False)
            self.choices(choices, *self.editor.loop)
            menu.add_cascade(label="Usar en el rango marcado", menu=choices)
        menu.add_separator()
        menu.add_command(label="Cámaras y voces…", command=self.a.open)
        menu.add_command(label=("✓ " if self.a.follow else "") + "Ver los planos en el monitor",
                         command=lambda: self.a.set_follow(not self.a.follow))
        return True

    def choices(self, menu, start, end, current=None):
        for i in range(len(self.a.cameras)):
            menu.add_command(label=f"{'✓ ' if i == current else ''}Usar V{i + 1} · {self.name(i)}",
                             command=lambda i=i: self._fix([(start, end, i)], f"usar V{i + 1}"))
        if self.corrected(start, end):
            menu.add_command(label="Volver al automático",
                             command=lambda: self._fix([(start, end, None)], "volver al automático"))
