"""Timeline gestures and review of recorder positions in the source workspace."""

from __future__ import annotations

import math
from tkinter import simpledialog

import media_sequence as seq


class TimelineSync:
    def __init__(self, workspace):
        self.w = workspace
        self.drag = None
        self.preview = {}
        self.undo = []
        self.redo = []

    def busy(self):
        return self.w.sources.loading or bool(self.w.worker and self.w.worker.is_alive())

    def auto(self):
        if self.busy() or not self.w.info:
            return
        self.cancel()
        self.w.sources.add([], rows=self.w.sources.snapshot(), operation="sync")

    def position(self, kind, i, original):
        return self.preview.get((kind, i), original)

    def press(self, kind, index, event, g):
        w = self.w
        ed = w.editor
        if self.busy() or w.montage.mode != "source" or w.layers.tool != "select":
            return False
        rows = seq.tracks(w.info)
        lane = [r for r in rows if r["kind"] == kind]
        if not (0 <= index < len(lane)):
            return False
        target = lane[index]
        start = seq.timing(target)[0]
        duration = (
            w.sources.videos()[index]["duration"] if kind == "video" else w.info["pistas"][index]["duracion"]
        )
        if not start <= ed._x2t(event.x, g) <= start + duration:
            return False
        keys = []
        moving = set()
        # By default the camera sound follows the picture. Moving a mic is independent.
        independent = bool(event.state & (0x10 if ed.aqua else 0x8))
        counts = {"audio": 0, "video": 0}
        for n, row in enumerate(rows):
            key = (row["kind"], counts[row["kind"]])
            keys.append(key)
            counts[row["kind"]] += 1
            if row is target or (
                not independent
                and kind == "video"
                and row["path"] == target["path"]
                and seq.timing(row) == seq.timing(target)
            ):
                moving.add(n)
        self.drag = {
            "x": event.x,
            "units": ed.view[1] / g[1],
            "kind": kind,
            "index": index,
            "keys": keys,
            "moving": moving,
            "start": start,
            "generation": ed._gen,
            "starts": [seq.timing(row)[0] for row in rows],
            "moved": False,
        }
        return True

    def gesture(self, phase, event, g, y):
        drag = self.drag
        ed = self.w.editor
        if not drag or ed._gen != drag["generation"] or self.busy():
            self.cancel()
            return True
        dx = event.x - drag["x"]
        if abs(dx) >= 4 or drag["moved"]:
            if not drag["moved"] and ed._playback_activo():
                ed._stop_preview()
                ed.btn_play.configure(text="▶")
            drag["moved"] = True
            delta = round(dx * drag["units"], 6)
            # Preserve early material when the requested position precedes time zero.
            lead = max(0.0, -drag["start"] - delta)
            self.preview = {
                key: round(value + lead + (delta if i in drag["moving"] else 0), 6)
                for i, (key, value) in enumerate(zip(drag["keys"], drag["starts"]))
            }
            pos = self.preview[(drag["kind"], drag["index"])]
            ed.tl.configure(cursor="sb_h_double_arrow")
            ed.status(
                f"{drag['kind'][0].upper()}{drag['index'] + 1}   ·   Inicio {pos:.3f} s   ·   Cambio {delta:+.3f} s   ·   Esc cancela"
            )
            if phase != "release":
                ed._dibujar_timeline()
        if phase == "release":
            positions = list(self.preview.values())
            self.cancel()
            if not drag["moved"]:
                if drag["kind"] == "video":
                    self.w.sources.switch(drag["index"])
                ed._scrub(event, g)
            elif positions != drag["starts"]:
                rows = self.w.sources.snapshot()
                for row, pos in zip(rows, positions):
                    seq.retime(row, pos, seq.timing(row)[1])
                self.w.sources.add([], rows=rows, operation="move")
        return True

    def cancel(self):
        if not self.drag:
            return False
        self.drag = None
        self.preview.clear()
        ed = self.w.editor
        ed.tl.configure(cursor="")
        ed._dibujar_timeline()
        return True

    def precise(self, index):
        w = self.w
        if self.busy():
            return
        rows = w.sources.snapshot()
        row = rows[index]
        offset, scale = seq.timing(row)
        position = simpledialog.askfloat(
            "Posición de la pista",
            row["label"] + " · Inicio en segundos",
            initialvalue=round(offset, 6),
            minvalue=0.0,
            parent=w.sources.dialog,
        )
        if position is None or not math.isfinite(position) or position == offset:
            return
        for other in rows:
            if other is row or (
                row["kind"] == "video"
                and row["path"] == other["path"]
                and seq.timing(other) == (offset, scale)
            ):
                seq.retime(other, position, scale)
        w.sources.add([], rows=rows, operation="move")

    def action(self, action):
        if action == "edit.deselect" and self.cancel():
            self.w.editor.status("Movimiento cancelado.")
            return True
        if action not in ("edit.undo", "edit.redo"):
            return False
        history = self.w.layers.history
        redo = action == "edit.redo"
        stack = self.redo if redo else self.undo
        if not stack or (history.can_redo() if redo else history.can_undo()):
            return False
        if self.busy():
            return True
        rows = self.w.sources.snapshot()
        for row, clock in zip(rows, stack[-1]):
            seq.retime(row, *clock)
        self.w.sources.add([], rows=rows, operation="redo" if redo else "undo")
        return True

    def loaded(self, state):
        self.drag = None
        self.preview.clear()
        operation = state.get("operation")
        if not operation:
            self.undo.clear()
            self.redo.clear()
            return
        if operation == "undo":
            self.undo.pop()
            self.redo.append(state["before"])
        else:
            if operation == "redo":
                self.redo.pop()
            else:
                self.redo.clear()
            self.undo.append(state["before"])
            self.undo = self.undo[-60:]
        self.w.editor.timeline_view.yview_moveto(state["scroll"])
        skipped = state.get("skipped")
        if skipped:
            label = "Revisar · " + ", ".join(skipped)
        elif operation == "sync":
            label = "Pistas sincronizadas por audio"
        else:
            label = {
                "move": "Posición guardada",
                "undo": "Movimiento deshecho",
                "redo": "Movimiento rehecho",
            }[operation]
        self.w.pipeline_title.configure(text=label[:37])
        self.w._append_log(label)
        if state.get("reused"):
            self.w._append_log("Voces realineadas sin inferencia. Revisa los cortes, las zonas y los solapes.")
        elif state.get("processed"):
            self.w._append_log(
                "La transcripción anterior se conserva en la versión previa. Vuelve a procesar las voces."
            )
