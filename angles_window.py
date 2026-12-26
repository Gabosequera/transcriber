"""Patchbay that connects people and microphones to cameras, and shows the result.

The window keeps no decisions. Every edit goes through the controller, which saves it, makes
it undoable and calls `refresh` back. Playback only calls `tally`."""

from __future__ import annotations

import itertools
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from bisect import bisect_right
from types import SimpleNamespace

import customtkinter as ctk

import editorial_angles as angles
from angles_control import PACES, color
from cameras_ui import MUTED, WARNING
from editorial_layers import clock
from editorial_trims import kept_segments
from toolbar_ui import Tooltip

BACK, PANEL, CARD, RAISED = "#16191e", "#111317", "#22272f", "#2c343f"
EDGE, BUTTON, TEXT, FAINT, PLAIN = "#38414d", "#343d49", "#d5dde7", "#6f7c8d", "#aab6c6"
AIR, ACCENT = "#e5534b", "#80b7ff"
HINT = "Arrastra de una persona a cada cámara donde aparece. Una cámara general puede llevar varias."
GRAB = 5  # px. Movement that turns a click into a drag.
REACH = 8  # px. Distance to a cable that still counts as touching it.
SHARP = 4  # Horizontal detail of the strip before it is averaged down to the screen.


# ---- words ----
def join(names, word="y"):
    """«Gabe, Mami y Ana», with the change of conjunction that Spanish asks for."""
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    last = names[-1].lower()
    if word == "y" and last.startswith(("i", "í", "hi")) and not last.startswith(("hia", "hie")):
        word = "e"
    elif word == "o" and last.startswith(("o", "ó", "ho")):
        word = "u"
    return ", ".join(names[:-1]) + f" {word} {names[-1]}"


def few(names, limit=4):
    """Name a few people and count the rest."""
    names = list(names)
    if len(names) <= limit:
        return names
    return names[:limit - 1] + [f"{len(names) - limit + 1} más"]


def microphone(row):
    label = row["microphone"]
    return label if label.lower().startswith("mic") else "Micrófono " + label


def connections(document, rows, pictures):
    """The known voices in each camera, in the form the engine uses."""
    known = {row["id"] for row in rows}
    return [frozenset(v) & known for v in (document["cameras"] + [[]] * pictures)[:pictures]]


def tightest(seen, people):
    """Cameras that hold most of `people` with the fewest others, as the director weighs them.

    Several when they tie. None when each one would leave out all but one of several voices."""
    people = frozenset(people)
    held = max((len(s & people) for s in seen), default=0)
    if held < min(2, max(1, len(people))):
        return []
    size = min(len(s) for s in seen if len(s & people) == held)
    # Of two cameras with the same people, the first one leads and the other only gives variety.
    return [i for i, s in enumerate(seen) if len(s & people) == held and len(s) == size and s not in seen[:i]]


def rules(seen, rows):
    """What follows from the connections: [[(text, None, a voice id or a camera index)]]."""
    names = {row["id"]: row["label"] for row in rows}

    def line(before, target, otherwise="se queda en una de esas personas"):
        shown = [part for i in target for part in ((" o ", None), (f"V{i + 1}", i))][1:]
        return before + [("  →  ", None)] + (shown or [(otherwise, None)])

    def named(people):
        return [part for v in people for part in ((" + ", None), (names[v], v))][1:]

    shared = sorted({s for s in seen if len(s) > 1}, key=lambda s: (len(s), seen.index(s)))
    result = [line([(names[v], v), (" habla", None)], tightest(seen, [v]),
                   "cuenta como pausa" if shared else "se mantiene el plano") for v in names]
    # The director does not wait for someone that no camera shows.
    names = {v: names[v] for v in names if any(v in s for s in seen)}
    partial = [s for s in shared if len(s) < len(names)]
    groups = [g for size in range(2, len(names) + 1) for g in itertools.combinations(names, size)] \
        if len(names) <= 3 else []
    if len(groups) == 1 or len({tuple(tightest(seen, g)) for g in groups}) > 1:
        result += [line(named(g) + [(" a la vez", None)], tightest(seen, g)) for g in groups]
    elif len(names) > 1:
        # Beyond three people the combinations explode, so each shared camera explains itself, tightest first.
        for group in partial if len(names) > 3 else ():
            people = [v for v in names if v in group]
            result.append(line(named(people) + [(" a la vez", None)] if len(people) == 2 else
                               [("Dos o más de " + join(few([names[v] for v in people])), None)],
                               tightest(seen, people)))
        whole = [i for i in tightest(seen, names) if len(seen[i]) == len(names)]
        result.append(line([("Otras combinaciones" if partial and len(names) > 3 else "Dos o más a la vez", None)],
                           whole, "la cámara que reúne a más" if partial else "se queda en una de esas personas"))
    if shared:
        result.append(line([("Pausa larga", None)], [seen.index(s) for s in shared if len(s) == len(shared[-1])]))
    return result


def role(seen, camera, rows, variety=True):
    """What a camera does with its connections, in one sentence."""
    names = {row["id"]: row["label"] for row in rows}
    people = [v for v in names if v in seen[camera]]
    if not people:
        return "Sin conectar: no se usa"
    first = seen.index(seen[camera])
    if first < camera:
        return (f"Se alterna con V{first + 1} en los planos largos" if variety
                else f"No se usa: V{first + 1} muestra lo mismo")
    alone = [names[v] for v in people if camera in tightest(seen, [v])]
    if len(people) == 1:
        return f"Sale cuando habla {names[people[0]]}"
    if len(alone) == len(people):
        return f"Sale cuando habla {join(few(alone), 'o')}, por separado o a la vez"
    if len(people) == 2:
        together = f"{join(names[v] for v in people)} hablan a la vez"
    elif all(s <= seen[camera] for s in seen):
        together = "hablan varios a la vez"
    else:
        together = f"hablan a la vez dos o más de {join(few([names[v] for v in people]))}"
    return f"Sale cuando habla {join(few(alone), 'o')} y cuando {together}" if alone else f"Entra cuando {together}"


def wrap(text, measure, width, lines=1):
    """Break into at most `lines` that fit `width`. What does not fit ends in an ellipsis."""
    def cut(rest):
        if measure(rest) <= width:
            return rest
        while rest and measure(rest + "…") > width:
            rest = rest[:-1]
        return rest.rstrip() + "…"

    result, words = [], text.split()
    while words and len(result) < lines - 1:
        n = 1
        while n < len(words) and measure(" ".join(words[:n + 1])) <= width:
            n += 1
        result.append(cut(" ".join(words[:n])))
        words = words[n:]
    return "\n".join(result + ([cut(" ".join(words))] if words else []))


def percent(share):
    return f"{share * 100:.0f} %"


def lasting(seconds):
    if seconds < 60:
        return f"{seconds:.0f} s"
    return f"{int(seconds) // 60} min {int(seconds) % 60} s"


def mix(first, second, amount):
    """`first` faded into `second`, where 1 is all of `second`."""
    a, b = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (first, second))
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b))


class Program:
    """Time of the episode without its cuts, which is what the strip draws."""

    def __init__(self, cuts, length):
        self.kept = kept_segments(cuts, 0.0, length, min_keep=0) or [(0.0, float(length))]
        self.sources = [a for a, _ in self.kept]
        self.starts, at = [], 0.0
        for a, b in self.kept:
            self.starts.append(at)
            at += b - a
        self.total = max(at, 0.001)

    def at(self, t):
        """Position of a time of Fuente. Inside a cut it is the join."""
        i = bisect_right(self.sources, t) - 1
        if i < 0:
            return 0.0
        a, b = self.kept[i]
        return self.starts[i] + min(t, b) - a

    def source(self, position):
        """Time of Fuente shown at a position."""
        i = max(0, bisect_right(self.starts, position) - 1)
        a, b = self.kept[i]
        return min(b, a + max(0.0, position - self.starts[i]))

    def runs(self, shots):
        """[[start, end, camera]] of the program, joining the same camera across a cut."""
        result = []
        for (a, b), start in zip(self.kept, self.starts):
            for x, y, camera in angles.split(shots, a, b):
                if result and result[-1][2] == camera:
                    result[-1][1] = start + y - a
                else:
                    result.append([start + x - a, start + y - a, camera])
        return result


def picture(camera, t, width=320):
    """Frame of a camera at a time of Fuente, or the nearest one it recorded."""
    import medios
    import media_sequence as seq

    found = seq.locate(camera, t)
    if found is None:
        # A camera that is not recording yet must still be recognisable.
        _, a, b = min(seq.spans(camera["parts"]), key=lambda s: max(s[1] - t, t - s[2]))
        found = seq.locate(camera, min(max(t, a), max(a, b - seq.HOLD)))
    if found is None:
        return None
    return medios.frame_preview(found[0]["path"], found[1], max_w=width)


# ---- drawing ----
def plate(canvas, x0, y0, x1, y1, radius, fill, **options):
    """Rectangle with round corners: a smaller one with a thick outline, whose joints the system smooths."""
    r = min(radius, (x1 - x0) / 2, (y1 - y0) / 2)
    return canvas.create_polygon(x0 + r, y0 + r, x1 - r, y0 + r, x1 - r, y1 - r, x0 + r, y1 - r, fill=fill,
                                 outline=fill, width=2 * r, joinstyle="round", **options)


def framed(canvas, x0, y0, x1, y1, radius, fill, edge):
    """Plate with a border: (border item, inside item, radius)."""
    return (plate(canvas, x0, y0, x1, y1, radius, edge),
            plate(canvas, x0 + 1, y0 + 1, x1 - 1, y1 - 1, radius - 1, fill), radius)


def disc(canvas, x, y, r, **options):
    return canvas.create_oval(x - r, y - r, x + r, y + r, **options)


def curve(x0, y0, x1, y1):
    """Control points of a cable that leaves and arrives horizontally."""
    pull = max(30, abs(x1 - x0) * 0.45)
    return x0, y0, x0 + pull, y0, x1 - pull, y1, x1, y1


def sample(points, steps=24):
    """Points along a cubic curve."""
    x0, y0, x1, y1, x2, y2, x3, y3 = points
    result = []
    for n in range(steps + 1):
        t = n / steps
        a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
        result.append((a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3))
    return result


def trace(points):
    """Vertices to draw a curve. Tk rounds each one to a whole point, which makes a smooth line wobble,
    so only those that already fall on one are used."""
    path = sample(points, 400)
    result, last, best = [*path[0]], path[0], None
    for x, y in path[1:-1]:
        gone = max(abs(x - last[0]), abs(y - last[1]))
        if gone < 5:
            continue
        error = max(abs(x - round(x)), abs(y - round(y)))
        if best is None or error < best[0]:
            best = error, (x, y)
        if gone > 14:
            last, best = best[1], None
            result += last
    return result + [*path[-1]]


def distance(path, x, y):
    best = float("inf")
    for (ax, ay), (bx, by) in zip(path, path[1:]):
        dx, dy = bx - ax, by - ay
        t = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / ((dx * dx + dy * dy) or 1)))
        best = min(best, (ax + t * dx - x) ** 2 + (ay + t * dy - y) ** 2)
    return best ** 0.5


class AnglesWindow(ctk.CTkToplevel):
    """Nodes are ("voice", id), ("mic", track id) and ("camera", index). Cables join a voice and a camera."""

    def __init__(self, controller):
        super().__init__(controller.w.f, fg_color=BACK)
        self.controller = controller
        self.closed = False
        self.aqua = self.tk.call("tk", "windowingsystem") == "aqua"
        self._timers = {}
        self._frames, self._photos = {}, {}
        self._results, self._batch = queue.Queue(), 0
        self._nodes, self._cables, self._sizes = {}, {}, {}
        self._link = self._target = self._over = self._press = None
        self._dragging = False
        self._air, self._talking, self._mark = None, frozenset(), None
        self._own = None  # Camera that the clip of Montaje under the playhead has for itself.
        self._drawn = False
        self.k = 0
        self.title("Cámaras y voces")
        self.geometry("940x660")
        self.minsize(760, 540)
        self.protocol("WM_DELETE_WINDOW", controller.close)
        self._time = self._still = controller.w.editor._src_of(controller.w.editor.t_play)[0]
        self._build()
        self._read()
        self._shoot()
        self.bind("<Escape>", self._escape)
        self.bind("<space>", self._play)
        for key in ("z", "Z"):
            self.bind(f"<{'Command' if self.aqua else 'Control'}-{key}>", self._undo)
        self._later("raise", 120, self.lift)

    def destroy(self):
        self.closed = True
        self._batch += 1
        for timer in self._timers.values():
            self.after_cancel(timer)
        self._timers.clear()
        super().destroy()

    def _later(self, name, ms, run, *, keep=False):
        """One pending call per name, all cancelled with the window. `keep` respects the one waiting."""
        if self.closed or (keep and name in self._timers):
            return
        if name in self._timers:
            self.after_cancel(self._timers[name])

        def fire():
            self._timers.pop(name, None)
            run()

        self._timers[name] = self.after(ms, fire)

    # ---- layout ----
    def _build(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 0))
        ctk.CTkLabel(head, text="Cámaras y voces", font=ctk.CTkFont(size=17, weight="bold")).pack(side="left")
        self.switch = ctk.CTkSwitch(
            head, text="Cambiar de cámara según quién habla", text_color=TEXT,
            command=lambda: self._option("active", bool(self.switch.get()),
                                         "encender" if self.switch.get() else "apagar"))
        self.switch.pack(side="right")
        self.hint = ctk.CTkLabel(self, text=HINT, text_color=MUTED, anchor="w", height=22)
        self.hint.pack(fill="x", padx=16, pady=(2, 6))

        # The bottom is packed first: when the window shrinks, the patchbay gives way.
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(side="bottom", fill="x", padx=16, pady=(4, 12))
        self.done = ctk.CTkButton(foot, text="Listo", width=80, fg_color=BUTTON, command=self.controller.close)
        self.done.pack(side="right")
        self.export_button = ctk.CTkButton(
            foot, text="Exportar a Premiere (.xml)…", width=200,
            command=lambda: self.controller.w.projects.export_timeline(".xml"))
        self.export_button.pack(side="right", padx=8)
        self.blue = self.export_button.cget("fg_color")
        self.problem = ctk.CTkLabel(foot, text="", text_color=WARNING, anchor="w", justify="left")
        self.problem.pack(side="left", fill="x", expand=True)
        foot.bind("<Configure>", lambda _e: self._later("warn", 15, self._warn))
        self.foot = foot

        tools = ctk.CTkFrame(self, fg_color="transparent")
        tools.pack(side="bottom", fill="x", padx=16, pady=6)
        ctk.CTkLabel(tools, text="Ritmo", text_color=MUTED).pack(side="left", padx=(0, 7))
        self.pace = ctk.CTkSegmentedButton(tools, values=list(PACES.values()), height=26, command=self._pace)
        self.pace.pack(side="left")
        self.variety = ctk.CTkCheckBox(
            tools, text="Variar los planos largos", text_color=TEXT, checkbox_width=18, checkbox_height=18,
            command=lambda: self._option("variety", bool(self.variety.get()), "variar los planos largos"))
        self.variety.pack(side="left", padx=14)
        self.spread_button = ctk.CTkButton(tools, text="Repartir", width=78, height=26, fg_color=BUTTON,
                                           command=self._spread)
        self.spread_button.pack(side="right")
        Tooltip(self.pace, "Cuánto tarda en cambiar de cámara. Tranquilo hace planos más largos.")
        Tooltip(self.variety, "Si alguien habla mucho rato, muestra unos segundos otra cámara donde también aparece.")
        Tooltip(self.spread_button, "Vuelve a la propuesta: una cámara por persona y las demás para todas a la vez.")
        self.unfix_button = ctk.CTkButton(tools, text="", width=150, height=26, fg_color=BUTTON,
                                          command=lambda: self._option("fixes", [], "quitar correcciones"))

        self.strip = tk.Canvas(self, bg=BACK, highlightthickness=0, height=70, cursor=self._hand)
        self.strip.pack(side="bottom", fill="x", padx=16)
        self.rules = tk.Canvas(self, bg=BACK, highlightthickness=0, height=28)
        self.rules.pack(side="bottom", fill="x", padx=16, pady=(8, 8))

        self.banner = ctk.CTkFrame(self, fg_color="#1d2c40")
        ctk.CTkButton(self.banner, text="Usar estas cámaras", width=150, height=28, command=self._accept).pack(
            side="right", padx=8, pady=7)
        ctk.CTkLabel(self.banner, text_color=TEXT, anchor="w", justify="left",
                     text="Propuesta sin guardar: una cámara por persona y las demás para varias voces a la vez."
                     ).pack(side="left", padx=11)
        self.bench = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=8)
        self.bench.pack(fill="both", expand=True, padx=14)
        self.patch = tk.Canvas(self.bench, bg=PANEL, highlightthickness=0, height=60)
        self.scroll = ctk.CTkScrollbar(self.bench, command=self.patch.yview)
        self.patch.configure(yscrollcommand=self.scroll.set, yscrollincrement=1)
        self.patch.pack(side="left", fill="both", expand=True, padx=6, pady=6)

        for canvas in (self.patch, self.rules, self.strip):
            canvas.bind("<Configure>", lambda _e: self._later("draw", 15, self._draw))
        for event, run in (("<Motion>", self._move), ("<Leave>", self._leave), ("<ButtonPress-1>", self._down),
                           ("<B1-Motion>", self._drag), ("<ButtonRelease-1>", self._up),
                           ("<MouseWheel>", self._wheel)):
            self.patch.bind(event, run)
        if self.aqua and self.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):
            # Tk 9 reports the trackpad apart from the wheel.
            self.patch.bind("<TouchpadScroll>", lambda e: self._roll(
                int(self.tk.call("::tk::PreciseScrollDeltas", e.delta)[1])))
        self.strip.bind("<Motion>", self._peek)
        self.strip.bind("<Leave>", lambda _e: self.strip.itemconfigure("peek", state="hidden"))
        self.strip.bind("<Button-1>", self._seek)
        self.strip.bind("<B1-Motion>", self._seek)

    @property
    def _hand(self):
        return "pointinghand" if self.aqua else "hand2"

    def _scale(self):
        """Plain canvases do not follow the interface scale by themselves."""
        k = ctk.ScalingTracker.get_widget_scaling(self)
        if k != self.k:
            self.k = k
            family = ctk.ThemeManager.theme["CTkFont"]["family"]
            self.fonts = {name: tkfont.Font(self, family=family, size=-round(size * k), weight=weight)
                          for name, size, weight in (("name", 13, "bold"), ("strong", 11, "bold"),
                                                     ("small", 11, "normal"), ("tag", 9, "bold"))}

    # ---- content ----
    def _read(self):
        """Take everything the window draws from the controller."""
        c = self.controller
        self.document, self.rows, self.pictures = c.ensure(), c.voices, c.cameras
        self.proposal = c.doc is None
        self.seen = connections(self.document, self.rows, len(self.pictures))
        self.people = {row["id"]: row["label"] for row in self.rows}
        # A colour always means a camera. Each person takes that of the one seen when they speak.
        self.tints = {v: next((color(i) for i in tightest(self.seen, [v])), PLAIN) for v in self.people}
        self.mics = {}
        for row in self.rows:
            self.mics.setdefault(row["track"], []).append(row)
        self.track = angles.Track(c.shots(self.document)) if self.proposal else c.track
        cuts = list(c.cuts)
        self.program = Program(cuts, c.w.info["duracion"])
        self.totals = angles.summary(self.track.shots, cuts, len(self.pictures))

        # A proposal does nothing yet, and the window must not look as if it did.
        (self.switch.select if self.document["active"] and not self.proposal else self.switch.deselect)()
        self.done.configure(text="Cerrar" if self.proposal else "Listo")
        (self.variety.select if self.document["variety"] else self.variety.deselect)()
        self.pace.set(PACES[self.document["pace"]])
        fixes = len(self.document["fixes"])
        if fixes:
            self.unfix_button.configure(text=f"Quitar correcciones ({fixes})")
            self.unfix_button.pack(side="right", padx=8)
        else:
            self.unfix_button.pack_forget()
        if self.proposal:
            self.banner.pack(fill="x", padx=14, pady=(0, 8), before=self.bench)
        else:
            self.banner.pack_forget()
        self.export_button.configure(state="disabled" if self.proposal else "normal",
                                     fg_color=BUTTON if self.proposal else self.blue)
        self.missing = angles.problems(self.document, self.rows, len(self.pictures))
        self._warn()

    def _warn(self):
        """What is missing, in the room that the buttons leave."""
        found = self.missing
        room = self.foot.winfo_width() - (300 * ctk.ScalingTracker.get_widget_scaling(self))
        measure = tkfont.Font(font=self.problem._label.cget("font")).measure
        text = " ".join(found[:2]) + (f" Y {len(found) - 2} más." if len(found) > 2 else "")
        if len(found) > 1 and measure(text) > 1.8 * room:
            text = f"{found[0]} Y {len(found) - 1} más."
        self.problem.configure(text=wrap(text, measure, max(80, room), 2) if room > 0 else "")

    def refresh(self):
        """Decisions, cuts or voices changed."""
        if self.closed:
            return
        if not self.controller.available:
            self.controller.close()
            return
        known = {self._files(camera) for camera in self.pictures}
        self._press = None  # The card under a drag in progress may no longer exist.
        self._unlink()
        self._read()
        if {self._files(camera) for camera in self.pictures} - known:
            self._shoot()
        self._draw()

    def _say(self, text=HINT, warning=False):
        self.hint.configure(text=text, text_color=WARNING if warning else MUTED)

    def _draw(self):
        if self.closed or self.patch.winfo_width() < 50:
            return
        self._scale()
        self._draw_rules()
        self._draw_patch()
        self._draw_strip()
        self._drawn = True
        self._show_tally(force=True)

    def _line(self, parts, limit=170):
        """[(text, colour, font)] of a phrase where each person and camera keeps its colour."""
        result = []
        for text, who in parts:
            if who is None:
                result.append((text, TEXT, self.fonts["small"]))
            else:
                font = self.fonts["strong"]
                result.append((wrap(text, font.measure, limit * self.k), color(who) if isinstance(who, int)
                               else self.tints[who], font))
        return result

    def _write(self, canvas, x, y, line):
        for text, fill, font in line:
            canvas.create_text(x, y, text=text, anchor="w", fill=fill, font=font)
            x += font.measure(text)

    def _draw_rules(self):
        c, k = self.rules, self.k
        c.delete("all")
        room, x, y, height, gap = c.winfo_width(), 0, 0, 24 * k, 6 * k
        rows = rules(self.seen, self.rows)
        # With many people the list would leave no room for the connections, which already say the same.
        lines = max(2, int((self.winfo_height() - 330 * k) / 3 / (height + gap)))
        for n, parts in enumerate(rows):
            line = self._line(parts)
            width = sum(font.measure(text) for text, _, font in line) + 18 * k
            if x and x + width > room:
                if y + height + gap >= lines * (height + gap):
                    c.create_text(room, y + height / 2, anchor="e", text=f"+{len(rows) - n}", fill=MUTED,
                                  font=self.fonts["small"], tags="rest")
                    x = room
                    break
                x, y = 0, y + height + gap
            plate(c, x, y, x + width, y + height, 6 * k, CARD)
            self._write(c, x + 9 * k, y + height / 2, line)
            x += width + gap
        c.configure(height=round(y + height + 1) if x else 1)

    # ---- patchbay ----
    def _draw_patch(self):
        c, k = self.patch, self.k
        c.delete("all")
        self._nodes, self._cables, self._sizes, self._over = {}, {}, {}, None
        width, height = c.winfo_width(), c.winfo_height()
        gap, title = 10 * k, 30 * k
        groups = [(track, rows, len(rows) > 1) for track, rows in self.mics.items()]
        # Cards shrink to fit the window. Below their smallest size the patchbay scrolls.
        fixed = sum(gap + (title + 6 * k + 5 * k * (len(rows) - 1) if shared else 0) for _, rows, shared in groups)
        person = min(68 * k, max(40 * k, (height - fixed - gap) / max(1, len(self.rows))))
        shot = min(106 * k, max(46 * k, (height - gap) / max(1, len(self.pictures)) - gap))
        left = fixed - gap + person * len(self.rows)
        right = (shot + gap) * len(self.pictures) - gap
        whole = max(height, left + 2 * gap, right + 2 * gap)
        x0, x1 = 4 * k, 4 * k + min(300 * k, max(200 * k, width * 0.27))
        x2, x3 = width - 6 * k - min(430 * k, max(300 * k, width * 0.42)), width - 6 * k

        y = (whole - left) / 2
        for track, rows, shared in groups:
            if shared:
                bottom = y + title + person * len(rows) + 5 * k * (len(rows) - 1) + 6 * k
                self._draw_mic(track, rows, x0, y, x1, bottom, title)
                y += title
            for row in rows:
                self._draw_person(row, x0 + (12 * k if shared else 0), y, x1, y + person, shared)
                y += person + (5 * k if shared else 0)
            y += gap + (k if shared else 0)
        y = (whole - right) / 2
        for camera in range(len(self.pictures)):
            self._draw_camera(camera, x2, y, x3, y + shot)
            y += shot + gap
        self._draw_cables()
        c.create_line(0, 0, 0, 0, width=4 * k, capstyle="round", joinstyle="round", state="hidden", tags="wire")
        disc(c, 0, 0, 5 * k, outline="", state="hidden", tags="plug")
        disc(c, 0, 0, 10 * k, fill=AIR, outline=PANEL, width=2, state="hidden", tags="cross")
        for sign in (1, -1):
            c.create_line(-3.5 * k, -3.5 * k * sign, 3.5 * k, 3.5 * k * sign, fill="white", width=2,
                          capstyle="round", state="hidden", tags="cross")
        c.configure(scrollregion=(0, 0, width, whole))
        if whole > height + 1:
            self.scroll.pack(side="right", fill="y", padx=(0, 3), pady=6)
        else:
            self.scroll.pack_forget()
            c.yview_moveto(0)
        for key in self._nodes:
            self._paint(key)

    def _node(self, key, box, port, accent, card):
        self._nodes[key] = SimpleNamespace(box=box, port=port, accent=accent, card=card, style=None)

    def _draw_mic(self, track, rows, x0, y0, x1, y1, title):
        c, k = self.patch, self.k
        framed(c, x0, y0, x1, y1, 9 * k, BACK, EDGE)
        card = framed(c, x0 + 3 * k, y0 + 3 * k, x1 - 3 * k, y0 + title - 3 * k, 7 * k, BACK, BACK)
        name, count = self.fonts["strong"], f"{len(rows)} personas"
        used = self.fonts["small"].measure(count)
        y = y0 + title / 2
        c.create_text(x0 + 12 * k, y, anchor="w", fill=MUTED, font=name,
                      text=wrap(microphone(rows[0]), name.measure, x1 - x0 - used - 46 * k))
        c.create_text(x1 - 16 * k, y, anchor="e", fill=FAINT, font=self.fonts["small"], text=count)
        self._node(("mic", track), (x0, y0, x1, y0 + title), (x1, y), PLAIN, card)
        disc(c, x1, y, 6 * k, fill=PANEL, outline=PLAIN, width=2)

    def _draw_person(self, row, x0, y0, x1, y1, shared):
        c, k = self.patch, self.k
        accent, y = self.tints[row["id"]], (y0 + y1) / 2
        card = framed(c, x0, y0, x1, y1, 8 * k, CARD, EDGE)
        r = min(16 * k, (y1 - y0) / 2 - 6 * k)
        halo = disc(c, x0 + 12 * k + r, y, r + 3 * k, outline=accent, width=2, state="hidden")
        disc(c, x0 + 12 * k + r, y, r, fill=mix(accent, CARD, 0.72), outline="")
        c.create_text(x0 + 12 * k + r, y, text=row["label"].strip()[:1].upper(), fill=accent, font=self.fonts["name"])
        at, room = x0 + 22 * k + 2 * r, x1 - x0 - 38 * k - 2 * r
        lost = not any(row["id"] in s for s in self.seen)
        below = ("Sin cámara" if lost else "" if shared else "Su propio micrófono"
                 if row["microphone"] == row["label"] else microphone(row))
        c.create_text(at, y - (8 * k if below else 0), anchor="w", fill=TEXT, font=self.fonts["name"],
                      text=wrap(row["label"], self.fonts["name"].measure, room))
        c.create_text(at, y + 9 * k, anchor="w", fill=WARNING if lost else FAINT, font=self.fonts["small"],
                      text=wrap(below, self.fonts["small"].measure, room))
        self._node(("voice", row["id"]), (x0, y0, x1, y1), (x1, y), accent, card)
        self._nodes["voice", row["id"]].halo = halo
        disc(c, x1, y, 6 * k, fill=accent, outline=PANEL, width=2)

    def _draw_camera(self, camera, x0, y0, x1, y1):
        c, k = self.patch, self.k
        accent, used = color(camera), bool(self.seen[camera])
        card = framed(c, x0, y0, x1, y1, 8 * k, CARD, EDGE)
        high = y1 - y0 - 10 * k
        wide = min(high * 16 / 9, (x1 - x0) * 0.4)
        high = min(high, wide * 9 / 16)
        tx, ty = x0 + 14 * k, (y0 + y1 - high) / 2
        c.create_rectangle(tx, ty, tx + wide, ty + high, fill=PANEL, outline="")
        c.create_text(tx + wide / 2, ty + high / 2, text=f"V{camera + 1}", fill=mix(accent, PANEL, 0.5),
                      font=self.fonts["name"])
        self._sizes[camera] = round(wide), round(high)
        c.create_image(tx, ty, image=self._photo(camera), anchor="nw", tags=f"photo{camera}")
        tag = self.fonts["tag"].measure("AL AIRE") + 10 * k
        plate(c, tx + 3 * k, ty + 3 * k, tx + 3 * k + tag, ty + 17 * k, 4 * k, AIR, state="hidden",
              tags=f"air{camera}")
        c.create_text(tx + 3 * k + tag / 2, ty + 10 * k, text="AL AIRE", fill="white", font=self.fonts["tag"],
                      state="hidden", tags=f"air{camera}")
        at = tx + wide + 11 * k
        room, name, small = x1 - at - 9 * k, self.fonts["name"], self.fonts["small"]
        number = f"V{camera + 1}  "
        lines = max(1, min(3, int((y1 - y0 - 26 * k) / (14 * k))))
        text = wrap(role(self.seen, camera, self.rows, self.document["variety"]), small.measure, room, lines)
        lines = text.count("\n") + 1
        top = (y0 + y1) / 2 - (17 * k + 14 * k * lines) / 2 + 8 * k
        c.create_text(at, top, text=number, anchor="w", fill=accent, font=name)
        c.create_text(at + name.measure(number), top, anchor="w", fill=TEXT if used else MUTED, font=name,
                      text=wrap(self.pictures[camera]["label"], name.measure, room - name.measure(number)))
        c.create_text(at, top + 10 * k, text=text, anchor="nw", fill=MUTED if used else FAINT, font=small)
        self._node(("camera", camera), (x0, y0, x1, y1), (x0, (y0 + y1) / 2), accent, card)

    def _draw_cables(self):
        """Curves behind the cards. Each one arrives at its own socket so that they never merge."""
        c, k = self.patch, self.k
        off = not self.document["active"]
        for camera, people in enumerate(self.seen):
            node = self._nodes["camera", camera]
            x0, y0, _, y1 = node.box
            voices = [v for v in self.people if v in people]
            step = min(15 * k, (y1 - y0 - 14 * k) / max(1, len(voices)))
            for n, voice in enumerate(voices):
                y = (y0 + y1) / 2 + (n - (len(voices) - 1) / 2) * step
                start = self._nodes["voice", voice].port
                points = curve(*start, x0, y)
                shape = trace(points)
                line = c.create_line(shape, capstyle="round", joinstyle="round", width=3 * k)
                # A dark edge separates the cables that cross, once they have left their common socket.
                clear = [v for x, y in zip(shape[::2], shape[1::2]) if x > start[0] + 40 * k for v in (x, y)]
                back = c.create_line(clear if len(clear) > 3 else shape, joinstyle="round", fill=PANEL, width=7 * k)
                c.tag_lower(line)
                c.tag_lower(back)
                self._cables[voice, camera] = SimpleNamespace(
                    line=line, path=sample(points), style=None,
                    color=mix(node.accent, PANEL, 0.6) if off else node.accent)
                disc(c, x0, y, min(5 * k, step / 2), fill=node.accent, outline=PANEL, width=1)
            if not voices:
                disc(c, x0, (y0 + y1) / 2, 6 * k, fill=PANEL, outline=node.accent, width=2)

    def _paint(self, key):
        """State of one card: chosen, possible, under the pointer or live."""
        node = self._nodes.get(key)
        if node is None:
            return
        kind, who = key
        live = who == self._air if kind == "camera" else who in self._talking
        if key in (self._link, self._target):
            style = (RAISED, node.accent, 2)
        elif self._link and self._fits(key):
            style = (RAISED if key == self._over else CARD, ACCENT, 1)
        elif live and kind != "mic":
            style = (RAISED, AIR if kind == "camera" else node.accent, 2)
        elif key == self._over:
            style = (RAISED, FAINT, 1)
        else:
            style = (BACK, BACK, 1) if kind == "mic" else (CARD, EDGE, 1)
        if style != node.style:
            node.style = style
            border, inside, radius = node.card
            self.patch.itemconfigure(border, fill=style[1], outline=style[1])
            # The inside gives up the thickness of the border.
            self.patch.itemconfigure(inside, fill=style[0], outline=style[0], width=2 * (radius - style[2]))

    def _paint_cables(self):
        """Bring forward the cables of what is under the pointer, or else of what is live."""
        focus = self._link or self._over
        voices = self._voices(focus) if focus and focus[0] in ("voice", "mic") else ()
        for (voice, camera), cable in self._cables.items():
            if focus is None:
                level = 1 if voice in self._talking and camera == self._air else 0
            elif focus[0] == "cable":
                level = 2 if focus[1] == (voice, camera) else 0
            else:
                level = 1 if voice in voices or focus == ("camera", camera) else -1
            if level != cable.style:
                cable.style = level
                self.patch.itemconfigure(cable.line, width=(3, 5, 6, 2)[level] * self.k,
                                         fill=mix(cable.color, PANEL, 0.65) if level < 0 else cable.color)

    # ---- pointer ----
    def _voices(self, key):
        return [row["id"] for row in self.mics.get(key[1], ())] if key[0] == "mic" else [key[1]]

    def _fits(self, key):
        """A connection always joins one side with the other."""
        return bool(self._link and key and key[0] != "cable"
                    and (key[0] == "camera") != (self._link[0] == "camera"))

    def _under(self, e):
        x, y = self.patch.canvasx(e.x), self.patch.canvasy(e.y)
        near = REACH * self.k
        for key, node in self._nodes.items():
            x0, y0, x1, y1 = node.box
            # The socket sticks out of its card.
            if x0 - (near if key[0] == "camera" else 0) <= x <= x1 + (0 if key[0] == "camera" else near) \
                    and y0 <= y <= y1:
                return key
        reach = [(distance(cable.path, x, y), key) for key, cable in self._cables.items()]
        if reach and min(reach)[0] <= near:
            return "cable", min(reach)[1]
        return None

    def _called(self, key):
        if key[0] == "camera":
            return f"V{key[1] + 1}"
        return self.people[key[1]] if key[0] == "voice" else self.mics[key[1]][0]["microphone"]

    def _pair(self, key):
        """(person or microphone, camera) of the link in progress and the card at its other end."""
        return (key, self._link[1]) if self._link[0] == "camera" else (self._link, key[1])

    def _joined(self, source, camera):
        return all(v in self.seen[camera] for v in self._voices(source))

    def _point(self, key):
        """Update what the pointer touches: cards, cables, the cross and the hint."""
        if self._link and key and key[0] == "cable":
            key = None
        old, self._over = self._over, key
        target = key if self._fits(key) else None
        past, self._target = self._target, target
        if key == old and target == past:
            return
        for item in (old, past, key):
            self._paint(item)
        self._paint_cables()
        c = self.patch
        c.configure(cursor=self._hand if key else "")
        if key and key[0] == "cable":
            voice, camera = key[1]
            x, y = self._cables[key[1]].path[12]
            c.itemconfigure("cross", state="normal")  # A hidden item has no bounds.
            box = c.bbox("cross")
            c.move("cross", x - (box[0] + box[2]) / 2, y - (box[1] + box[3]) / 2)
            c.tag_raise("cross")
            self._say(f"Pulsa el cable para quitar a {self.people[voice]} de V{camera + 1}.")
            return
        c.itemconfigure("cross", state="hidden")
        if target:
            source, camera = self._pair(target)
            joined, many = self._joined(source, camera), source[0] == "mic"
            who = f"todas las personas de {self._called(source)}" if many else self._called(source)
            if not joined:
                self._say(f"{'Suelta' if self._dragging else 'Pulsa'} para conectar {who} a V{camera + 1}.")
            elif self._dragging:
                self._say(f"V{camera + 1} ya tiene a {who}.")
            else:
                self._say(f"Pulsa para quitar a {who} de V{camera + 1}.")
        elif self._link:
            self._say({"camera": f"Elige quién aparece en {self._called(self._link)}. Esc cancela.",
                       "voice": f"Elige la cámara donde aparece {self._called(self._link)}. Esc cancela.",
                       "mic": f"Elige la cámara donde aparecen todas las personas de {self._called(self._link)}. "
                              "Esc cancela."}[self._link[0]])
        elif key and key[0] == "camera":
            label = self.pictures[key[1]]["label"]
            self._say(f"{self._called(key)}, {label}: arrastra hasta una persona, o pulsa y elige.")
        elif key:
            self._say(f"{self._called(key)}: arrastra hasta una cámara, o pulsa y elige.")
        else:
            self._say()

    def _start(self, key):
        self._unlink()
        self._link, self._over = key, None
        for item in self._nodes:
            self._paint(item)
        self._paint_cables()
        self.patch.tag_raise("wire")
        self.patch.tag_raise("plug")

    def _unlink(self):
        """Forget the cable in progress."""
        if self._link is None:
            return
        self._link = self._target = None
        self._dragging = False
        self.patch.itemconfigure("wire", state="hidden")
        self.patch.itemconfigure("plug", state="hidden")
        for item in self._nodes:
            self._paint(item)
        self._paint_cables()

    def _wire(self, e):
        """The cable that follows the pointer and settles on the card it can join."""
        node, c, r = self._nodes[self._link], self.patch, 5 * self.k
        x, y = self._nodes[self._target].port if self._target else (c.canvasx(e.x), c.canvasy(e.y))
        source = self._link if self._link[0] == "camera" else self._target
        fill = self._nodes[source].accent if source else node.accent
        ends = (x, y, *node.port) if self._link[0] == "camera" else (*node.port, x, y)
        c.coords("wire", *trace(curve(*ends)))
        c.coords("plug", x - r, y - r, x + r, y + r)
        c.itemconfigure("wire", state="normal", fill=fill)
        c.itemconfigure("plug", state="normal", fill=fill)

    def _move(self, e):
        self._point(self._under(e))
        if self._link:
            self._wire(e)

    def _leave(self, _e):
        if not self._dragging:
            self._point(None)

    def _down(self, e):
        self._press = (self._under(e), e.x, e.y)

    def _drag(self, e):
        if self._press is None:
            return
        key, x, y = self._press
        if not self._dragging:
            if key is None or key[0] == "cable" or max(abs(e.x - x), abs(e.y - y)) < GRAB:
                return
            self._start(key)
            self._dragging = True
        # Near an edge the patchbay moves, to reach the cards that do not fit.
        edge, height = 24 * self.k, self.patch.winfo_height()
        if e.y < edge or e.y > height - edge:
            self._roll(12 if e.y < edge else -12)
        self._move(e)

    def _up(self, e):
        if self._press is None:
            return
        (key, *_), self._press = self._press, None
        now = self._under(e)
        if self._dragging:
            if self._fits(now) and not self._joined(*self._pair(now)):
                self._join(*self._pair(now), True)
            else:
                self._unlink()
                self._point(now)
        elif now != key or key is None:
            self._unlink()
            self._point(None)
        elif key[0] == "cable":
            if self._link:
                self._unlink()
            else:
                self._join(("voice", key[1][0]), key[1][1], False)
        elif self._fits(key):
            source, camera = self._pair(key)
            self._join(source, camera, not self._joined(source, camera))
        elif key == self._link:
            self._unlink()
            self._over = None
            self._point(key)
        else:
            self._start(key)
            self._point(key)

    def _wheel(self, e):
        self._roll(e.delta * 6 if self.aqua and abs(e.delta) < 120 else e.delta / 120 * 42)

    def _roll(self, pixels):
        if self.patch.yview() != (0.0, 1.0):
            self.patch.yview_scroll(-round(pixels), "units")

    def _escape(self, _e=None):
        if self._link:
            self._press = self._over = None
            self._unlink()
            self._say()
        else:
            self.controller.close()
        return "break"

    # ---- edits ----
    def _change(self, label, document):
        try:
            self.controller.change(label, document)
        except (ValueError, OSError) as error:
            self.refresh()
            self._say(str(error), warning=True)

    def _join(self, source, camera, on):
        """Connect or remove a person, or everyone at a microphone."""
        name = self._called(source)
        self._unlink()
        document = self.controller.ensure()
        for voice in self._voices(source):
            document = angles.with_voice(document, camera, voice, on)
        self._say()
        self._change(f"{'conectar' if on else 'quitar'} {name} {'a' if on else 'de'} V{camera + 1}", document)

    def _option(self, key, value, label):
        self._change(label, dict(self.controller.ensure(), **{key: value}))

    def _pace(self, label):
        self._option("pace", next(key for key, text in PACES.items() if text == label), "ritmo " + label.lower())

    def _spread(self):
        self._option("cameras", angles.suggest(self.rows, len(self.pictures)), "repartir")

    def _accept(self):
        self._change("usar la propuesta", self.controller.ensure())

    def _play(self, _e):
        self.controller.w.editor.ejecutar("transport.play_pause")
        return "break"

    def _undo(self, e):
        self.controller.w.layers.undo(redo=bool(e.state & 1))
        return "break"

    # ---- strip ----
    def _draw_strip(self):
        """The whole edited episode: who speaks above, which camera shows it below."""
        from PIL import Image, ImageDraw, ImageTk

        c, k, program = self.strip, self.k, self.program
        c.delete("all")
        width, shots = c.winfo_width(), self.track.shots
        line = round((5 if len(self.rows) <= 4 else 3) * k)
        top, high = round(20 * k), round(22 * k)
        voices = (line + 2) * len(self.rows)
        whole = voices + 3 + high
        c.configure(height=top + whole + 2)
        self._write(c, 0, 8 * k, self._line(self._totals()))

        image = Image.new("RGB", (width * SHARP, whole), BACK)
        draw, scale = ImageDraw.Draw(image), width * SHARP / program.total
        activity = self.controller.activity
        for n, row in enumerate(self.rows):
            y, accent = n * (line + 2), self.tints[row["id"]]
            draw.rectangle((0, y, width * SHARP, y + line - 1), fill=PANEL)
            for a, b in activity.get(row["id"], ()):
                x0, x1 = program.at(a) * scale, program.at(b) * scale
                if x1 > x0:
                    draw.rectangle((x0, y, max(x0, x1 - 1), y + line - 1), fill=accent)
        y = voices + 3
        draw.rectangle((0, y, width * SHARP, whole), fill=PANEL)
        runs = program.runs(shots) if shots else []
        for a, b, camera in runs:
            x0, x1 = a * scale, b * scale
            # A seam between two blocks, only where it does not eat a short shot.
            draw.rectangle((x0, y, max(x0, x1 - (SHARP if x1 - x0 > 5 * SHARP else 0) - 1), whole), fill=color(camera))
        # The average shows how much each voice speaks. Two cameras averaged would be a colour that is neither.
        small = image.resize((width, whole), Image.BOX)
        small.paste(image.crop((0, y, width * SHARP, whole)).resize((width, high), Image.NEAREST), (0, y))
        self._strip_image = ImageTk.PhotoImage(small, master=self)
        c.create_image(0, top, image=self._strip_image, anchor="nw")
        middle = top + y + high / 2
        for a, b, camera in runs:
            if (b - a) * scale / SHARP > 24 * k:
                c.create_text((a + b) / 2 * scale / SHARP, middle, text=f"V{camera + 1}", fill=BACK,
                              font=self.fonts["strong"])
        if not runs:
            c.create_text(width / 2, middle, fill=MUTED, font=self.fonts["small"], text=(
                "Los cambios de cámara están apagados" if not self.document["active"]
                else "Aquí verás los cambios cuando haya dos cámaras conectadas"))
        c.create_text(width, 8 * k, anchor="e", fill=MUTED, font=self.fonts["small"], state="hidden", tags="peek")
        c.create_line(0, top, 0, top + whole, fill="white", width=2, state="hidden", tags="head")
        c.create_polygon(-5 * k, top - 5 * k, 5 * k, top - 5 * k, 0, top + 2 * k, fill="white", state="hidden",
                         tags="head")
        self._mark = None

    def _totals(self):
        totals = self.totals
        if not self.track.shots:
            return [("Episodio de " + clock(self.program.total).split(".")[0], None)]
        changes = totals["changes"]
        parts = [(f"{changes} cambio{'' if changes == 1 else 's'}", None),
                 (f"  ·  plano típico {lasting(totals['typical'])}", None)]
        for i, share in enumerate(totals["share"]):
            if share:
                parts += [("  ·  ", None), (f"V{i + 1}", i), (" " + percent(share), None)]
        return parts

    def _moment(self, e):
        return self.program.source(min(1.0, max(0.0, e.x / max(1, self.strip.winfo_width()))) * self.program.total)

    def _peek(self, e):
        t = self._moment(e)
        shot = self.track.at(t)
        camera = f"  ·  V{shot.camera + 1}" if shot else ""
        self.strip.itemconfigure("peek", state="normal", text=clock(t).split(".")[0] + camera)

    def _seek(self, e):
        """The editor counts in Fuente, or in the sequence while Montaje is open."""
        self._peek(e)
        t, editor = self._moment(e), self.controller.w.editor
        if editor.mapa_tiempo is not None:
            piece = next((p for p in editor.mapa_tiempo.pieces
                          if 0 <= t - p["source_ini"] < p["seq_fin"] - p["seq_ini"]), None)
            if piece is None:
                self._say("Ese momento no está en el montaje.", warning=True)
                return
            t = editor.mapa_tiempo.from_source(t, piece)
        self._say()
        editor._set_playhead(t)

    # ---- playback ----
    def tally(self, t, own=None):
        """Position of the monitor in Fuente, and the camera of its clip. Called many times per second."""
        if self.closed:
            return
        self._time, self._own = t, own
        if self._drawn:  # Playback may arrive before the first drawing, which ends by showing this.
            self._show_tally()
        self._later("rest", 700, self._rest, keep=True)

    def _show_tally(self, force=False):
        t = self._time
        shot = self.track.at(t)
        air = self._own if self._own is not None else shot.camera if shot else None
        talking = frozenset(self.controller.speaking(t)) if t is not None else frozenset()
        if force or air != self._air or talking != self._talking:
            before = {("voice", v) for v in self._talking} | {("camera", self._air)}
            now = {("voice", v) for v in talking} | {("camera", air)}
            self._air, self._talking = air, talking
            for key in before | now if force else before ^ now:
                node, state = self._nodes.get(key), "normal" if key in now else "hidden"
                self._paint(key)
                if node and key[0] == "camera":
                    self.patch.itemconfigure(f"air{key[1]}", state=state)
                elif node:
                    self.patch.itemconfigure(node.halo, state=state)
            self._paint_cables()
        x = None if t is None else round(self.program.at(t) / self.program.total * self.strip.winfo_width())
        if x != self._mark:
            if x is None or self._mark is None:
                self.strip.itemconfigure("head", state="hidden" if x is None else "normal")
            if x is not None:
                self.strip.move("head", x - (self.strip.coords("head")[0]), 0)
            self._mark = x

    # ---- thumbnails ----
    @staticmethod
    def _files(camera):
        return tuple(part["path"] for part in camera["parts"])

    def _rest(self):
        """Once the playhead stops somewhere else, the thumbnails follow it."""
        moved, self._still = self._time != self._still, self._time
        if moved:
            self._later("rest", 700, self._rest)
        elif self._time is not None and self._time != self._shown:
            self._shoot()

    def _shoot(self):
        """Read one frame per camera without holding the interface."""
        t = self._shown = 0.0 if self._time is None else self._time
        self._batch += 1
        batch, cameras, results = self._batch, list(self.pictures), self._results

        def work():
            for camera in cameras:
                if self._batch != batch:
                    return
                try:
                    image = picture(camera, t)
                except Exception:
                    image = None  # A camera that cannot be read keeps its placeholder.
                results.put((batch, self._files(camera), image))
            results.put((batch, None, None))

        threading.Thread(target=work, name="miniaturas", daemon=True).start()
        self._later("frames", 60, self._collect)

    def _collect(self):
        new = done = False
        while not self._results.empty():
            batch, files, image = self._results.get_nowait()
            if batch != self._batch:
                continue
            done = done or files is None
            if image is not None:
                self._frames[files] = image
                self._photos = {key: photo for key, photo in self._photos.items() if key[0] != files}
                new = True
        if not done:
            self._later("frames", 60, self._collect)
        for camera in self._sizes if new else ():
            self.patch.itemconfigure(f"photo{camera}", image=self._photo(camera))

    def _photo(self, camera):
        """Thumbnail at the size of its card, or nothing while there is no frame."""
        from PIL import Image, ImageOps, ImageTk

        size, files = self._sizes[camera], self._files(self.pictures[camera])
        if files not in self._frames or min(size) < 2:
            return ""
        if (files, size) not in self._photos:
            # One size at a time is enough, or a resize would pile them up.
            self._photos = {key: photo for key, photo in self._photos.items() if key[0] != files}
            frame = self._frames[files]
            same = abs(frame.width / frame.height - size[0] / size[1]) < 0.05
            image = ImageOps.fit(frame, size, Image.LANCZOS) if same else \
                ImageOps.pad(frame, size, Image.LANCZOS, color="black")
            self._photos[files, size] = ImageTk.PhotoImage(image, master=self)
        return self._photos[files, size]
