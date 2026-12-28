"""Timeline gestures and review of recorder positions in the source workspace."""

from __future__ import annotations

import copy
import math
from tkinter import messagebox

import media_sequence as seq


def group_indices(rows, target, independent=False):
    """Follow a camera by default. Explicit linking works in both directions."""
    selected = rows[target]
    if independent:
        return {target}
    if selected.get("linked") is False:
        return {target}
    if selected["kind"] != "video" and not selected.get("linked"):
        return {target}
    return {
        i
        for i, row in enumerate(rows)
        if row["path"] == selected["path"]
        and row.get("linked") is not False
        and (selected.get("linked") or seq.timing(row) == seq.timing(selected))
    }


def restored(rows, saved):
    """Tracks of an earlier step at their earlier clocks, with today's names and controls."""
    current = {seq.key(row): row for row in rows}
    result = []
    for old in saved:
        row = copy.deepcopy(current.get(seq.key(old), old))
        seq.retime(row, *seq.timing(old))
        row.pop("group", None)
        if "group" in old:
            row["group"] = old["group"]
        result.append(row)
    return result


def seconds(text, floor=None):
    """Lo que se escribe como posición, con coma o con punto. `floor` es lo más pronto que puede empezar."""
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError("Escribe los segundos con un número, por ejemplo -3,25.")
    if floor is not None and value < floor - 0.0005:  # Se lee con tres decimales.
        raise ValueError(f"Esta pista no puede empezar antes de {floor:.3f} s.")
    return value if floor is None else max(value, floor)


def blocked(rows, moving):
    return any(rows[i].get("locked") for i in moving)


class TimelineSync:
    def __init__(self, workspace):
        self.w = workspace
        self.drag = None
        self.preview = {}
        self.undo = []
        self.redo = []

    def busy(self):
        return self.w.processing or self.w.sources.loading or bool(
            self.w.worker and self.w.worker.is_alive()
        )

    def auto(self):
        if self.busy() or not self.w.info:
            return
        self.cancel()
        rows = self.w.sources.snapshot()
        if any(r.get("locked") for r in rows):
            self.w.editor.status(
                "Desbloquea las pistas antes de sincronizar el conjunto."
            )
            return
        self.w.sources.add([], rows=rows, operation="sync")

    def anchored(self):
        """A transcribed episode with pictures keeps its origin. Cameras may start before it."""
        info = self.w.info
        if not isinstance(info, dict) or "sequence" not in info:
            return False
        return info["sequence"].get("program") is not None or bool(self.w.result and info["videos"])

    def lowest(self, rows, moving):
        """Earliest change allowed for these tracks. A transcribed voice cannot lose its first words."""
        starts = [seq.timing(rows[i])[0] for i in moving]
        if self.anchored():
            import sequence_retime

            store = self.w.layers.store
            voices = sequence_retime.transcribed(store.master, self.w.info) if self.w.result and store else set()
            starts = [seq.timing(rows[i])[0] for i in moving if rows[i]["path"] in voices]
        return -min(starts) if starts else None

    def position(self, kind, i, original):
        return self.preview.get((kind, i), original)

    def press(self, kind, index, event, g):
        w = self.w
        ed = w.editor
        if self.busy() or w.montage.mode != "source" or w.layers.tool != "select":
            return False
        rows = seq.tracks(w.info)
        cameras = seq.cameras(rows)
        lanes = cameras if kind == "video" else [[i] for i, r in enumerate(rows) if r["kind"] == kind]
        if not (0 <= index < len(lanes)):
            return False
        start = min(seq.timing(rows[i])[0] for i in lanes[index])
        duration = (
            w.sources.videos()[index]["duration"]
            if kind == "video"
            else w.info["pistas"][index]["duracion"]
        )
        if not start <= ed._x2t(event.x, g) <= start + duration:
            return False
        # By default the camera sound follows the picture. Moving a mic is independent.
        independent = bool(event.state & (0x10 if ed.aqua else 0x8))
        moving = set().union(*(group_indices(rows, i, independent) for i in lanes[index]))
        if blocked(rows, moving):
            ed.status("Pista bloqueada. Revisa el grupo en Pistas.")
            return False
        keys = {i: ("video", n) for n, group in enumerate(cameras) for i in group}
        audio = (i for i, r in enumerate(rows) if r["kind"] == "audio")
        keys.update((i, ("audio", n)) for n, i in enumerate(audio))
        self.drag = {
            "x": event.x,
            "units": ed.view[1] / g[1],
            "kind": kind,
            "index": index,
            "keys": keys,
            "moving": moving,
            "locked": any(row.get("locked") for row in rows),
            "anchored": self.anchored(),
            "lowest": self.lowest(rows, moving),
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
            lowest = drag["lowest"]
            if lowest is not None and (drag["locked"] or drag["anchored"]):
                delta = max(lowest, delta)
            lead = 0.0 if drag["anchored"] else math.ceil(round(max(0.0, lowest - delta) * 1000, 3)) / 1000
            drag["lead"] = lead  # The other tracks make room, with what somebody placed on them.
            drag["positions"] = [round(value + lead + (delta if i in drag["moving"] else 0), 6)
                                 for i, value in enumerate(drag["starts"])]
            self.preview = {}
            for i, value in enumerate(drag["positions"]):
                key = drag["keys"][i]  # The files of a split camera share a lane.
                self.preview[key] = min(value, self.preview.get(key, value))
            pos = self.preview[(drag["kind"], drag["index"])]
            ed.tl.configure(cursor="sb_h_double_arrow")
            ed.status(
                f"{drag['kind'][0].upper()}{drag['index'] + 1}   ·   Inicio {pos:.3f} s   ·   Cambio {delta:+.3f} s   ·   Esc cancela"
            )
            if phase != "release":
                ed._dibujar_timeline()
        if phase == "release":
            positions = drag.get("positions", drag["starts"])
            self.cancel()
            if not drag["moved"]:
                if drag["kind"] == "video":
                    self.w.sources.switch(drag["index"])
                ed._scrub(event, g)
            elif positions != drag["starts"]:
                rows = self.w.sources.snapshot()
                for row, pos in zip(rows, positions):
                    seq.retime(row, pos, seq.timing(row)[1])
                self.w.sources.add([], rows=rows, operation="move", lead=drag["lead"])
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

    @staticmethod
    def files(rows, index):
        """Every file of the camera that owns this track, or the track itself."""
        return next((group for group in seq.cameras(rows) if index in group), [index])

    def precise(self, index):
        w = self.w
        if self.busy():
            return
        rows = w.sources.snapshot()
        row = rows[index]
        moving = set().union(*(group_indices(rows, i) for i in self.files(rows, index)))
        if blocked(rows, moving):
            w.editor.status(
                "Desbloquea la pista o desvincula el grupo para ajustar la posición."
            )
            return
        offset = seq.timing(row)[0]
        lowest = self.lowest(rows, moving)
        from project_ui import Prompt

        shown = f"{offset:.6f}".rstrip("0").rstrip(".")
        floor = None if lowest is None else offset + lowest
        position = Prompt(w.sources.dialog, "Posición de la pista", row["label"], "Inicio en segundos.", shown,
                          read=lambda text: offset if text == shown else seconds(text, floor)).ask()
        if position is None or position == offset:
            return
        for i in moving:
            start, scale = seq.timing(rows[i])
            seq.retime(rows[i], start + position - offset, scale)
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
        saved, program, lead = stack[-1]
        clocks = {seq.key(row): seq.timing(row) for row in saved}
        if any(r.get("locked") and seq.timing(r) != clocks.get(seq.key(r)) for r in rows):
            self.w.editor.status(
                "Desbloquea la pista para recuperar la posición anterior."
            )
            return True
        if not redo and not self.confirmed(rows, saved):
            self.w.editor.status("No se ha deshecho nada más.")
            return True
        self.w.sources.add([], rows=restored(rows, saved), operation="redo" if redo else "undo", program=program,
                           lead=lead)
        return True

    def confirmed(self, rows, saved):
        """Undoing a change of tracks opens the earlier session. Ask first if that loses something."""
        import sequence_retime

        w, kept = self.w, {seq.key(row) for row in saved}
        gone = [row for row in rows if seq.key(row) not in kept]
        losses = []
        if w.layers.history.can_redo() and not w.sources.light(saved):  # Moving a track may not open another session.
            losses.append("Lo que acabas de deshacer ya no se podrá rehacer.")
        files = {row["path"] for row in gone} - {row["path"] for row in saved}
        if w.result and files & sequence_retime.transcribed(w.layers.store.master, w.info):
            losses.append("Con su voz se va la transcripción de esta versión, y habrá que volver a procesar las pistas.")
        if not losses:
            return True
        what = (f"quita {', '.join(dict.fromkeys(row['label'] for row in gone))}" if gone else
                "devuelve las pistas a su posición anterior")
        return messagebox.askokcancel("Deshacer un cambio de pistas", f"⌘Z {what}. " + " ".join(losses),
                                      parent=w.f.winfo_toplevel())

    def loaded(self, state):
        self.drag = None
        self.preview.clear()
        operation = state.get("operation")
        if not operation:
            self.undo.clear()
            self.redo.clear()
            return
        lead = state.get("lead", 0.0)
        before = state["before"], state.get("before_program"), -lead
        if operation == "undo":
            self.undo.pop()
            self.redo.append(before)
        else:
            if operation == "redo":
                self.redo.pop()
            else:
                self.redo.clear()
            self.undo.append(before)
            self.undo = self.undo[-60:]
        self.w.editor.timeline_view.yview_moveto(state["scroll"])
        skipped = state.get("skipped")
        if skipped:
            label = "Revisar · " + ", ".join(skipped)
        elif operation == "sync":
            label = "Pistas sincronizadas por audio"
        elif operation == "cameras":
            label = "Pistas añadidas y sincronizadas"
        else:
            label = {
                "move": "Posición guardada",
                "undo": "Cambio de pistas deshecho",
                "redo": "Cambio de pistas rehecho",
            }[operation]
        if state.get("early"):
            from sequence_retime import tell

            label += f" · El episodio empieza ahora {tell(lead)} antes, con {state['early']}"
        if operation in ("undo", "redo"):
            old, new = ({row["path"]: row["label"] for row in rows} for rows in
                        (state["before"], seq.tracks(self.w.info)))
            changes = [f"{verb} {', '.join(names)}" for verb, names in (
                ("se quita", [old[p] for p in old if p not in new]), ("vuelve", [new[p] for p in new if p not in old]))
                if names]
            label = " · ".join([label, *changes])
        if operation in ("undo", "redo") or state.get("early"):
            self.w.editor._info_line = label  # A plain status would not outlive the loading of the waveforms.
            self.w.editor._refrescar_status()
        self.w.pipeline_title.configure(text=label.partition(" · ")[0])
        self.w._append_log(label)
        if state.get("reused") and not state.get("speech_moved"):
            self.w._append_log("La transcripción, los recortes, las zonas y las marcas "
                               + ("se han movido con las voces." if lead else "siguen en su sitio."))
        elif state.get("reused"):
            self.w._append_log(
                "Voces realineadas sin inferencia. Revisa los cortes, las zonas y los solapes."
            )
        elif state.get("processed"):
            self.w._append_log(
                "La transcripción anterior se conserva en la versión previa. Vuelve a procesar las voces."
            )
