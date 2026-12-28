"""«Por revisar»: lo que la persona tiene que escuchar o decidir, en una sola lista dentro del inspector.

Las filas se calculan de lo que ya hay: las voces, el borrador, los planos y lo que dejó anotado el agente. Solo se
guarda qué se ha visto, por una clave que no cambia al calcularlo todo otra vez."""

from __future__ import annotations

import tkinter as tk
from bisect import bisect_right
from itertools import groupby

import customtkinter as ctk

import codex_editor
import editorial_trims as trims
from angle_director import PACES
from angles_lane import SWATCH
from codex_lane import CUT, DONE, PAUSE
from codex_ui import MEASURED
from editorial_io import atomic_write_json, explain, read_json
from editorial_layers import clock, elide
from inspector.components import button, enabled, grid_when, heading, menu, note
from inspector.theme import DISABLED, INSET, MUTED, SELECTED, SURFACE, SURFACE_RAISED, TEXT
from voice_review import REJECT

SCHEMA = "editorial-review-seen/1"
FILE = "revisado.json"
KINDS = {"voice": "Voces", "cut": "Cortes", "pause": "Pausas", "camera": "Cámaras", "agent": "Agente"}
COLORS = {"voice": "#ffbe5b", "cut": CUT, "pause": PAUSE, "camera": SWATCH, "agent": "#b79cf0"}
STATES = {"cut": "Se quita", "shorter": "Se acorta", "kept": "Se queda", "aside": "Apartado", "doubt": "Por confirmar",
          "overlap": "A la vez", "lost": "No se conservó", "listen": "Escúchalo"}
APPROVED = {"cut": "Se quita al aplicar", "shorter": "Se acorta al aplicar", "kept": "Se queda",
            "aside": "Apartado, no se corta"}  # Lo que dice la barra de estado al dar por bueno un corte.
ALL = "Todo"
SHARED = 0.7  # s. Un «sí» o una risa encima de otra voz no es algo que revisar.
BRIEF = "Pausa breve"  # Así empieza el motivo de las pausas naturales, que no se revisan.
ROW, HEAD = 42, 28  # px
VISIBLE = 12  # px. Más estrecho no se distingue en el timeline.


def _item(kind, key, a, b, title, detail, state):
    return {"id": f"{kind}:{key}", "type": kind, "t": round(float(a), 3), "end": round(float(b), 3), "title": title,
            "detail": " ".join((detail or "").split()), "seen": False, "state": state}


def voice_items(review):
    """Autoría dudosa y voces de pistas distintas que se pisan."""
    rows = sorted(((row, tid) for tid, lane in review.lanes.items() for row in lane.rows if row["voice"] != REJECT),
                  key=lambda found: found[0]["t_ini"])
    result, last = [], {}
    for row, tid in rows:
        name = review.labels.get(row["voice"], row["voice"])
        if row["risk"] and not row["edited"]:
            result.append(_item("voice", row["word_ids"][0], row["t_ini"], row["t_fin"], f"¿Es {name}?", row["text"],
                                "doubt"))
        for other, before in last.items():
            end = min(before["t_fin"], row["t_fin"])
            if other != tid and end - row["t_ini"] >= SHARED:
                who = review.labels.get(before["voice"], before["voice"])
                title = f"{name} en dos pistas a la vez" if before["voice"] == row["voice"] else f"{who} y {name} a la vez"
                result.append(_item("voice", before["word_ids"][0] + "+" + row["word_ids"][0], row["t_ini"], end, title,
                                    row["text"], "overlap"))
        if tid not in last or row["t_fin"] > last[tid]["t_fin"]:
            last[tid] = row
    return result


def lost_items(review):
    """Las correcciones que no pasaron a la transcripción nueva. Salen hasta que la persona corrige ese tramo."""
    return [_item("voice", f"lost-{tid}-{round(lost['t'] * 1000)}", lost["t"],
                  max(lost["t"], row["t_fin"]) if row else lost["t"],
                  f"Corregir otra vez · {lost['voice']}", lost["text"], "lost") for lost, tid, row in review.unsolved()]


def natural(measured):
    """Claves de las pausas breves que forman parte del ritmo al hablar. No necesitan que nadie las mire."""
    import pause_analysis

    return {pause_analysis.key(p) for p in (measured or {}).get("pauses", ()) if p["why"].startswith(BRIEF)}


def draft_items(report, brief=()):
    """Cada corte propuesto y cada pausa que se decide."""
    result = [_item(("cut" if p["type"] == "content" else "pause"), p["key"], p["t_ini"], p["t_fin"], p["title"],
                    p["reason"], ("shorter" if p["action"] == "tighten" else "cut") if p["enabled"] else
                    "kept" if p["kept"] else "aside") for p in report.pieces]
    shown = {p["key"] for p in report.pieces}
    return result + kept_items((p for p in report.pauses if p["action"] == "keep" and not p["covered"]
                                and p["key"] not in shown), brief)


def kept_items(rows, brief=()):
    return [_item("pause", p["key"], p["t_ini"], p["t_fin"], "Pausa de " + codex_editor.spoken_seconds(p["seconds"]),
                  p["reason"], "kept") for p in rows if p["key"] not in brief and not p["reason"].startswith(BRIEF)]


def standing(rows, document):
    """Las pausas conservadas que siguen ahí. Un corte a mano sobre el silencio ya decidió la suya."""
    cut = trims.enabled_intervals(document)
    hand = trims.merge_intervals((c["t_ini"], c["t_fin"]) for c in document["cuts"]
                                 if c["enabled"] and not c.get("codex"))
    for row in rows:
        a, b = row["t_ini"], row["t_fin"]
        if codex_editor.intersects(hand, a, b):
            continue
        if not codex_editor.intersects(cut, a, b) or (
                b - a - trims.removed_seconds(cut, a, b) >= trims.PROPOSAL_MIN_SECONDS):
            yield row


def camera_items(shots, lane, shortest, to_program):
    """Los planos que el director no pudo resolver bien. Los elegidos a mano ya están decididos."""
    result = []
    for shot in shots:
        length = to_program(shot.t_fin) - to_program(shot.t_ini)
        if shot.reason == "manual" or length <= 0:
            continue
        if shot.reason == "picture" or (shot.reason == "quiet" and lane.heard(shot, seen=False)):
            detail = lane.why(shot)
        elif length < shortest - 0.05 and len(shots) > 1:
            detail = "Dura solo " + codex_editor.spoken_seconds(length)
        else:
            continue
        result.append(_item("camera", f"{round(shot.t_ini * 1000)}-{shot.camera}", shot.t_ini, shot.t_fin,
                            f"V{shot.camera + 1} · {lane.name(shot.camera)}", detail, "doubt"))
    return result


def agent_items(points):
    """Las reservas con las que el agente aprobó una fase y lo que la app resolvió cuando él no pudo."""
    return [_item("agent", p["ref"], p["t"], p["end"], p["title"], p["detail"], "listen") for p in points]


class ReviewList:
    def __init__(self, workspace):
        self.w = workspace
        self.page = None
        self.selected = None
        self.settled = None  # Lo que se acaba de decidir. «Visto» sigue ahí hasta que se vuelve a esa fila.
        self.kind = None  # El tipo que se muestra, o None con todos.
        self._place = -1, 0.0  # Dónde se quedó, aunque su fila ya no exista.
        self._cached = None, []
        self._seen = None, set()
        self._sweeps = []  # Lo que se dio por visto de una vez. Una lista por cada vez, para poder deshacerlo.
        self._rows, self._tops = [], [0]
        self._waiting = False
        workspace.layers.register("seen", lambda: self._sweeps, self._sweep)

    # ---- datos ----
    def _key(self):
        w = self.w
        return w.layers.store, w.voices.master, w.trims, w.codex.review.report, w.program.track

    def ready(self):
        return bool(self.w.info and self.w._master_path() and self.w.codex.ready())

    def items(self):
        """Todo lo que hay por revisar, agrupado por tipo y en orden de tiempo. Son datos JSON."""
        if not self.ready():
            return []
        key = self._key()
        if self._cached[0] is None or any(a is not b for a, b in zip(self._cached[0], key, strict=True)):
            self._cached = key, self._collect()
        seen = self._read()
        # Antes se anotaba la fila sin lo que decidía.
        return [{**item, "seen": not seen.isdisjoint((self._decision(item), item["id"]))} for item in self._cached[1]]

    @staticmethod
    def _decision(item):
        """Lo que se guarda al verlo. Otra propuesta que decide lo contrario sobre ese corte vuelve a estar sin ver."""
        state = "cut" if item["state"] == "shorter" else item["state"]  # Quitarla o acortarla se anota igual.
        return f"{item['id']}:{state}" if item["type"] in ("cut", "pause") else item["id"]

    def _collect(self):
        w = self.w
        review, angles, found = w.codex.review, w.angles, []
        if w.voices.review:
            found += lost_items(w.voices.review) + voice_items(w.voices.review)
        measured = None
        if review.pending and review.report:
            measured = review.current.get("pauses")
            found += draft_items(review.report, natural(measured))
        applied = (w.trims.get("pauses") or {}).get("kept")
        if applied and not measured:
            found += kept_items(standing(applied, w.program.document), natural(self._measured()))
        shots = w.program.track.shots
        if shots:
            found += camera_items(shots, angles.lane, PACES[angles.doc["pace"]].shortest, w.program.to_program)
        if agent := getattr(w, "agent", None):  # Llama a `refresh` cuando anota algo.
            found += agent_items(agent.points())
        order = list(KINDS)
        return sorted({item["id"]: item for item in found}.values(), key=lambda i: (order.index(i["type"]), i["t"]))

    def _measured(self):
        """La medición guardada. Solo dice qué pausas son breves, así que no hace falta comprobar el audio."""
        try:
            return read_json(self.w.layers.store.root / "views" / MEASURED)
        except (OSError, ValueError):
            return None

    @property
    def count(self):
        """Cuántas quedan sin ver."""
        return sum(not item["seen"] for item in self.items())

    @property
    def _path(self):
        return self.w.codex.archive().directory.parent / FILE

    def _read(self):
        path = self._path
        if self._seen[0] != path:
            try:
                doc = read_json(path) if path.is_file() else {}
                ids = set(doc.get("seen", ())) if doc.get("schema", SCHEMA) == SCHEMA else set()
            except (AttributeError, OSError, TypeError, ValueError) as error:
                self.w._append_log(f"Por revisar · No se pudo leer lo que ya habías visto. {error}")
                ids = set()
            self._seen = path, ids
        return self._seen[1]

    def find(self, identifier):
        return next((item for item in self.items() if item["id"] == identifier), None)

    def _known(self, identifier):
        item = self.find(identifier)
        if item is None:
            raise ValueError("Eso ya no está en la lista por revisar.")
        return item

    # ---- acciones ----
    def mark(self, identifier, seen=True):
        """Marca una fila como vista o sin ver. No entra en el historial, porque no cambia el episodio."""
        ids, mark = set(self._read()), self._decision(self._known(identifier))
        ids -= {identifier, mark}
        if seen:
            ids.add(mark)
        self._write(ids)
        return self.find(identifier)

    def mark_shown(self):
        """Da por vistas todas las filas que se enseñan, sin decidir nada. ⌘Z lo deshace. Devuelve cuántas eran."""
        marks = [self._decision(item) for item in self._shown() if not item["seen"]]
        if marks:
            said = f"{len(marks)} cosas vistas" if len(marks) > 1 else "1 cosa vista"
            self.w.layers.transact(said, ["seen"], lambda: self._sweep([*self._sweeps, marks]))
            self.w.editor.status(said + " · Deshacer lo recupera")
        return len(marks)

    def _sweep(self, sweeps):
        """Pone o quita lo que se dio por visto de una vez. Lo que se marcó fila a fila no cambia."""
        ids, same = set(self._read()), min(len(sweeps), len(self._sweeps))
        ids.difference_update(*self._sweeps[same:])
        ids.update(*sweeps[same:])
        self._write(ids)
        self._sweeps = sweeps

    def _write(self, ids):
        atomic_write_json(self._path, {"schema": SCHEMA, "seen": sorted(ids)})
        self._seen = self._path, ids
        self._update()

    def decide(self, identifier, action):
        """`keep` conserva, `remove` quita y `restore` vuelve a la propuesta. Queda visto y se puede deshacer."""
        item, review = self._known(identifier), self.w.codex.review
        if item["type"] not in ("cut", "pause"):
            raise ValueError("Solo se conservan o se quitan los cortes y las pausas.")
        if not review.pending:
            raise ValueError("Esta pausa ya se aplicó así. Para quitarla, córtala en el timeline.")
        key = identifier.partition(":")[2]
        if action == "restore":
            self.stay_seen(key, lambda: review.restore_piece(key))
        elif action in ("keep", "remove"):
            self.stay_seen(key, lambda: review.set_keep(key, action == "keep"))
        else:
            raise ValueError("Elige keep, remove o restore.")
        return self.find(identifier)

    def _of(self, key):
        """La fila de un corte o una pausa del borrador, o None. Las pausas breves no tienen."""
        return next((i for i in self.items() if i["type"] in ("cut", "pause") and i["id"].partition(":")[2] == key), None)

    def stay_seen(self, key, change):
        """Aplica lo que la persona decide sobre un corte. Queda visto, también si ya estaba así.

        ⌘Z devuelve las dos cosas a la vez: si nadie lo había visto antes, vuelve a estar sin ver."""
        layers = self.w.layers
        last = layers.history.peek_undo()
        change()
        item, entry = self._of(key), layers.history.peek_undo()
        if item and item["id"] == self.selected:
            self.settled = self.selected
        if not item or item["seen"]:
            return
        if entry is last:  # No cambió nada, así que no hay nada que deshacer.
            self.mark(item["id"])
        else:
            layers.join(entry, "seen", lambda: self._sweep([*self._sweeps, [self._decision(item)]]))

    def approve(self, *, then_next=False):
        """`E`: da por bueno lo elegido tal como está. Con `then_next`, `⇧E`, pasa además a lo siguiente sin ver.

        True si era para la lista. Una fila que ya no está elegida en el timeline se quedó atrás y no se marca."""
        lane, item = self.w.codex.review.lane, self.find(self.selected) if self.selected else None
        if lane.chosen():
            item = self._of(lane.selected)
        elif not item or not self._held(item):
            return False

        def change():
            if item:
                self.mark(item["id"])
                if item["id"] == self.selected:
                    self.settled = self.selected
            said = APPROVED.get(item["state"] if item else "kept")
            self.w.editor.status("Visto" + (f" · {said}" if said else ""))
            if then_next:
                self.next()

        self._run(change)
        return True

    def _held(self, item):
        """Si lo que señala la fila sigue elegido en el timeline. Lo que no se puede elegir, si no se eligió otra cosa."""
        w, lane, shot = self.w, self.w.codex.review.lane, self.w.angles.lane.chosen()
        if item["type"] in ("cut", "pause"):
            return lane.selected == item["id"].partition(":")[2]
        if item["type"] == "camera":
            return shot is not None and shot == w.angles.track.index((item["t"] + item["end"]) / 2)
        row = self._voice(item)[1] if item["type"] == "voice" else None
        if row:
            return w.voices.selection is row
        return not (lane.selected or shot is not None or w.voices.selection or w.layers.selected and w.layers.selected[1])

    def go(self, identifier):
        """Lleva el cabezal a una fila y selecciona en el timeline lo que señala."""
        item, w = self._known(identifier), self.w
        if self.kind not in (None, item["type"]):
            self.kind = None
        other = identifier != self.selected
        self.selected, self._place = identifier, (list(KINDS).index(item["type"]), item["t"])
        self.settled = None
        if w.montage.mode == "montage":
            w.set_mode("source")
        if other:  # Si no, al reproducir volvería a sonar la fila de antes. Fuente recupera su rango al volver.
            w.voices.unloop()
        self._frame(item)
        self._select(item)
        self._update(show=True)
        return item

    def point(self, key):
        """Lo que se elige en el carril del borrador es lo elegido aquí. Sin fila, nada queda elegido."""
        item = self._of(key)
        if (item and item["id"]) == self.selected:
            return
        self.selected, self.settled = item and item["id"], None
        if item:
            self._place = list(KINDS).index(item["type"]), item["t"]
        self._update(show=True)

    def _frame(self, item):
        """Mueve la vista solo si lo señalado queda fuera o no se distingue."""
        ed = self.w.editor
        a, b = ed.line_time(item["t"]), ed.line_time(item["end"])
        ed._mover_playhead(a)
        start, span = ed.view
        geometry = ed._tl_geo()
        width = geometry[1] if geometry else 1
        if a < start or b > start + span or 0 < (b - a) * width / span < VISIBLE:
            ed.view = [max(0, a - 8), max(20, b - a + 16)]
            ed._clamp_view()
            ed._refresh_view(False)

    def _select(self, item):
        w, middle = self.w, (item["t"] + item["end"]) / 2
        if item["type"] in ("voice", "agent"):
            w.angles.lane.selected = None
        if item["type"] == "voice":
            tid, row = self._voice(item)
            w.voices.select(tid, row)
            w.editor.ver_carril(f"voice:{tid}", f"program:voice:{tid}")
        elif item["type"] == "camera":
            w.angles.lane.select(middle)
            w.editor.ver_carril("angles", "program:shots")
        elif item["type"] == "agent":
            # Puede ser cualquier cosa, también algo que ya no está. Basta con llevar ahí y soltar lo de antes, para que
            # las teclas no actúen sobre ello.
            w.layers.clear_selection()
            w.layers.sync_detail()
        else:
            # También en Con cortes: la barra de detalle y, al volver a Original, las teclas van a lo que señala la lista.
            w.codex.review.lane.select(item["id"].partition(":")[2])
            if w.program.on:
                joints = w.program.map.joints
                index = bisect_right(joints, middle, key=lambda joint: joint[1]) - 1
                w.program.select(index if index >= 0 and middle < joints[index][2] else None)
                w.editor.ver_carril("program:cuts")
                return
            w.editor.ver_carril("codex:draft")
        w.editor._dibujar_timeline()

    def _voice(self, item):
        """(pista, tramo) de una fila de voz. En un cruce, la que entra encima. Sin tramo si ahí ya no hay texto."""
        key, review = item["id"].partition(":")[2], self.w.voices.review
        if item["state"] == "lost":
            return next((tid, row) for lost, tid, row in review.unsolved()
                        if key == f"lost-{tid}-{round(lost['t'] * 1000)}")
        wid = key.rpartition("+")[2]
        return next((tid, row) for tid, lane in review.lanes.items() for row in lane.rows
                    if row["word_ids"][0] == wid)

    def _shown(self):
        return [item for item in self.items() if self.kind in (None, item["type"])]

    def _position(self, rows):
        """(cuántas filas quedan antes de la actual, si la actual sigue ahí)."""
        at = next((i for i, row in enumerate(rows) if row["id"] == self.selected), None)
        if at is not None:
            return at, True
        order = list(KINDS)
        return bisect_right(rows, self._place, key=lambda r: (order.index(r["type"]), r["t"])), False

    def next(self):
        """Va a lo siguiente sin ver y, al llegar al final, vuelve a empezar. None si ya está todo visto."""
        rows = self._shown()
        at, here = self._position(rows)
        start = at + here
        item = next((row for row in rows[start:] + rows[:start] if not row["seen"]), None)
        if item is None:
            self.w.editor.status(f"En {KINDS[self.kind]} ya está todo visto. Elige Todo para ver lo demás."
                                 if self.kind and self.count else "No queda nada por revisar.")
            return None
        return self.go(item["id"])

    def previous(self):
        """Vuelve a la fila de antes, vista o no. None si es la primera."""
        rows = self._shown()
        at, _ = self._position(rows)
        if not at:
            self.w.editor.status("Es lo primero de la lista.")
            return None
        return self.go(rows[at - 1]["id"])

    def show(self, kind=None):
        """Enseña solo un tipo (`voice`, `cut`, `pause`, `camera`, `agent`) o todos con None."""
        if kind is not None and kind not in KINDS:
            raise ValueError("Elige " + ", ".join(KINDS) + ".")
        self.kind = kind
        self._update()

    def open(self):
        inspector = self.w.inspector
        if not inspector.visible:
            inspector.toggle()
        inspector.select("Revisar")
        self._update()

    def refresh(self):
        """Algo cambió. Se calcula de nuevo cuando alguien lo mire."""
        self._cached = None, []
        self._update()

    # ---- vista ----
    def build(self, parent):
        """La página del inspector. La lista es un solo Canvas y dibuja únicamente las filas a la vista."""
        page = self.page = tk.Frame(parent, bg=SURFACE)
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        top = page.content = ctk.CTkFrame(page, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=INSET, pady=(12, 6))
        top.grid_columnconfigure(0, weight=1)
        heading(top, "Por revisar").grid(row=0, column=0, sticky="ew")
        self.filter = menu(top, [ALL, *KINDS.values()], self._filter, width=104)
        self.filter.grid(row=0, column=1, sticky="e")
        self.summary = note(top, "")
        self.summary.grid(row=1, column=0, sticky="ew")
        self.all_seen = button(top, "", lambda: self._run(self.mark_shown),
                            tip="Da por vistas todas las filas que enseña la lista. No cambia ningún corte.")
        self.canvas = page.canvas = tk.Canvas(page, bg=SURFACE, width=100, height=100, highlightthickness=0,
                                              borderwidth=0, yscrollincrement=1)
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=(6, 0))
        self.scrollbar = ctk.CTkScrollbar(page, width=12, command=self.canvas.yview)
        page.grid_columnconfigure(1, minsize=12)
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.canvas.bind("<Configure>", lambda _: self._draw())
        self.canvas.bind("<Map>", lambda _: self._update())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Double-Button-1>", self._double)
        self.fonts = ctk.CTkFont(size=12, weight="bold"), ctk.CTkFont(size=11)
        self._build_actions(page)
        return page

    def _build_actions(self, page):
        box = ctk.CTkFrame(page, fg_color="transparent")
        box.grid(row=2, column=0, columnspan=2, sticky="ew", padx=INSET, pady=(6, 12))
        box.grid_columnconfigure((0, 1, 2), weight=1, uniform="actions")
        self.detail = note(box, "")
        self.detail.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        self.buttons = {}
        for name, text, row, column, span, command, tip in (
            ("keep", "Conservar", 1, 0, 1, lambda: self._decide("keep"), "No se corta al aplicar el borrador."),
            ("remove", "Quitar", 1, 1, 1, lambda: self._decide("remove"), "Se corta al aplicar el borrador."),
            ("restore", "Restaurar", 1, 2, 1, lambda: self._decide("restore"), "Vuelve a lo que propuso el agente."),
            ("voice", "Corregir voz…", 1, 0, 3, self._correct, "Cambia quién habla en este tramo."),
            ("camera", "Usar otra cámara…", 1, 0, 3, self._cameras, "Elige la cámara de este plano."),
            ("previous", "Anterior", 2, 0, 1, self.previous, "Vuelve a la fila de antes."),
            ("seen", "Visto", 2, 1, 1, self._toggle_seen, "Marca como visto y pasa a lo siguiente."),
            ("next", "Siguiente", 2, 2, 1, self.next, "Va a lo siguiente que no has visto."),
        ):
            control = button(box, text, command, tip=tip)
            layout = {"row": row, "column": column, "columnspan": span, "sticky": "ew", "padx": 2, "pady": 2}
            self.buttons[name] = control, layout
            if row == 2:
                control.grid(**layout)

    def _update(self, *, show=False):
        """Junta los avisos seguidos en un solo repaso. Fuera de la vista no cuesta nada."""
        if not self.page or not self.canvas.winfo_ismapped():
            return
        self._show = show or (self._waiting and self._show)
        if not self._waiting:
            self._waiting = True
            self.page.after_idle(self._render)

    def _render(self):
        self._waiting = False
        items = self.items()
        rows = [item for item in items if self.kind in (None, item["type"])]
        self._rows = []
        for kind, group in groupby(rows, key=lambda item: item["type"]):
            group = list(group)
            self._rows += [(kind, sum(not i["seen"] for i in group), len(group)), *group]
        self._tops = [0]
        for row in self._rows:
            self._tops.append(self._tops[-1] + (HEAD if isinstance(row, tuple) else ROW))
        self.filter.set(KINDS.get(self.kind, ALL))
        waiting = sum(not item["seen"] for item in items)
        flow = getattr(self.w, "flow", None)
        # Solo si la franja está a la vista y tiene qué aplicar.
        strip = flow and flow.doc and not flow.doc["seen"] and not flow.covered and flow.unapplied
        self.summary.configure(text=(
            f"Queda{'n' * (waiting > 1)} {waiting} de {len(items)}. Pulsa una para ir a ese punto."
            + " Con todo visto, arriba sale Aplicar cortes." * bool(strip) if waiting else
            "Todo visto." if items else "No hay nada por revisar." if self.ready() else
            "Procesa las voces o abre un proyecto para ver qué conviene revisar."))
        shown = sum(not item["seen"] for item in rows)
        self.all_seen.configure(text=f"Dar {shown} por vistas")
        grid_when(self.all_seen, shown > 1, row=1, column=1, sticky="ne", pady=(4, 0))
        self._show_actions()
        self.canvas.configure(scrollregion=(0, 0, 1, max(1, self._tops[-1])))
        if self._show:
            self._reveal()
        self._draw()

    def _show_actions(self):
        item = self.find(self.selected) if self.selected else None
        kind = item and item["type"]
        text = f"{STATES[item['state']]} · {item['detail']}".rstrip(" ·") if item else ""
        self.detail.configure(text=text if len(text) <= 170 else text[:169].rstrip() + "…")
        w, review = self.w, self.w.codex.review
        free = not (w.processing or w.codex.busy)
        key = self.selected.partition(":")[2] if item else None
        proposed = bool(kind in ("cut", "pause") and review.pending and review.find(key))
        decidable = free and proposed
        usable = {"keep": decidable and item["state"] != "kept",
                  "remove": decidable and item["state"] not in ("cut", "shorter"),
                  "restore": decidable and key in review.touched()}
        for name, (control, layout) in self.buttons.items():
            if layout["row"] == 1:
                grid_when(control, kind == name or (name in usable and proposed), **layout)
                enabled(control, usable.get(name, free))
        seen, _ = self.buttons["seen"]
        seen.configure(text="Sin ver" if item and item["seen"] and item["id"] != self.settled else "Visto")
        enabled(seen, item)

    def _reveal(self):
        at = next((i for i, row in enumerate(self._rows) if not isinstance(row, tuple) and row["id"] == self.selected),
                  None)
        if at is None:
            return
        height, total = self.canvas.winfo_height(), max(1, self._tops[-1])
        top, bottom, now = self._tops[at], self._tops[at + 1], self.canvas.canvasy(0)
        if top < now or bottom > now + height:
            self.canvas.yview_moveto(max(0, (top + bottom - height) / 2) / total)

    def _scrolled(self, start, end):
        self.scrollbar.set(float(start), float(end))
        grid_when(self.scrollbar, float(end) - float(start) < 0.99999, row=1, column=1, sticky="ns")
        self._draw()

    def _draw(self):
        canvas = self.canvas
        canvas.delete("all")
        top, width, height = canvas.canvasy(0), canvas.winfo_width(), canvas.winfo_height()
        first = max(0, bisect_right(self._tops, top) - 1)
        for index in range(first, len(self._rows)):
            y = self._tops[index]
            if y >= top + height:
                break
            row = self._rows[index]
            (self._draw_head if isinstance(row, tuple) else self._draw_row)(canvas, row, y, width)

    def _draw_head(self, canvas, head, y, width):
        kind, waiting, total = head
        canvas.create_text(8, y + HEAD / 2 + 2, anchor="w", fill=COLORS[kind], font=self.fonts[0], text=KINDS[kind])
        canvas.create_text(width - 6, y + HEAD / 2 + 2, anchor="e", fill=MUTED, font=self.fonts[1],
                           text=f"{waiting} de {total}" if waiting else f"{total} vistas" if total > 1 else "Vista")

    def _draw_row(self, canvas, item, y, width):
        chosen, seen = item["id"] == self.selected, item["seen"]
        canvas.create_rectangle(0, y + 1, width, y + ROW - 1, outline="", fill=SELECTED if chosen else SURFACE_RAISED)
        canvas.create_rectangle(0, y + 1, 3, y + ROW - 1, outline="", fill=DISABLED if seen else COLORS[item["type"]])
        bold, plain = self.fonts
        time = ("✓ " if seen else "") + clock(item["t"])
        canvas.create_text(width - 6, y + 13, anchor="e", fill=MUTED, font=plain, text=time)
        ink = DISABLED if seen and not chosen else TEXT
        canvas.create_text(10, y + 13, anchor="w", fill=ink, font=bold,
                           text=elide(bold.measure, item["title"], width - 28 - plain.measure(time)))
        canvas.create_text(10, y + 30, anchor="w", fill=DISABLED if seen and not chosen else MUTED, font=plain,
                           text=elide(plain.measure, f"{STATES[item['state']]} · {item['detail']}"[:200], width - 18))

    # ---- gestos ----
    def _at(self, event):
        index = bisect_right(self._tops, self.canvas.canvasy(event.y)) - 1
        row = self._rows[index] if 0 <= index < len(self._rows) else None
        return None if isinstance(row, tuple) else row

    def _run(self, action):
        """Lo que pulsa la persona. Lo que no se puede hacer se explica en la barra de estado."""
        try:
            return action()
        except (OSError, ValueError) as error:
            self.w.editor.status(explain(error))
            self.refresh()

    def _click(self, event):
        item = self._at(event)
        if item:
            self._run(lambda: self.go(item["id"]))
            # El teclado sigue en el timeline: Espacio reproduce y las teclas de edición actúan sobre lo elegido.
            self.w.editor.tl.focus_set()

    def _double(self, event):
        item = self._at(event)
        if item and item["type"] == "voice":
            self._correct()

    def _filter(self, label):
        self.show(next((key for key, text in KINDS.items() if text == label), None))

    def _decide(self, action):
        def change():
            identifier, review = self.selected, self.w.codex.review
            before = review.edits
            self.decide(identifier, action)
            review.lane.tell(identifier.partition(":")[2], before, DONE.get(action))

        self._run(change)

    def _toggle_seen(self):
        def change():
            seen = self.selected == self.settled or not self._known(self.selected)["seen"]
            self.mark(self.selected, seen)
            if seen:
                self.settled = self.selected
                self.next()

        self._run(change)

    def _correct(self):
        def change():
            tid, row = self._voice(self._known(self.selected))
            if not row:
                raise ValueError("Ahí ya no hay texto que corregir. Márcalo como visto.")
            self.w.voices.dialog(tid, row)

        self._run(change)

    def _cameras(self):
        item = self.find(self.selected)
        if item is None:
            self.refresh()
            return
        choices, anchor = tk.Menu(self.page, tearoff=False), self.buttons["camera"][0]
        self.w.angles.lane.choices(choices, item["t"], item["end"], int(item["id"].rpartition("-")[2]))
        try:
            choices.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            choices.grab_release()
            choices.destroy()
