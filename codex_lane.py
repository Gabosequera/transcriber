"""Carril efímero de Fuente. El borrador no entra en las capas ni en los recortes activos.

Cada corte propuesto es una pieza que se ajusta, se conserva o se quita. Los cambios pasan por los métodos de
`DraftReview`, así que aquí solo se dibuja y se escucha el ratón."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from math import isfinite

import keymap
from editorial_io import explain
from editorial_layers import clock
from editorial_trims import MIN_CUT_SECONDS
from inspector.theme import BG, BORDER, MUTED, SURFACE, TEXT, WARNING

NAME = "codex:draft"
CUT = "#9471bd"  # Mismo origen IA que en los carriles de recortes.
PAUSE = "#527cad"  # El de los silencios.
KEPT = "#35a978"  # El verde de lo que ya decidió la persona.
STILL = "#3c5672"  # Una pausa que se queda: se ve, sin parecer un corte.
TOOLTIP = "codex-draft-tooltip"
BAND = 6  # px de más cuando los avisos comparten el carril con las piezas.
ISSUE_RANGE = "#493b26"
HEIGHT = 42
NOTICE = 20
FONT = ("TkDefaultFont", 10, "bold")
DONE = {"keep": "Se conserva", "restore": "Como lo propuso el agente"}


def _state(row):
    """cut: se quita. kept: lo conserva el usuario. aside: apartado por un conflicto. still: pausa que se queda."""
    if "enabled" not in row:
        return "still"
    return "cut" if row["enabled"] else "kept" if row["kept"] else "aside"


def _loss(row):
    return "Se acorta" if row.get("action") == "tighten" else "Se quita"


class DraftLane:
    def __init__(self, studio):
        self.studio = studio
        self.selected = None  # Clave de una pieza. Sobrevive a que el plan se calcule otra vez.
        self.drag = None
        self._inside = self._bound = False
        self.set_preview([], [])

    def set_preview(self, intervals, issues, selected=0, *, pieces=None, pauses=()):
        """Solo modifica la vista previa. El dueño decide cuándo actualizar el layout."""
        if pieces is None:
            pieces = [{"key": None, "t_ini": a, "t_fin": b} for a, b in self._joined(intervals)]
        cut = {p["key"] for p in pieces}
        self._rows = sorted([*pieces, *(p for p in pauses if p["action"] == "keep" and not p["covered"]
                                        and p["key"] not in cut)], key=lambda r: (r["t_ini"], r["t_fin"]))
        # Indexar los finales para no recorrer todas las piezas al hacer zoom.
        self._starts, self._ends, end = [r["t_ini"] for r in self._rows], [], 0.0
        for row in self._rows:
            end = max(end, row["t_fin"])
            self._ends.append(end)
        self.drag = None
        if self.selected and self.chosen() is None:
            self.selected = None
        self._selected = selected
        self._technical = any("code" in issue for issue in issues)
        self._timed, self._untimed = [], []
        self._hits = []
        for index, issue in enumerate(issues):
            a, b = issue["start"], issue["end"]
            if a is None:
                a = b
            if b is None:
                b = a
            if a is None or not (isfinite(a) and isfinite(b) and 0 <= a <= b):
                self._untimed.append((index, " ".join(issue["note"].split())))
            else:
                self._timed.append((a, b, index))
        self._timed.sort()
        noticed = self._timed or self._untimed
        self._height = HEIGHT + (BAND if noticed else 0) + (NOTICE if self._untimed and self._timed else 0)
        self._top = self._height - 3 - (17 if noticed else 35)

    @staticmethod
    def _joined(intervals):
        result = []
        for start, end in sorted(intervals):
            if not (isfinite(start) and isfinite(end) and 0 <= start < end):
                continue
            if result and start <= result[-1][1]:
                start, previous_end = result.pop()
                end = max(end, previous_end)
            result.append((start, end))
        return result

    @property
    def review(self):
        return self.studio.review

    @property
    def editor(self):
        return self.studio.w.editor

    def chosen(self):
        """La pieza o la pausa seleccionada, o None."""
        return next((r for r in self._rows if r["key"] == self.selected), None) if self.selected else None

    def _between(self, a, b):
        return self._rows[bisect_right(self._ends, a):bisect_left(self._starts, b)]

    def lanes(self):
        count = len(self._timed) + len(self._untimed)
        if not self._rows and not count:
            return []
        title = "Borrador de recortes"
        if count:
            if self._technical:
                title = f"Borrador · {count} conflicto{'s' if count != 1 else ''}"
            else:
                title = f"Borrador · {count} aviso{'s' if count != 1 else ''}"
        return [{
            "nombre": NAME,
            "title": title,
            "swatch": WARNING if count else CUT,
            "alto": self._height,
            "dibujar": self.draw,
            "gesto": self.gesture,
        }]

    def draw(self, canvas, g, y):
        editor = self.studio.w.editor
        start, span = editor.view
        end = start + span
        left, right = g[0], sum(g)
        bottom = y + self._height
        self._hits.clear()
        canvas.create_rectangle(left, y, right, bottom, fill=SURFACE, outline=BORDER)
        # Las piezas van debajo de los avisos, visibles incluso si coinciden.
        self._pieces(canvas, g, y + self._top, bottom - 3)

        if self._untimed:
            # Un aviso global es texto fuera de la escala temporal, nunca una marca en cero.
            index, note = next((p for p in self._untimed if p[0] == self._selected), self._untimed[0])
            kind = "Conflicto" if self._technical else "Aviso"
            text = f"{kind} {index + 1} sin tiempo · {note}"
            self._caption(canvas, left, y, right, text, WARNING)
            self._hits.append((left, right, y, y + NOTICE, index))
            y += NOTICE
        if not self._timed:
            return

        visible = []
        for a, b, index in self._timed:
            if a > end:
                break
            if b >= start:
                visible.append((max(left, editor._t2x(a, g)), min(right, editor._t2x(b, g)), index))
        if not visible:
            kind = "Conflictos" if self._technical else "Avisos"
            self._caption(canvas, left, y, right, f"{kind} fuera de vista · Clic para revisar", MUTED)
            return
        self._markers(canvas, visible, left, right, y)

    def _box(self, row, g):
        editor = self.editor
        a = max(g[0], editor._t2x(row["t_ini"], g))
        return a, min(sum(g), max(a + 2, editor._t2x(row["t_fin"], g)))

    def _pieces(self, canvas, g, top, bottom):
        """Solo lo visible. Lo que cae en píxeles ya pintados con el mismo aspecto no se repite."""
        start, span = self.editor.view
        chosen, edges = None, {}
        for row in self._between(start, start + span):
            state = _state(row) if row["key"] else "cut"
            look = state, row.get("type", "content")
            x, stop = self._box(row, g)
            if row["key"] and row["key"] == self.selected:
                chosen = x, stop
            edge = edges.get(look, g[0])
            if stop <= edge:
                continue
            edges[look] = stop
            if stop - x > 6 and row["key"]:
                stop -= 1  # Dos piezas seguidas se distinguen.
            self._piece(canvas, row, *look, max(x, edge), stop, top, bottom)
        if chosen:
            x, stop = chosen
            canvas.create_rectangle(x, top, stop, bottom, outline="#ffffff", width=2, tags="codex-draft-selected")
            for edge in (x, stop):
                canvas.create_line(edge, top - 1, edge, bottom + 1, fill="#ffffff", width=3)

    @staticmethod
    def _piece(canvas, row, state, kind, x, stop, top, bottom):
        color = PAUSE if kind == "pause" else CUT
        if state == "still":
            canvas.create_rectangle(x, bottom - 5, stop, bottom, fill=STILL, outline="", tags="codex-draft-still")
            return
        if state == "cut":
            canvas.create_rectangle(x, top, stop, bottom, fill=color, outline="", tags="codex-draft-cut")
            if row.get("edited"):
                canvas.create_rectangle(x, bottom - 2, stop, bottom, fill=TEXT, outline="", tags="codex-draft-edited")
        else:
            # Lo que no se corta queda vacío, como un recorte desactivado.
            canvas.create_rectangle(x, top, stop, bottom, fill="", outline=KEPT if state == "kept" else WARNING,
                                    dash=() if state == "kept" else (3, 2), tags="codex-draft-" + state)
        room = int((stop - x - 8) / 7)
        text = ("✓ " if state == "kept" else "") + row.get("title", "")
        if room >= 3 and text:
            canvas.create_text(x + 4, (top + bottom) / 2, anchor="w", fill="#ffffff" if state == "cut" else MUTED,
                               text=text if len(text) <= room else text[:room - 1] + "…",
                               font=("TkDefaultFont", 8), tags="codex-draft-name")

    @staticmethod
    def _caption(canvas, left, y, right, text, color):
        limit = max(1, int((right - left - 12) / 8))
        canvas.create_text(
            left + 6, y + NOTICE / 2, text=text if len(text) <= limit else text[:limit - 1] + "…",
            anchor="w", fill=color, font=FONT, tags="codex-draft-notice",
        )

    def _markers(self, canvas, visible, left, right, y):
        # Desplazar solo las etiquetas cuando varios avisos caen en el mismo píxel.
        # Las barras y las guías siempre señalan el tiempo exacto de la fuente.
        for a, b, index in visible:
            canvas.create_rectangle(a, y + 3, b, y + 24, fill=ISSUE_RANGE, outline="")
            canvas.create_line(a, y + 24, b, y + 24, width=3, capstyle="round", fill=WARNING)
            self._hits.append((a - 2, b + 2, y + 3, y + 27, index))
        size = min(right - left, max(22, 10 + 8 * len(str(len(self._timed) + len(self._untimed)))))
        capacity = max(1, int((right - left) // size))
        if len(visible) > capacity:
            focus = next((i for i, p in enumerate(visible) if p[2] == self._selected), 0)
            first = max(0, min(focus - capacity // 2, len(visible) - capacity))
            visible = visible[first:first + capacity]
        cursor = left
        for i, (a, _, index) in enumerate(visible):
            x = min(max(cursor, a - size / 2), right - (len(visible) - i) * size)
            cursor = x + size
            chosen = index == self._selected
            canvas.create_line(x + size / 2, y + 19, a, y + 24, fill=WARNING)
            canvas.create_rectangle(
                x + 1, y + 2, cursor - 1, y + 19, fill=WARNING if chosen else BG,
                outline=TEXT if chosen else WARNING, tags="codex-draft-issue",
            )
            canvas.create_text(x + size / 2, y + 10, text=str(index + 1),
                               fill=BG if chosen else WARNING, font=FONT)
            self._hits.append((x, cursor, y, y + 20, index))

    # ---- ratón ----
    def hit(self, x, g):
        """(pieza, "start" | "end" | "move") bajo un píxel, con las mismas zonas de borde que los recortes, o None."""
        layers, editor = self.studio.w.layers, self.editor
        room = (layers.EDGE_PX + 2) * editor.view[1] / max(g[1], 1)
        t, found = editor._x2t(x, g), []
        for row in self._between(t - room, t + room):
            if not row["key"]:
                continue
            a = editor._t2x(row["t_ini"], g)
            b = max(a + 3, editor._t2x(row["t_fin"], g))
            movable, near = _state(row) == "cut", layers.EDGE_PX
            if not (a - near <= x <= b + near if movable else a <= x <= b):
                continue
            zone = near if b - a >= layers.NARROW_PX else max(1.0, (b - a) / 3)
            mode = "move" if not movable else "start" if abs(x - a) <= zone else "end" if abs(x - b) <= zone else "move"
            inside = a <= x <= b
            found.append((row["key"] == self.selected, movable, inside, -abs(x - (a + b) / 2), mode, row))
        if not found:
            return None
        *_, mode, row = max(found, key=lambda f: f[:4])
        return row, mode

    def _notice(self, event):
        # La etiqueta numerada está encima de los rangos, incluso al solaparse.
        return next((i for x, right, y, bottom, i in reversed(self._hits)
                     if x <= event.x <= right and y <= event.y <= bottom), None)

    def _over(self, event):
        editor = self.editor
        if event is None or getattr(event, "widget", editor.tl) is not editor.tl:
            return None
        lane, g = editor._carril_en(event.y), editor._tl_geo()
        return g if lane and g and lane[0]["nombre"] == NAME else None

    def _busy(self):
        w = self.studio.w
        return self.studio.busy or w.processing or bool(w.worker and w.worker.is_alive())

    def gesture(self, phase, event, g, y):
        # Capturar el gesto completo impide scrub, selección y edición sobre otros carriles.
        if phase == "press":
            self._press(event, g, y)
        elif phase == "motion" and self.drag:
            self._motion(event, g)
        elif phase == "release" and self.drag:
            self._release()
        elif phase == "doble" and self.chosen():
            self.studio.review_issue()
        return True

    def _press(self, event, g, y):
        notice = self._notice(event)
        hit = self.hit(event.x, g) if notice is None and any(r["key"] for r in self._rows) else None
        if hit is None:
            if notice is None and self.selected:
                self.select(None)
            else:
                self.studio.review_issue(notice)
            return
        row, mode = hit
        self.select(row["key"])
        if mode == "move" or self._busy():
            return
        self.drag = {"key": row["key"], "mode": mode, "x": event.x, "y": y + self._top, "piece": row, "range": None}
        if not self._bound:
            self._bound = True
            self.editor.tl.bind("<Escape>", lambda _: "break" if self.cancel() else None, add=True)

    def _motion(self, event, g):
        """Solo se mueve el contorno. El plan entero se calcula una vez, al soltar."""
        drag, layers = self.drag, self.studio.w.layers
        if not drag["range"] and abs(event.x - drag["x"]) < layers.CLICK_PX:
            return
        piece, start = drag["piece"], drag["mode"] == "start"
        lo, hi = piece["limits"]
        t = self.editor._x2t(event.x, g)
        a, b = piece["t_ini"], piece["t_fin"]
        if start:
            a = max(lo, min(t, b - MIN_CUT_SECONDS))
        else:
            b = min(hi, max(t, a + MIN_CUT_SECONDS))
        drag["range"] = round(a, 3), round(b, 3)
        layers.draw_trim(g, drag["y"], self._height - self._top - 3, piece,
                         {"t_ini": a, "t_fin": b}, drag["mode"], event.x)

    def _release(self):
        drag, self.drag = self.drag, None
        self.editor.tl.delete("layer-drag")
        if drag["range"]:
            self._run(lambda: self.review.set_range(drag["key"], *drag["range"]), "Corte ajustado")

    def cancel(self):
        """Suelta el borde donde estaba. True si se estaba arrastrando alguno."""
        if not self.drag:
            return False
        self.drag = None
        self.editor.tl.delete("layer-drag")
        self.editor.status("Ajuste cancelado.")
        return True

    def select(self, key):
        w = self.studio.w
        if key and (w.layers.selected or w.voices.selection):
            w.layers.clear_selection()
        if key:
            w.angles.lane.selected = None
        self.selected = key
        if key:
            w.review_list.point(key)
        self.editor._dibujar_timeline()
        w.layers.sync_detail()
        w.inspector.editing.refresh_selection()

    def detail(self):
        """(capa, elemento) para la barra de detalle."""
        row = self.chosen()
        return self._described(row) if row else None

    def _described(self, row):
        state, pause = _state(row), row.get("type") == "pause" or "enabled" not in row
        badge = {"cut": _loss(row).upper(), "kept": "LO CONSERVAS", "aside": "APARTADO", "still": "SE QUEDA"}[state]
        hint = "Arrastra un borde · X conserva · P quita · Supr restaura" if state == "cut" else (
            "P la quita" if state == "still" else "P lo quita · Supr restaura")
        return ({"layer_id": NAME, "name": "Borrador", "color": PAUSE if pause else CUT},
                {"item_id": row["key"], "state": badge, "label": self._title(row), "comment": row["reason"],
                 "edited": bool(row.get("edited")), "hint": hint,
                 "ranges": [{"t_ini": row["t_ini"], "t_fin": row["t_fin"]}]})

    @staticmethod
    def _title(row):
        import codex_editor

        return row.get("title") or "Pausa de " + codex_editor.spoken_seconds(row["seconds"])

    def hover(self, event):
        g = self._over(event)
        if not g:
            if self._inside:
                self.leave()
            return False
        w, canvas = self.studio.w, self.editor.tl
        self._inside = True
        canvas.delete(TOOLTIP)
        hit = self.hit(event.x, g) if self._notice(event) is None else None
        w.layers._set_cursor("arrow" if not hit else "hand2" if hit[1] == "move" else "sb_h_double_arrow")
        if not hit:
            w.layers.sync_detail()
            return True
        row = hit[0]
        w.layers.sync_detail(self._described(row))
        state = {"cut": _loss(row), "kept": "Lo conservas tú", "aside": "Apartado hasta decidir",
                 "still": "Se queda"}[_state(row)]
        lines = [f"{self._title(row)} · {state}", f"{clock(row['t_ini'])} – {clock(row['t_fin'])}", row["reason"][:300]]
        if row.get("edited") and row["enabled"]:
            lines.append("Ajustado por ti")
        text = canvas.create_text(
            max(10, min(event.x + 5, canvas.winfo_width() - 270)), max(4, event.y - 74), anchor="nw", width=260,
            fill="#ffffff", tags=TOOLTIP, text="\n".join(lines))
        x1, y1, x2, y2 = canvas.bbox(text)
        canvas.tag_lower(canvas.create_rectangle(x1 - 5, y1 - 3, x2 + 5, y2 + 3, fill="#1f2630", outline="#4b5b70",
                                                 tags=TOOLTIP), text)
        return True

    def leave(self):
        if self._inside:
            self._inside = False
            self.editor.tl.delete(TOOLTIP)
            self.studio.w.layers._set_cursor("arrow")

    # ---- decisiones ----
    def _run(self, change, done=None):
        """Un gesto, una tecla o el menú. Lo que no se puede hacer se explica abajo y nada cambia."""
        before = self.review.edits
        try:
            self.studio.w.review_list.stay_seen(self.selected, change)
            self.tell(self.selected, before, done)
        except (OSError, ValueError) as error:
            self.editor.status(explain(error))
            self.editor._dibujar_timeline()

    def tell(self, key, before, done=None):
        """Dice abajo cómo queda un corte, se decida aquí o en «Por revisar»."""
        # Hay pausas que se acortan aunque se pida quitarlas.
        done = done or _loss(self.review.find(key) or {}) + " al aplicar"
        self.editor.status(done + " · Deshacer lo recupera" if self.review.edits is not before
                           else "Este corte ya estaba así.")

    def keep(self):
        self._run(lambda: self.review.set_keep(self.selected, True), DONE["keep"])

    def remove(self):
        self._run(lambda: self.review.set_keep(self.selected, False))

    def restore(self):
        self._run(lambda: self.review.restore_piece(self.selected), DONE["restore"])

    def _edge(self, name):
        row, t = self.chosen(), self.editor.source_time()
        a, b = (t, row["t_fin"]) if name == "t_ini" else (row["t_ini"], t)
        self._run(lambda: self.review.set_range(self.selected, a, b), "Corte ajustado")

    def stops(self):
        """Lo que recorren Tab y ⇧Tab: los cortes, y no las pausas que se quedan."""
        return [r for r in self._rows if r["key"] and _state(r) != "still"]

    def step(self, direction):
        rows = self.stops()
        now = next((i for i, r in enumerate(rows) if r["key"] == self.selected), None)
        if now is not None:
            i = now + direction
        else:  # Sin ninguno elegido, el que está bajo el cabezal o el más cercano en esa dirección.
            t, last = self.editor.source_time(), len(rows) - 1
            i = (next((i for i, r in enumerate(rows) if r["t_fin"] > t), last) if direction > 0 else
                 next((i for i in range(last, -1, -1) if rows[i]["t_ini"] <= t), 0))
        if not 0 <= i < len(rows):
            self.editor.status("No hay más cortes en el borrador")
            return
        self.select(rows[i]["key"])
        self.editor._mover_playhead(rows[i]["t_ini"])

    def action(self, action):
        """Teclas con una pieza seleccionada. True si eran para ella."""
        if self.chosen() is None:
            return False
        run = {"edit.toggle": self.keep, "edit.activate": self.remove, "edit.delete": self.restore,
               "edit.edit": self.studio.review_issue,
               "edit.trim_start": lambda: self._edge("t_ini"), "edit.trim_end": lambda: self._edge("t_fin"),
               "edit.item_prev": lambda: self.step(-1), "edit.item_next": lambda: self.step(+1),
               "edit.deselect": lambda: self.cancel() or self.select(None)}.get(action)
        if run is None:
            return False
        run()
        return True

    def menu(self, event, menu):
        g = self._over(event)
        if not g:
            return False
        hit = self.hit(event.x, g)
        if not hit:
            menu.add_command(label="Revisar el borrador…", command=self.studio.review_issue)
            return True
        row = hit[0]
        self.select(row["key"])
        state, busy = _state(row), self._busy()

        def entry(label, action, command, available):
            menu.add_command(label=label, accelerator=keymap.pretty_chords(action) if action else "",
                             command=command, state="normal" if available and not busy else "disabled")

        menu.add_command(label=f"{self._title(row)} · {clock(row['t_ini'])} – {clock(row['t_fin'])}", state="disabled")
        entry("Conservar (no se corta)", "edit.toggle", self.keep, state in ("cut", "aside"))
        entry("Quitar al aplicar", "edit.activate", self.remove, state != "cut")
        entry("Restaurar la propuesta", "edit.delete", self.restore, row["key"] in self.review.touched())
        menu.add_separator()
        entry("Llevar el inicio al cabezal", "edit.trim_start", lambda: self._edge("t_ini"), state == "cut")
        entry("Llevar el fin al cabezal", "edit.trim_end", lambda: self._edge("t_fin"), state == "cut")
        menu.add_command(label="Reproducir desde aquí", accelerator=keymap.pretty_chords("transport.play_from_item"),
                         command=lambda: self.editor._play(reiniciar=True, desde=row["t_ini"]))
        menu.add_command(label="Revisar el borrador…", command=self.studio.review_issue)
        return True
