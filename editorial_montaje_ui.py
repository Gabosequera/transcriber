"""Modo Montaje del timeline (plan-montaje-ai.md §7.2/§7.3): carriles de pistas de
video `V1`, `V2`… con clips, gestos de la misma herramienta Selección/Corte, teclas del
keymap y preview clip a clip. La lógica vive en `editorial_montaje` (puro); esto solo
dibuja, traduce gestos y escribe por `save()` dentro de `LayersController.transact`
(documento de historial `montaje`).

El mismo editor puede mostrar un documento prestado (un short): `open_document` lo abre,
sus cambios van a su dueño y a su historial, y el Montaje del usuario (`own`) no se toca."""
from __future__ import annotations

import copy
import sys
import tkinter as tk
from bisect import bisect_left
from pathlib import Path
from tkinter import messagebox

import editorial_angles
import editorial_montaje as montaje
import editorial_nav
from editorial_io import format_time, keep_aside

TOPICS_H = 16
COL_ORIGIN = {"ai": "#9471bd", "user": "#c58e43"}
EDGE_PX = 8
NARROW_PX = 24
CLICK_PX = 4
MAGNET_PX = 6
LANE_PREFIX = "montage:"
TOPICS_LANE = "montage:topics"
EMPTY = ("Montaje está vacío: sirve para reordenar tramos a mano. Para ver el episodio cortado, vuelve a Fuente y pulsa "
         "Con cortes.")
EMPTY_NARROW = "Montaje está vacío. Para ver el episodio cortado, vuelve a Fuente y pulsa Con cortes."


class Loan:
    """Un documento de otro dueño abierto en Montaje, con lo que el del usuario tenía al llegar."""

    def __init__(self, doc, key, title, save, history):
        self.doc, self.key, self.title, self.save, self.history = doc, key, title, save, history
        self.mode = self.parked = None


class MontageController:
    def __init__(self, workspace):
        self.w = workspace
        self.loan = None             # documento prestado, a la vista solo en modo Montaje
        self.own = None              # el Montaje del usuario
        self.path = None
        self.damaged = False         # el archivo guardado no se pudo leer: se copia aparte antes de escribir otro
        self.mode = "source"
        self.snap, self.target = True, "V1"
        self.selection = []          # clip_ids, en orden de secuencia
        self.selected = None         # clip_id primario
        self.drag = None
        self._lane_y = {}
        self._map = None
        self._map_key = None
        self._saved = {"source": None, "montage": None}      # (view, t_play) por modo
        self._hover_state = None
        self._cursor = None
        register = getattr(getattr(workspace, "layers", None), "register", None)
        if register:                 # el historial de `montaje` es siempre el del usuario
            register("montaje", lambda: self.own, self.restore)

    # ---- documento ----
    @property
    def lent(self):
        """El préstamo que se ve y se edita ahora, o None. En Fuente espera sin mezclarse."""
        return self.loan if self.mode == "montage" else None

    @property
    def doc(self):
        return self.lent.doc if self.lent else self.own

    @doc.setter
    def doc(self, value):
        if self.lent:
            self.lent.doc = value
        else:
            self.own = value

    @property
    def external(self):
        """Clave del documento prestado, o None si el editor es del Montaje del usuario."""
        return self.loan.key if self.loan else None

    def open_document(self, doc, *, key, title, save, history):
        """Edita aquí un documento de montaje ajeno. `save(doc)` lo guarda su dueño, ya validado
        y con la revisión nueva, e `history` es su documento en el historial."""
        if self.loan and self.loan.key == key:
            self.loan.title, self.loan.save, self.loan.history = title, save, history
            self.refresh_document(doc)
        else:
            loan = Loan(doc, key, title, save, history)
            loan.mode = self.loan.mode if self.loan else self.mode
            self.close_document(leave=False)
            if self.mode == "montage":
                self._remember()
            loan.parked = self._saved["montage"], self.selection, self.selected, self.target
            self._saved["montage"] = None
            self.selection, self.selected, self.target, self.drag = [], None, "V1", None
            self.loan = loan
            if self.mode == "montage":
                self._show()
        self.w.set_mode("montage")
        if self.mode != "montage":
            self.close_document()            # no se pudo mostrar: el editor sigue siendo el del usuario
            return
        self.w.editor.status(f"{title} · Se edita como un montaje. El tuyo queda como estaba.")

    def refresh_document(self, doc):
        """El dueño cambió el documento prestado (deshacer, otra propuesta): se ve el nuevo sin
        perder la posición ni la selección."""
        if not self.loan:
            return
        self.loan.doc = doc
        self._map = self._map_key = None
        if self.lent:
            self._after_write()

    def close_document(self, *, leave=True):
        """Vuelve al Montaje del usuario, con su posición y su selección. `leave` regresa además
        al modo en que se abrió el documento."""
        if not self.loan:
            return
        shown, loan = self.lent is not None, self.loan
        if shown and leave and loan.mode == "source":
            self.w.set_mode("source")
            shown = False
        self.loan = None
        self._saved["montage"], self.selection, self.selected, self.target = loan.parked
        self._map = self._map_key = self.drag = None
        if shown:
            self._show()
        elif self.w.editor.info:
            self.w.montage_changed()

    def _remember(self):
        editor = self.w.editor
        self._saved[self.mode] = (list(editor.view), editor.t_play, editor.loop)

    def _show(self):
        """El documento de Montaje es otro: su mapa, su vista y sus carriles."""
        editor = self.w.editor
        if editor._playback_activo():
            editor._stop_preview()
            editor.btn_play.configure(text="▶")
        editor.mapa_tiempo = self.map()
        self._recall("montage")
        self.w.montage_changed()
        self.sync_detail()

    def reset(self):
        self.loan = None
        self.own = self.path = None
        self.damaged = False
        self.snap, self.target = True, "V1"
        self.selection, self.selected, self.drag = [], None, None
        self._map = self._map_key = None
        self._lane_y = {}
        self._saved = {"source": None, "montage": None}
        if self.mode != "source":
            self.set_mode("source", quiet=True)

    def load(self, master_path, master):
        self.path = Path(master_path).parent / "views" / "montaje.json"
        self.own, self.damaged = None, True
        self.own = montaje.load_document(self.path, fingerprint=master["media"].get("fingerprint"),
                                         duration=float(master["media"]["duration"]))
        self.damaged = False
        self._map = self._map_key = None

    def ensure_doc(self):
        if self.doc is None:
            store = self.w.layers.store
            if not store or self.path is None:
                raise ValueError("abre o genera primero la metadata del medio")
            master = store.master
            target = float(__import__("hardware").load().get("montage_target_minutes") or 15) * 60
            self.doc = montaje.new_document(master["media"]["fingerprint"], float(master["media"]["duration"]),
                                            target_seconds=target)
        return self.doc

    def has_clips(self) -> bool:
        """¿Tiene clips el Montaje del usuario? Un documento prestado no cuenta."""
        return bool(self.own and self.own["clips"])

    @property
    def empty(self):
        """Lo que se ve no tiene ni un clip."""
        return not (self.doc or {}).get("clips")

    def save(self, doc):
        """Único punto de escritura de lo que se ve: persiste (revisión +1) y refresca el mapa.
        El documento prestado lo guarda su dueño."""
        if not self.lent:
            self._save_own(doc)
            return
        montaje.check_locks(self.lent.doc, doc)
        montaje.stamp(doc)
        self.lent.save(doc)
        self.lent.doc = doc
        self._map = self._map_key = None

    def _save_own(self, doc):
        if self.path is None:
            raise ValueError("no hay proyecto abierto")
        montaje.check_locks(self.own, doc)
        kept = keep_aside(self.path) if self.damaged else ""
        montaje.save_document(self.path, doc)
        self.own, self.damaged = doc, False
        if kept:                             # después del mensaje de la edición, que lo taparía
            self.w.f.after(1, self.w.editor.status,
                           f"No se pudo leer el montaje guardado. Ese archivo se conserva aparte · {kept}")
        self._map = self._map_key = None

    def restore(self, snapshot):
        """Deshacer/rehacer del Montaje del usuario: por el camino de guardado; None = no existía."""
        if snapshot is None:
            self.own = None
            self._map = self._map_key = None
            if self.path and self.path.is_file():
                self.path.unlink()
            return
        self._save_own(copy.deepcopy(snapshot))

    def transact(self, label, fn):
        name, history = (self.lent.title, self.lent.history) if self.lent else ("montaje", "montaje")
        result = self.w.layers.transact(f"{name}: {label}", [history], fn)
        self._after_write()
        return result

    def _after_write(self):
        alive = {c["clip_id"] for c in (self.doc or {}).get("clips") or []}
        self.selection = [i for i in self.selection if i in alive]
        if self.selected not in alive:
            self.selected = self.selection[-1] if self.selection else None
        self.w.montage_changed()
        editor = self.w.editor
        if self.mode == "montage":
            if editor._playback_activo():
                editor._stop_preview()
                editor.btn_play.configure(text="▶")
            editor.mapa_tiempo = self.map()
            editor._clamp_view()
            editor._set_playhead(editor.t_play)
        editor.refrescar_layout()
        self.sync_detail()

    def map(self):
        doc = self.doc or {"clips": [], "tracks": [{"track_id": "V1", "name": "V1"}]}
        key = (id(self.doc), (self.doc or {}).get("revision"), len(doc["clips"]))
        if key != self._map_key:
            self._map_key = key
            self._map = montaje.SequenceMap(doc) if self.doc else montaje.SequenceMap(
                {"clips": [], "tracks": [{"track_id": "V1", "name": "V1"}]})
        return self._map

    # ---- modo ----
    def captured(self):
        """Lo que el proyecto guarda del modo Montaje: con un documento prestado a la vista, el
        sitio donde quedó el del usuario, porque el préstamo no vuelve al abrir el proyecto."""
        if not self.lent:
            return {}
        saved, selection, _, target = self.loan.parked
        view, position, loop = saved or ([0.0, float(self.w.info["duracion"])], 0.0, None)
        return {"position": position, "view": list(view), "loop": list(loop) if loop else None,
                "clips": list(selection), "target": target}

    def other_view(self):
        saved = self._saved["montage" if self.mode == "source" else "source"]
        if self.loan and self.mode == "source":
            saved = self.loan.parked[0]
        if not saved:
            return None
        view, position, loop = saved
        return {"view": list(view), "position": position, "loop": list(loop) if loop else None}

    def restore_other_view(self, state):
        other = "montage" if self.mode == "source" else "source"
        if state and state.get("view"):
            self._saved[other] = (list(state["view"]), state.get("position", 0),
                                  tuple(state["loop"]) if state.get("loop") else None)

    def set_mode(self, mode, *, quiet=False):
        if mode not in ("source", "montage") or mode == self.mode:
            return
        editor = self.w.editor
        program = getattr(self.w, "program", None)
        if program is not None and program.on:
            program.set(False)           # la posición de Fuente se guarda en segundos de Fuente
        if editor.info:
            editor._stop_preview()
            editor.btn_play.configure(text="▶")
            self._remember()
        self.mode = mode
        editor.mapa_tiempo = self.map() if mode == "montage" else None
        editor.loop = None
        if editor.info:
            self._recall(mode)
        self._hover_state = None
        self.w.montage_changed()
        if not quiet:
            editor.status("Modo Fuente" if mode == "source" else EMPTY if self.empty else
                          "Modo Montaje: la regla mide la secuencia; V1 abajo, V2 encima; arrastra un clip "
                          "hacia arriba para crear una pista")

    def _recall(self, mode):
        """La vista, la posición y el rango donde quedó un modo, o el principio si es nuevo."""
        editor, saved = self.w.editor, self._saved.get(mode)
        self._lane_y = {}                # las pistas de otro documento ya no están
        if saved:
            editor.view, editor.t_play, editor.loop = list(saved[0]), saved[1], saved[2]
        else:
            editor.view = [0.0, max(editor._dur(), editor.min_span)]
            editor.t_play, editor.loop = 0.0, None
        if editor.loop and editor.loop[1] > editor._dur():
            editor.loop = None
        editor._clamp_view()
        editor.refrescar_layout()
        editor._set_playhead(min(editor.t_play, editor._dur()))

    # ---- carriles ----
    @property
    def lane_height(self):
        return max(30, self.w.editor.video_height - 12)

    def lanes(self):
        if self.mode != "montage":
            return []
        doc = self.doc
        tracks = montaje.track_ids(doc) if doc else ["V1"]
        out = []
        for tid in reversed(tracks):            # la más alta arriba
            out.append(dict(nombre=LANE_PREFIX + tid, title=tid, alto=self.lane_height,
                            dibujar=lambda c, g, y, t=tid: self.draw(t, c, g, y),
                            gesto=lambda phase, e, g, y, t=tid: self.gesture(t, phase, e, g, y)))
        out.append(dict(nombre=TOPICS_LANE, title="Temas", alto=TOPICS_H, dibujar=self.draw_topics))
        return out

    def _clips_of(self, track):
        return montaje.track_clips(self.doc, track) if self.doc else []

    def draw(self, track, canvas, g, y):
        editor = self.w.editor
        start, span = editor.view
        self._lane_y[track] = y
        canvas.create_rectangle(g[0], y, sum(g), y + self.lane_height, fill="#171c1a", outline="#343c37")
        props = next((tr for tr in (self.doc or {}).get("tracks", []) if tr["track_id"] == track), {})
        flags = ("▸ " if self.target == track else "") + track
        if props.get("locked"):
            flags += " · bloqueada"
        if props.get("hidden"):
            flags += " · oculta"
        clips = self._clips_of(track)
        if self.empty and track == "V1":
            canvas.create_text(g[0] + 40, y + self.lane_height / 2, anchor="w", width=max(120, g[1] - 52),
                               fill="#aab6af", font=("TkDefaultFont", 10),
                               text=EMPTY if g[1] >= 540 else EMPTY_NARROW)  # dos renglones, que es lo que cabe
        elif not clips:
            canvas.create_text(g[0] + 40, y + self.lane_height / 2, anchor="w", fill="#4d5751",
                               text="pista vacía: suelta un clip aquí", font=("TkDefaultFont", 8))
        for clip in clips:
            a_t, b_t = clip["seq_ini"], montaje.seq_fin(clip)
            if b_t < start or a_t > start + span:
                continue
            a = editor._t2x(max(start, a_t), g)
            b = max(a + 3, editor._t2x(min(start + span, b_t), g))
            selected = clip["clip_id"] in self.selection or clip["clip_id"] == self.selected
            accepted = clip["state"] == "accepted"
            color = COL_ORIGIN.get(clip["origin"], "#c58e43")
            canvas.create_rectangle(a, y + 4, b, y + self.lane_height - 4,
                                    fill=color if clip["state"] != "disabled" and not props.get("hidden") else "",
                                    stipple="gray50" if clip["state"] == "proposed" else "",
                                    outline="#ffffff" if selected else "#35a978" if accepted else color,
                                    width=2 if selected or accepted else 1,
                                    dash=(3, 2) if clip["state"] == "disabled" else ())
            if b - a > 40:
                camera = f"V{clip['camera'] + 1} · " if clip.get("camera") is not None else ""
                text = ("✓ " if accepted else "") + camera + (clip["label"] or clip["clip_id"])
                canvas.create_text(a + 4, y + self.lane_height * .64, anchor="w", fill="#ffffff",
                                   text=text[:int((b - a) / 7)], font=("TkDefaultFont", 8))
            if selected:
                for x in (a, b):
                    canvas.create_line(x, y + 3, x, y + self.lane_height - 3, fill="white", width=3)
        canvas.create_text(g[0] + 4, y + 1, anchor="nw", text=flags, fill="#a9e9ff",
                           font=("TkDefaultFont", 8, "bold"))

    def _topics_layer(self):
        store = self.w.layers.store
        if not store:
            return None
        return next((l for l in store.visible() if l.get("kind") == "topics"), None)

    def draw_topics(self, canvas, g, y):
        """Franja fina con los temas del rango fuente de cada tramo (plan §7.2)."""
        editor = self.w.editor
        start, span = editor.view
        self._lane_y[TOPICS_LANE] = y
        canvas.create_rectangle(g[0], y, sum(g), y + TOPICS_H, fill="#131816", outline="#2a312d")
        layer = self._topics_layer()
        if not layer or not self.doc:
            return
        by_id = {i["item_id"]: i for i in layer["items"]}
        for piece in montaje.flatten(self.doc, gaps=True):
            if piece.get("gap") or piece["seq_fin"] < start or piece["seq_ini"] > start + span:
                continue
            for item in layer["items"]:
                if item.get("parent_id"):
                    continue                     # solo temas principales en la franja
                for r in item["ranges"]:
                    lo, hi = max(r["t_ini"], piece["source_ini"]), min(r["t_fin"], piece["source_fin"])
                    if hi <= lo:
                        continue
                    sa = piece["seq_ini"] + (lo - piece["source_ini"])
                    sb = piece["seq_ini"] + (hi - piece["source_ini"])
                    a = editor._t2x(max(start, sa), g)
                    b = max(a + 2, editor._t2x(min(start + span, sb), g))
                    canvas.create_rectangle(a, y + 3, b, y + TOPICS_H - 3, fill=layer.get("color", "#9a70bc"),
                                            outline="")
                    if b - a > 50:
                        canvas.create_text(a + 3, y + TOPICS_H / 2, anchor="w", fill="#111513",
                                           text=item["label"][:int((b - a) / 6)], font=("TkDefaultFont", 7))
        del by_id

    # ---- hit test / hover ----
    def hit(self, track, x, g):
        editor = self.w.editor
        hits, inside = [], None
        for clip in self._clips_of(track):
            a, b = editor._t2x(clip["seq_ini"], g), editor._t2x(montaje.seq_fin(clip), g)
            b = max(a + 3, b)
            if a - EDGE_PX <= x <= b + EDGE_PX:
                width = b - a
                zone = EDGE_PX if width >= NARROW_PX else max(1.0, width / 3)
                mode = "start" if abs(x - a) <= zone else "end" if abs(x - b) <= zone else "move"
                hits.append((clip, mode))
                if a <= x < b:  # Entre dos clips pegados, cada lado de la unión es el borde del suyo.
                    inside = hits[-1]
        if self.selected:
            active = next((h for h in hits if h[0]["clip_id"] == self.selected), None)
            if active:
                return active
        return inside or (hits[-1] if hits else None)

    def _track_at(self, y):
        for track, ly in self._lane_y.items():
            if track != TOPICS_LANE and ly <= y < ly + self.lane_height:
                return track
        return None

    def _set_cursor(self, cursor):
        if cursor != self._cursor:
            self._cursor = cursor
            try:
                self.w.editor.tl.configure(cursor=cursor)
            except tk.TclError:
                pass

    def hover(self, e):
        editor = self.w.editor
        g = editor._tl_geo()
        hit = editor._carril_en(e.y)
        state = ("empty", None)
        clip = None
        if hit and g and hit[0]["nombre"].startswith(LANE_PREFIX) and hit[0]["nombre"] != TOPICS_LANE:
            track = hit[0]["nombre"][len(LANE_PREFIX):]
            found = self.hit(track, e.x, g)
            if found:
                clip, mode = found
                state = (mode, clip["clip_id"])
            else:
                state = ("lane", track)
        if self.drag is None and state != self._hover_state:
            self._hover_state = state
            tool = self.w.layers.tool
            if state[0] == "empty" or state[0] == "lane":
                self._set_cursor("arrow")
            elif tool == "cut":
                self._set_cursor("crosshair")
            elif state[0] in ("start", "end"):
                self._set_cursor("sb_h_double_arrow")
            else:
                self._set_cursor("fleur")
        self.sync_detail(clip)

    def leave(self, _e=None):
        self._hover_state = None
        self._set_cursor("arrow")
        self.sync_detail()

    def _item_like(self, clip):
        seq_a, seq_b = clip["seq_ini"], montaje.seq_fin(clip)
        source = f"fuente {format_time(clip['source_ini'])[:-4]}–{format_time(clip['source_fin'])[:-4]}"
        topics = self._topic_labels(clip)
        comment = " · ".join(filter(None, (source, ("temas: " + ", ".join(topics)) if topics else "",
                                           clip.get("reason") or "", clip.get("junction_note") or "")))
        return {"item_id": clip["clip_id"], "label": clip["label"] or clip["clip_id"], "comment": comment,
                "state": clip["state"], "origin": clip["origin"], "parent_id": None,
                "ranges": [{"t_ini": seq_a, "t_fin": seq_b}]}

    def _topic_labels(self, clip):
        layer = self._topics_layer()
        if not layer:
            return []
        by_id = {i["item_id"]: i for i in layer["items"]}
        labels = [by_id[t]["label"] for t in clip.get("topic_ids") or [] if t in by_id]
        if labels:
            return labels
        out = []
        for item in layer["items"]:
            if any(r["t_ini"] < clip["source_fin"] and r["t_fin"] > clip["source_ini"] for r in item["ranges"]):
                out.append(item["label"])
        return out[:3]

    def sync_detail(self, hovered=None):
        detail = self.w.layers.detail
        if detail is None:
            return
        clip = hovered
        if clip is None and self.selected and self.doc:
            clip = next((c for c in self.doc["clips"] if c["clip_id"] == self.selected), None)
        if clip is None:
            detail.clear()
            return
        layer_like = {"layer_id": LANE_PREFIX + clip["track_id"], "name": f"Montaje {clip['track_id']}",
                      "color": COL_ORIGIN.get(clip["origin"], "#c58e43")}
        detail.show(layer_like, self._item_like(clip), selected=clip["clip_id"] == self.selected)

    # ---- selección ----
    def select(self, ids, primary=None):
        order = {c["clip_id"]: i for i, c in enumerate(montaje.ordered_clips(self.doc))} if self.doc else {}
        self.selection = sorted(dict.fromkeys(ids), key=lambda i: order.get(i, 0))
        if primary is None or primary not in self.selection:
            primary = self.selection[-1] if self.selection else None
        self.selected = primary
        self.w.inspector.editing.refresh_selection()

    def clear_selection(self):
        self.selection, self.selected = [], None
        self.w.inspector.editing.refresh_selection()

    def _selected_clip(self):
        if not self.doc or not self.selected:
            raise ValueError("selecciona un clip del montaje")
        return montaje.clip_by_id(self.doc, self.selected)

    def _redraw(self):
        self.w.editor._dibujar_timeline()

    # ---- gestos ----
    def gesture(self, track, phase, e, g, y):
        if self.w.worker and self.w.worker.is_alive():
            if phase == "press":
                self.w.editor.status("Podrás editar cuando termine la operación en curso.")
            return True
        if phase == "doble":
            hit = self.hit(track, e.x, g)
            if hit:
                self.select([hit[0]["clip_id"]])
                self.reveal_source()
            return True
        if phase == "press":
            return self._press(track, e, g, y)
        if phase == "motion":
            return self._motion(e, g)
        if phase == "release":
            return self._release(e, g)
        return True

    def _press(self, track, e, g, y):
        editor = self.w.editor
        t = max(0.0, editor._x2t(e.x, g))
        state = int(getattr(e, "state", 0) or 0)
        shift, ctrl = bool(state & 0x1), bool(state & 0x4)
        hit = self.hit(track, e.x, g)
        self.drag = None
        tool = self.w.layers.tool
        if tool == "cut" and not ctrl:
            if hit:
                clip, _ = hit
                self.select([clip["clip_id"]])
                try:
                    self._split_at(clip, t)
                except (OSError, ValueError) as error:
                    editor.status(str(error))
                return True
            return False                        # vacío con Corte: scrub
        if not hit and shift:
            self.drag = {"kind": "box", "t0": t, "x0": e.x, "y0": e.y}
            return True
        if not hit:
            self.clear_selection()
            self._redraw()
            self.sync_detail()
            return False                        # el editor mueve el cabezal
        clip, mode = hit
        cid = clip["clip_id"]
        if shift:
            ids = list(self.selection)
            if cid in ids:
                ids.remove(cid)
            else:
                ids.append(cid)
            self.select(ids, primary=cid if cid in ids else None)
        elif cid not in self.selection:
            self.select([cid])
        else:
            self.selected = cid
        if mode in ("start", "end") and not shift:
            self.drag = dict(kind="edge", clip=cid, mode=mode, t0=t, t1=t, x0=e.x, x1=e.x, y=y, y0=e.y,
                             limits=montaje.edge_limits(self.doc, cid, mode, ripple=bool(self.lent)))
        elif not shift:
            self.drag = dict(kind="move", ids=list(self.selection), t0=t, t1=t, x0=e.x, x1=e.x,
                             y0=e.y, y1=e.y, y=y, track=track,
                             overwrite=bool(state & (0x10 if sys.platform == "darwin" else 8)))
        if self.drag:
            ids = set(self.drag.get("ids", [cid]))
            moving, targets = [], {0.0, editor.t_play}
            for item in self.doc["clips"]:
                if item["clip_id"] in ids:
                    moving.append(item)
                else:
                    targets.update((item["seq_ini"], montaje.seq_fin(item)))
            self.drag.update(moving=moving, targets=sorted(targets))
        self._redraw()
        self.sync_detail()
        return True

    def _motion(self, e, g):
        d = self.drag
        if not d:
            return True
        editor = self.w.editor
        canvas = editor.tl
        t = editor._x2t(e.x, g)              # antes de 0 también: el inicio de un short se alarga hacia ahí
        d["t1"], d["x1"], d["y1"] = t, e.x, getattr(e, "y", d.get("y1", 0))
        canvas.delete("montage-drag")
        if d["kind"] == "box":
            canvas.create_rectangle(d["x0"], d["y0"], e.x, e.y, outline="#a9e9ff", tags="montage-drag")
            return True
        if not self._dragged(d):             # Todavía es un clic, o vuelve a serlo.
            if d.pop("told", False):
                editor._refrescar_status()
            return True
        d["told"] = True
        if d["kind"] == "move":
            delta = self._magnet_delta(d, g)
            target_track = self._drop_track(d)
            offset = montaje.track_number(target_track) - montaje.track_number(d["track"])
            lowest = min(montaje.track_number(c["track_id"]) for c in d["moving"])
            for clip in d["moving"]:
                dest = montaje.track_number(clip["track_id"]) + max(offset, 1 - lowest)
                ly = self._lane_y.get(montaje.track_id(dest), d["y"])
                canvas.create_rectangle(editor._t2x(clip["seq_ini"] + delta, g), ly + 4,
                                        editor._t2x(montaje.seq_fin(clip) + delta, g), ly + self.lane_height - 4,
                                        outline="white", dash=(3, 2), tags="montage-drag")
            editor.status(f"mover {len(d['ids'])} clip(s) {delta:+.2f} s → {target_track} · suelta para guardar")
        elif d["kind"] == "edge":
            clip = d["moving"][0]
            delta = self._magnet_delta(d, g)
            a, b = clip["seq_ini"], montaje.seq_fin(clip)
            if d["mode"] == "start":
                a += delta
            else:
                b += delta
            ly = self._lane_y.get(clip["track_id"], d["y"])
            canvas.create_rectangle(editor._t2x(a, g), ly + 4, editor._t2x(b, g), ly + self.lane_height - 4,
                                    outline="white", dash=(3, 2), tags="montage-drag")
            editor.status(f"{'inicio' if d['mode'] == 'start' else 'fin'} {delta:+.2f} s · "
                          f"clip de {b - a:.1f} s")
        return True

    def _dragged(self, d):
        """Si el ratón ya se movió lo bastante para que no sea un clic."""
        return (abs(d.get("x1", d["x0"]) - d["x0"]) >= CLICK_PX
                or abs(d.get("y1", d["y0"]) - d["y0"]) >= self.lane_height / 2)

    def _magnet_delta(self, d, g):
        """Ajusta ambos extremos del grupo o el borde que se está recortando."""
        first = min(c["seq_ini"] for c in d["moving"])
        last = max(montaje.seq_fin(c) for c in d["moving"])
        low, high = d.get("limits", (-first, float("inf")))
        raw = max(low, min(d["t1"] - d["t0"], high))
        if not self.snap:
            return raw
        radius = MAGNET_PX * self.w.editor.view[1] / max(g[1], 1)
        anchors = {"start": (first,), "end": (last,)}.get(d.get("mode"), (first, last))
        targets = d["targets"]
        best = raw
        for edge in anchors:
            i = bisect_left(targets, edge + raw)
            for t in targets[max(0, i - 1):i + 1]:
                delta = t - edge
                distance = abs(delta - raw)
                if low <= delta <= high and distance <= radius:
                    best, radius = delta, distance
        return best

    def _places(self):
        return [(c["clip_id"], c["track_id"], c["seq_ini"]) for c in self.doc["clips"]]

    def _drop_track(self, d):
        track = self._track_at(d.get("y1", d["y0"]))
        if track is None:
            top = self._lane_y and min(self._lane_y.items(), key=lambda kv: kv[1])
            if top and d.get("y1", d["y0"]) < top[1]:
                return top[0]                   # por encima de todo: la pista vacía de arriba
            return d["track"]
        return track

    def _release(self, e, g):
        d, self.drag = self.drag, None
        if not d:
            return True
        editor = self.w.editor
        editor.tl.delete("montage-drag")
        moved = self._dragged(d)
        try:
            if d["kind"] == "box":
                left, right = sorted((d["t0"], editor._x2t(e.x, g)))
                top, bottom = sorted((d["y0"], e.y))
                self.select([c["clip_id"] for track, y in self._lane_y.items()
                             if track != TOPICS_LANE and top <= y + self.lane_height and y <= bottom
                             for c in self._clips_of(track)
                             if c["seq_ini"] < right and montaje.seq_fin(c) > left])
            elif d["kind"] == "move" and moved:
                before = self._places()
                delta = self._magnet_delta(d, g)
                target = self._drop_track(d)
                if len(d["ids"]) == 1:
                    cid = d["ids"][0]
                    clip = montaje.clip_by_id(self.doc, cid)
                    new_doc, _ = montaje.move(self.doc, cid, clip["seq_ini"] + delta, target,
                                               mode="overwrite" if d["overwrite"] else "insert")
                    self.transact("mover clip", lambda: self.save(new_doc))
                else:
                    track_delta = montaje.track_number(target) - montaje.track_number(d["track"])
                    new_doc, _ = montaje.shift_clips(self.doc, d["ids"], delta, track_delta)
                    self.transact(f"mover {len(d['ids'])} clips", lambda: self.save(new_doc))
                said = f"{len(d['ids'])} clips movidos" if len(d["ids"]) > 1 else "Clip movido"
                editor.status(said + " · Deshacer lo recupera" if self._places() != before
                              else "Todo sigue en su sitio.")  # Un clip suelto vuelve al borde más cercano.
            elif d["kind"] == "move" and not moved and len(self.selection) > 1:
                self.select([self.selected])
            elif d["kind"] == "edge" and moved:
                new_doc, _ = montaje.trim_edge(self.doc, d["clip"], d["mode"], self._magnet_delta(d, g),
                                                ripple=bool(self.lent))
                self.transact("recortar clip", lambda: self.save(new_doc))
        except Exception as error:
            editor.status(f"⚠ no se guardó: {error}")
        self._redraw()
        self.sync_detail()
        return True

    # ---- operaciones ----
    def _split_at(self, clip, seq_t):
        new_doc, parts = montaje.split(self.doc, clip["clip_id"], seq_t)
        self.transact("dividir clip", lambda: self.save(new_doc))
        self.select([parts[1]["clip_id"]])
        self.w.editor.status("clip dividido")

    def add_range(self, source_ini, source_fin, *, label="", topic_ids=None, origin="user"):
        doc = copy.deepcopy(self.ensure_doc())
        waiting = self.loan is not None and not self.lent    # la selección es la del prestado
        new_doc, clip = montaje.add_clip(doc, source_ini, source_fin, origin=origin, label=label,
                                         topic_ids=topic_ids or [], edited=True,
                                         track=self.loan.parked[3] if waiting else self.target)
        self.transact("añadir clip", lambda: self.save(new_doc))
        if not waiting:
            self.select([clip["clip_id"]])
        return clip

    def set_gap_policy(self):
        if not self.doc or self.lent or not self.w.projects.ready():  # Un short se guarda siempre sin huecos.
            self.w.montage_changed()
            return
        value = bool(self.w.keep_gaps.get())
        if value != self.doc.get("keep_gaps", True):
            doc = copy.deepcopy(self.doc)
            doc["keep_gaps"] = value
            self.transact("conservar huecos" if value else "saltar huecos", lambda: self.save(doc))

    def build_from_cuts(self):
        w = self.w
        if not w.projects.ready():
            return
        try:
            if not w.trims:
                raise ValueError("Activa al menos un recorte en Fuente.")
            self.close_document()        # lo que se crea es el Montaje del usuario
            doc = montaje.from_cuts(self.ensure_doc(), w.trims)
            if self.has_clips() and not messagebox.askyesno(
                "Crear montaje", "Se reemplazarán todos los clips del montaje actual. "
                "Puedes deshacer el cambio. ¿Continuar?", parent=w.f.winfo_toplevel(),
            ):
                return
            if not w.projects.flush():
                return
            self.transact("crear desde recortes", lambda: self.save(doc))
        except (OSError, ValueError) as error:
            w.editor.status(str(error))
            return
        self.target = "V1"
        w.set_mode("montage")
        w.editor.loop = None
        w.editor._fit()
        w.editor._set_playhead(0.0)
        w.editor.status(f"Montaje creado con {len(doc['clips'])} clips. Los recortes de Fuente se conservan.")

    def add_selection(self):
        """Ctrl+Shift+A (plan §7.2): el item de capa seleccionado en modo Fuente (todos
        sus tramos), o el rango a repetir, al final de V1."""
        layers = self.w.layers
        ranges, label, topics = [], "", []
        if self.mode == "source" and layers.selected and layers.selected[1]:
            try:
                layer, item = layers.find(*layers.selected[:2])
            except StopIteration:
                item = None
            if item:
                ranges = [(r["t_ini"], r["t_fin"]) for r in item["ranges"]]
                label = item["label"]
                if layer.get("kind") == "topics" or str(layer["layer_id"]).startswith("topics:"):
                    topics = [item["item_id"]]
        if not ranges and self.w.editor.loop:
            ranges = [tuple(self.w.editor.loop)]
            label = "rango"
        if not ranges:
            raise ValueError("selecciona un item en modo Fuente o define un rango a repetir en la regla")
        added = 0
        for a, b in ranges:
            if b - a >= montaje.MIN_CLIP_SECONDS:
                self.add_range(a, b, label=label, topic_ids=topics)
                added += 1
        self.w.editor.status(f"{added} clip(s) añadidos al final de V1 ({label})")
        return True

    def add_topic(self):
        """Ctrl+Shift+T: el tema seleccionado (todos sus rangos, en orden)."""
        layers = self.w.layers
        if not (layers.selected and layers.selected[1] and str(layers.selected[0]).startswith("topics:")):
            raise ValueError("selecciona un tema o subtema en el carril de temas")
        return self.add_selection()

    def reveal_source(self):
        clip = self._selected_clip()
        self.w.set_mode("source")
        self.w.editor._mover_playhead(clip["source_ini"])
        self.w.editor.status(f"fuente del clip {clip['label'] or clip['clip_id']}: "
                             f"{format_time(clip['source_ini'])[:-4]}–{format_time(clip['source_fin'])[:-4]}")
        return True

    def edges_index(self):
        return editorial_nav.EdgeIndex(montaje.clip_edges(self.doc) if self.doc else [])

    def action(self, action, _e=None):
        """Acciones del keymap en modo Montaje (el dueño llama primero aquí)."""
        editor = self.w.editor
        if action == "montage.add_selection":
            return self.add_selection()
        if action == "montage.add_topic":
            return self.add_topic()
        if self.mode != "montage":
            return False
        if action == "montage.snap":
            self.snap = not self.snap
            editor.status("Imán " + ("activo" if self.snap else "desactivado"))
            return True
        if action.startswith("marks."):
            editor.status("las marcas del autor se editan en modo Fuente")
            return True
        if action in ("edit.undo", "edit.redo", "tools.cut", "tools.select", "tools.hand", "tools.select_all",
                      "layers.new_lane"):
            if action == "tools.select_all" and self.doc:
                self.select([c["clip_id"] for c in self.doc["clips"]])
                self._redraw()
                return True
            if action == "layers.new_lane":
                editor.status("las capas se añaden en modo Fuente")
                return True
            return self.w.layers.action(action, _e)
        if action == "edit.deselect":
            self.clear_selection()
            self._redraw()
            self.sync_detail()
            return True
        if action in ("nav.prev_edge", "nav.next_edge", "nav.prev_silence", "nav.next_silence"):
            index = self.edges_index()
            t = index.next(editor.t_play) if action.endswith("next_edge") or action.endswith("next_silence") \
                else index.prev(editor.t_play)
            if t is None:
                editor.status("no hay más bordes de clip en esa dirección")
            else:
                editor._mover_playhead(t)
            return True
        if action == "view.skip_trims":
            editor.status("«Saltar recortes» actúa sobre la fuente; el montaje ya no los tiene")
            return True
        if action == "montage.reveal_source":
            return self.reveal_source()
        if action == "montage.export":
            self.w.montage_export_button.invoke()
            return True
        if action in ("edit.item_prev", "edit.item_next"):
            clips = montaje.ordered_clips(self.doc) if self.doc else []
            if not clips:
                raise ValueError("no hay clips en el montaje")
            ids = [c["clip_id"] for c in clips]
            if self.selected in ids:
                index = ids.index(self.selected) + (1 if action.endswith("next") else -1)
                if not 0 <= index < len(ids):
                    editor.status("no hay más clips")
                    return True
            else:
                index = 0 if action.endswith("next") else len(ids) - 1
            self.select([ids[index]])
            editor._mover_playhead(clips[index]["seq_ini"])
            self._redraw()
            self.sync_detail()
            return True
        if not self.selected and action in ("nav.sel_start", "nav.sel_end", "view.zoom_sel",
                                            "transport.play_from_item"):
            return False
        if action in ("nav.sel_start", "nav.sel_end", "view.zoom_sel", "transport.play_from_item"):
            clip = self._selected_clip()
            a, b = clip["seq_ini"], montaje.seq_fin(clip)
            if action == "nav.sel_start":
                editor._mover_playhead(a)
            elif action == "nav.sel_end":
                editor._mover_playhead(b)
            elif action == "view.zoom_sel":
                editor.zoom_a(a, b)
            else:
                editor._play(reiniciar=True, desde=a)
            return True
        handlers = {
            "edit.split": self._split_selected,
            "edit.delete": self._delete_selected,
            "montage.ripple_delete": lambda: self._delete_selected(ripple=True),
            "montage.ripple_start": lambda: self._ripple("start"),
            "montage.ripple_end": lambda: self._ripple("end"),
            "montage.close_gaps": self._close_gaps,
            "edit.accept": lambda: self._state("accepted"),
            "edit.accept_next": lambda: (self._state("accepted"), self.action("edit.item_next"))[1],
            "edit.toggle": lambda: self._state("disabled"),
            "edit.activate": lambda: self._state("proposed"),
            "edit.trim_start": lambda: self._trim_to_playhead("start"),
            "edit.trim_end": lambda: self._trim_to_playhead("end"),
            "edit.nudge_prev": lambda: self._nudge(-1),
            "edit.nudge_next": lambda: self._nudge(+1),
            "edit.nudge_prev_5": lambda: self._nudge(-5),
            "edit.nudge_next_5": lambda: self._nudge(+5),
            "edit.nudge_prev_10": lambda: self._nudge(-10),
            "edit.nudge_next_10": lambda: self._nudge(+10),
            "edit.edit": self.edit_dialog,
            "montage.slip_left": lambda: self._slip(-1),
            "montage.slip_right": lambda: self._slip(1),
            "montage.slip_left_5": lambda: self._slip(-5),
            "montage.slip_right_5": lambda: self._slip(5),
            "montage.move_up": lambda: self._move_track(+1),
            "montage.move_down": lambda: self._move_track(-1),
        }
        if action in handlers:
            handlers[action]()
            return True
        return False

    def _split_selected(self):
        editor = self.w.editor
        t = editor.t_play
        clip = None
        if self.selected and self.doc:
            candidate = montaje.clip_by_id(self.doc, self.selected)
            if candidate["seq_ini"] < t < montaje.seq_fin(candidate):
                clip = candidate
        if clip is None:
            piece = self.map().to_source(t) if self.doc else None
            if piece is None:
                raise ValueError("el cabezal no está sobre un clip")
            clip = montaje.clip_by_id(self.doc, piece["clip_id"])
        self._split_at(clip, t)

    def _ripple(self, edge):
        t = self.w.editor.t_play
        piece = self.map().to_source(t) if self.doc else None
        if not piece:
            raise ValueError("Coloca el cabezal sobre un clip.")
        cid = piece["clip_id"]
        start = montaje.clip_by_id(self.doc, cid)["seq_ini"]
        doc = montaje.ripple_trim(self.doc, cid, edge, t)
        self.transact("recortar y cerrar hueco", lambda: self.save(doc))
        self.select([cid])
        self.w.editor._mover_playhead(start if edge == "start" else t)

    def _close_gaps(self):
        doc = montaje.ripple_close_gaps(self.ensure_doc(), self.target)
        self.transact("cerrar huecos en " + self.target, lambda: self.save(doc))

    def assign_camera(self, index):
        doc, cameras = copy.deepcopy(self.ensure_doc()), self.w.info.get("videos", [])
        if index is not None and not 0 <= index < len(cameras):
            raise ValueError("La cámara no está disponible.")
        clips = [montaje.clip_by_id(doc, cid) for cid in self.selection]
        # En el monitor saldría en negro, y al exportar, otra cámara.
        blind = 0 if index is None else sum(
            not editorial_angles.recorded(cameras[index], c["source_ini"], c["source_fin"]) for c in clips)
        if blind:
            raise ValueError(f"V{index + 1} no tiene imagen en " + (
                "ese tramo." if len(clips) == 1 else f"{blind} de los {len(clips)} clips elegidos."))
        for clip in clips:
            if index is None:
                clip.pop("camera", None)
            else:
                clip["camera"] = index
            clip["edited"] = True
        self.transact("cambiar cámara", lambda: self.save(doc))
        self.w.editor.status("Cámara cambiada · Deshacer lo recupera")

    def _menu_action(self, fn, *args):
        if self.w.sources.loading or self.w.worker and self.w.worker.is_alive():
            self.w.editor.status("Espera a que termine la operación actual.")
            return
        try:
            fn(*args)
        except (OSError, ValueError) as error:
            self.w.editor.status(str(error))

    def _track_action(self, track, flag):
        if flag == "target":
            self.target = track
            self._redraw()
            self.w.editor.status("Pista de destino " + track)
            return
        doc = copy.deepcopy(self.ensure_doc())
        tr = next((t for t in doc["tracks"] if t["track_id"] == track), None)
        if tr is None:
            raise ValueError("La pista ya no existe.")
        tr[flag] = not tr.get(flag)
        self.transact("cambiar pista " + track, lambda: self.save(doc))

    def _delete_selected(self, ripple=False):
        ids = list(self.selection) or ([self.selected] if self.selected else [])
        if not ids:
            raise ValueError("selecciona un clip del montaje")
        new_doc = montaje.remove_many(self.doc, ids, ripple=ripple)
        self.transact(f"borrar {len(ids)} clip(s)", lambda: self.save(new_doc))
        self.clear_selection()
        self.w.editor.status(f"{len(ids)} clip(s) borrado(s)" + (" con cierre" if ripple else ""))

    def _state(self, state):
        ids = list(self.selection) or ([self.selected] if self.selected else [])
        if not ids:
            raise ValueError("selecciona un clip del montaje")
        new_doc, touched = montaje.set_state(self.doc, ids, state)
        if touched:
            verb = {"disabled": "desactivar", "accepted": "aceptar", "proposed": "activar"}[state]
            self.transact(f"{verb} {len(touched)} clip(s)", lambda: self.save(new_doc))
            if state == "disabled" and self.lent:  # Un short solo guarda lo que se reproduce.
                self.w.editor.status("Fuera del short. Al cerrarlo ya no estará · Deshacer lo recupera")
        return True

    def _trim_to_playhead(self, edge):
        clip = self._selected_clip()
        t = self.w.editor.t_play
        delta = t - (clip["seq_ini"] if edge == "start" else montaje.seq_fin(clip))
        new_doc, _ = montaje.trim_edge(self.doc, clip["clip_id"], edge, delta, ripple=bool(self.lent))
        self.transact("recortar " + ("inicio" if edge == "start" else "fin"), lambda: self.save(new_doc))
        if edge == "start" and self.lent:  # El clip no se mueve de sitio: lo que había en el cabezal es ahora su inicio.
            self.w.editor._mover_playhead(clip["seq_ini"])

    def _nudge(self, frames):
        ids = list(self.selection) or ([self.selected] if self.selected else [])
        if not ids:
            raise ValueError("selecciona un clip del montaje")
        fps = (self.w.info.get("video") or {}).get("fps") if self.w.info else None
        delta = frames * editorial_nav.frame_step(fps)
        new_doc, moved = montaje.shift_clips(self.doc, ids, delta)
        self.transact(f"empujar {len(ids)} clip(s)", lambda: self.save(new_doc))
        self.w.editor._mover_playhead(min(c["seq_ini"] for c in moved))

    def _slip(self, frames):
        fps = (self.w.info.get("video") or {}).get("fps")
        delta = frames * editorial_nav.frame_step(fps)
        ids = list(self.selection) or ([self.selected] if self.selected else [])
        if not self.doc:
            raise ValueError("Selecciona un clip del montaje.")
        doc = montaje.slip_clips(self.doc, ids, delta)
        self.transact("deslizar contenido", lambda: self.save(doc))
        self.w.editor.status(f"Contenido desplazado {frames:+d} fotograma(s) · posición y duración intactas")

    def _move_track(self, delta):
        ids = list(self.selection) or ([self.selected] if self.selected else [])
        if not ids:
            raise ValueError("selecciona un clip del montaje")
        new_doc, _ = montaje.shift_clips(self.doc, ids, 0.0, delta)
        self.transact("cambiar de pista", lambda: self.save(new_doc))

    # ---- menú contextual y diálogo ----
    def supported_actions(self):
        if self.mode != "montage":
            return frozenset({"montage.add_selection", "montage.add_topic", "view.mode_montage"})
        return frozenset({
            "edit.undo", "edit.redo", "edit.split", "edit.trim_start", "edit.trim_end", "edit.nudge_prev",
            "edit.nudge_prev_5", "edit.nudge_next_5", "montage.slip_left", "montage.slip_right",
            "montage.slip_left_5", "montage.slip_right_5",
            "edit.nudge_next", "edit.nudge_prev_10", "edit.nudge_next_10", "edit.item_prev", "edit.item_next",
            "edit.accept", "edit.accept_next", "edit.toggle", "edit.activate", "edit.delete", "edit.edit",
            "edit.deselect", "tools.cut", "tools.select", "tools.hand", "tools.select_all", "nav.prev_edge", "nav.next_edge",
            "nav.sel_start", "nav.sel_end", "view.zoom_sel", "transport.play_from_item", "view.mode_montage",
            "montage.reveal_source", "montage.move_up", "montage.move_down", "montage.export",
            "montage.snap", "montage.ripple_start", "montage.ripple_end", "montage.ripple_delete",
            "montage.close_gaps", "montage.add_selection", "montage.add_topic"})

    def menu_items(self, e, menu):
        editor = self.w.editor
        hit = editor._carril_en(e.y) if e is not None else None
        g = editor._tl_geo()
        if not hit or not g or not hit[0]["nombre"].startswith(LANE_PREFIX) or hit[0]["nombre"] == TOPICS_LANE:
            return False
        track = hit[0]["nombre"][len(LANE_PREFIX):]
        props = next((tr for tr in (self.doc or {}).get("tracks", []) if tr["track_id"] == track), {})
        for flag, label in (("target", "Usar como destino"),
                            ("locked", "Desbloquear" if props.get("locked") else "Bloquear"),
                            ("hidden", "Mostrar" if props.get("hidden") else "Ocultar del programa")):
            menu.add_command(label=f"{label} · {track}", command=lambda f=flag: self._menu_action(self._track_action, track, f))
        menu.add_separator()
        found = self.hit(track, e.x, g)
        if not found:
            menu.add_command(label=f"Pista {track} (montaje)", state="disabled")
            return True
        clip = found[0]
        if clip["clip_id"] not in self.selection:
            self.select([clip["clip_id"]])
        else:
            self.selected = clip["clip_id"]
        self._redraw()
        self.sync_detail()
        import keymap
        menu.add_command(label=f"{track} · {clip['label'] or clip['clip_id']}", state="disabled")
        cameras = self.w.info.get("videos", [])
        if len(cameras) > 1:
            angles = tk.Menu(menu, tearoff=False)
            angles.add_command(label="Seguir monitor de Fuente", command=lambda: self._menu_action(self.assign_camera, None))
            for i, camera in enumerate(cameras):
                prefix = "✓ " if clip.get("camera") == i else ""
                angles.add_command(label=f"{prefix}V{i + 1} · {camera['label']}",
                                   command=lambda n=i: self._menu_action(self.assign_camera, n))
            locked = {t["track_id"] for t in self.doc["tracks"] if t.get("locked")}
            selected = set(self.selection)
            blocked = any(c["clip_id"] in selected and c["track_id"] in locked for c in self.doc["clips"])
            menu.add_cascade(label="Cámara de la selección", menu=angles,
                             state="disabled" if blocked else "normal")
        for label, action in (("Ver en la fuente", "montage.reveal_source"),
                              ("Editar etiqueta y motivo", "edit.edit"),
                              ("Aceptar", "edit.accept"), ("Activar", "edit.activate"),
                              ("Desactivar (no se reproduce ni exporta)", "edit.toggle"),
                              ("Dividir en el cabezal", "edit.split"),
                              ("Subir de pista", "montage.move_up"), ("Bajar de pista", "montage.move_down"),
                              ("Borrar dejando hueco", "edit.delete"),
                              ("Borrar y cerrar hueco", "montage.ripple_delete")):
            menu.add_command(label=label, accelerator=keymap.pretty_chords(action),
                             command=lambda a=action: editor.ejecutar(a))
        return True

    def edit_dialog(self):
        import customtkinter as ctk
        clip = copy.deepcopy(self._selected_clip())
        if any(t.get("locked") and t["track_id"] == clip["track_id"] for t in self.doc["tracks"]):
            raise ValueError(f"{clip['track_id']} está bloqueada.")
        store = self.w.layers.store
        win = ctk.CTkToplevel(self.w.f)
        win.title("Editar clip del montaje")
        win.geometry("520x330")
        win.transient(self.w.f.winfo_toplevel())
        ctk.CTkLabel(win, text="Etiqueta").pack(anchor="w", padx=15, pady=(12, 0))
        label = ctk.CTkEntry(win)
        label.insert(0, clip["label"])
        label.pack(fill="x", padx=15)
        ctk.CTkLabel(win, text="Motivo / nota de junta").pack(anchor="w", padx=15, pady=(8, 0))
        reason = ctk.CTkTextbox(win, height=90)
        reason.insert("1.0", clip.get("reason") or "")
        reason.pack(fill="x", padx=15)
        ctk.CTkLabel(win, text=f"Fuente {format_time(clip['source_ini'])[:-4]}–{format_time(clip['source_fin'])[:-4]}"
                               f" · {clip['origin']} · pista {clip['track_id']}",
                     text_color="gray60").pack(anchor="w", padx=15, pady=(8, 0))
        state = ctk.CTkOptionMenu(win, values=["Propuesto", "Aceptado", "Desactivado"])
        state.set(dict(zip(montaje.STATES, state.cget("values")))[clip["state"]])
        state.pack(pady=8)

        def close():
            from toolbar_ui import close_editor_dialog
            close_editor_dialog(win, self.w.editor.tl)

        def save(_e=None):
            try:
                fields = {"label": label.get().strip(), "reason": reason.get("1.0", "end-1c"),
                          "state": montaje.STATES[state.cget("values").index(state.get())]}
                if any(clip.get(key, "") != value for key, value in fields.items()):
                    if self.w.layers.store is not store or self.w.sources.loading or not self.doc:
                        raise ValueError("El proyecto cambió. Copia tu texto y pulsa Cancelar.")
                    if montaje.clip_by_id(self.doc, clip["clip_id"]) != clip:
                        raise ValueError("El clip cambió. Vuelve a abrirlo para editar la última versión.")
                    new_doc, _ = montaje.update_clip(self.doc, clip["clip_id"], **fields)
                    self.transact("editar clip", lambda: self.save(new_doc))
                close()
            except Exception as error:
                messagebox.showerror("No se guardó", str(error), parent=win)
            return "break"
        from toolbar_ui import edit_buttons
        edit_buttons(win, save, close)
        return True
