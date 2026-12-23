"""Carril efímero de Fuente. El borrador no entra en las capas ni en los recortes activos."""

from __future__ import annotations

from bisect import bisect_right
from math import isfinite

from inspector.theme import BG, BORDER, MUTED, SURFACE, TEXT, WARNING

CUT = "#9471bd"  # Mismo origen IA que en los carriles de recortes.
ISSUE_RANGE = "#493b26"
HEIGHT = 42
NOTICE = 20
FONT = ("TkDefaultFont", 10, "bold")


class DraftLane:
    def __init__(self, studio):
        self.studio = studio
        self.set_preview([], [])

    def set_preview(self, intervals, issues, selected=0):
        """Solo modifica la vista previa. El dueño decide cuándo actualizar el layout."""
        # Indexar la unión visual para no recorrer todos los cortes al hacer zoom.
        self._cuts = []
        for start, end in sorted(intervals):
            if not (isfinite(start) and isfinite(end) and 0 <= start < end):
                continue
            if self._cuts and start <= self._cuts[-1][1]:
                start, previous_end = self._cuts.pop()
                end = max(end, previous_end)
            self._cuts.append((start, end))
        self._ends = [b for _, b in self._cuts]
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
        self._height = HEIGHT + (NOTICE if self._untimed and self._timed else 0)

    def lanes(self):
        count = len(self._timed) + len(self._untimed)
        if not self._cuts and not count:
            return []
        title = "Codex · Borrador de recortes"
        if count:
            if self._technical:
                title = f"Borrador · {count} conflicto{'s' if count != 1 else ''}"
            else:
                title = "Codex · Borrador · 1 aviso" if count == 1 else f"Codex · Borrador · {count} avisos"
        return [{
            "nombre": "codex:draft",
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
        # Recortes violetas debajo de los avisos, visibles incluso si coinciden.
        top = bottom - 14 if self._timed or self._untimed else y + 4
        edge = left
        for i in range(bisect_right(self._ends, start), len(self._cuts)):
            a, b = self._cuts[i]
            if a >= end:
                break
            x = max(left, editor._t2x(a, g))
            stop = min(right, max(x + 2, editor._t2x(b, g)))
            if stop > edge:
                canvas.create_rectangle(x, top, stop, bottom - 3, fill=CUT, outline="", tags="codex-draft-cut")
                edge = stop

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

    def gesture(self, phase, event, _g, _y):
        # Capturar el gesto completo impide scrub, selección y edición sobre otros carriles.
        if phase == "press":
            # La etiqueta numerada está encima de los rangos, incluso al solaparse.
            index = next((i for x, right, y, bottom, i in reversed(self._hits)
                          if x <= event.x <= right and y <= event.y <= bottom), None)
            self.studio.review_issue(index)
        return True
