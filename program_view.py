"""The programme with its cuts already made, to watch it before making them.

It is a view and not a document: the stretches come from the cuts under review, nothing is saved and
the Montaje of the user has no part in it."""

from __future__ import annotations

import subprocess
import threading
from bisect import bisect_left, bisect_right

import editorial_trims as trims
import medios
import timeline_exchange as exchange
from editorial_angles import Track
from editorial_layers import clock
from playback_clock import AudioClock

HEIGHT = 32
GRAB = 6  # px at each side of a union where it can be clicked.
APART = 3  # px between two unions. Closer ones are drawn as one.
KEPT = ("#2b5a4d", "#34695a")  # Alternate, so that a union is visible before reading anything.
JOIN = "#f2b766"
BG, LINE = "#161a20", "#282e35"
FONT = ("TkDefaultFont", 10, "bold")
LANE = "program:cuts"
LISTEN = 2.0  # s heard before a union when it is played.

SKIP = 10.0  # s of media. A shorter cut is decoded and dropped, which is quicker than opening the files again.
AHEAD = 5.0  # s left of a stretch when the decoder of the next one is opened.
STEP = 0.1  # s written to the player at a time.


# ---- sound ----
class _Decoder:
    """The mix of the active tracks from a time of Fuente on, as raw samples."""

    def __init__(self, video, tracks, start):
        self.start, self.read = start, 0  # `read` in frames of sound.
        self.header, self.rate, self.block = b"", 0, 0
        self.proc = medios.popen_gestionado(medios.comando_mezcla(video, tracks, start),
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def open(self):
        """Read up to the first sample. False if the media gives no sound from there on."""
        head = self.proc.stdout.read(12)
        while len(head) >= 12:
            chunk = self.proc.stdout.read(8)
            if len(chunk) < 8:
                break
            head += chunk
            if chunk[:4] == b"data":
                self.header = head
                return self.rate > 0 and self.block > 0
            size = int.from_bytes(chunk[4:], "little")
            body = self.proc.stdout.read(size + size % 2)
            head += body
            if chunk[:4] == b"fmt ":
                self.rate, self.block = int.from_bytes(body[4:8], "little"), int.from_bytes(body[12:14], "little")
        return False

    def take(self, count):
        data = self.proc.stdout.read(count * self.block)
        self.read += count
        return data

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.proc.stdout.close()


class ProgramPlayer(medios.Reproductor):
    """The usual player, which also plays a run of stretches through a single FFplay.

    A union is then the next sample of the same sound: it leaves no gap, however many there are."""

    def __init__(self):
        super().__init__()
        self._pieces, self._starts = None, []
        self._stopped = threading.Event()
        self._decoders, self._feeder = [], None

    def play_pieces(self, video, tracks, pieces, at, rate=1.0):
        """Play `pieces` from the time `at` of their timeline. Returns why it cannot, or None."""
        self.stop()
        if not tracks:
            return "no hay pistas activas (todo muteado)"
        if not medios.ffplay_disponible():
            return "ffplay no está disponible en este equipo"
        limit = medios.audio_max_rate()
        rate = max(0.01, float(rate))
        speed = medios.filtro_velocidad(rate, rubberband=medios.rubberband_disponible(), max_rate=limit)
        self.rate, self.mudo, self.error_tail = rate, rate > limit + 1e-9, ""
        self._stopped = stopped = threading.Event()
        # The clock belongs to the whole programme, so there is nothing to translate at a union.
        clock_ = AudioClock(at, rate)
        command = ["ffplay", "-nodisp", "-autoexit", "-sync", "audio", "-stats", "-loglevel", "info", "-"]
        with self._lock:
            pf = medios.popen_gestionado(
                ["ffmpeg", "-v", "error", "-nostdin", "-f", "wav", "-i", "pipe:0", "-af", speed, "-f", "wav", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) if speed else None
            try:
                pp = medios.popen_gestionado(command, stdin=pf.stdout if pf else subprocess.PIPE,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            except Exception:
                if pf:
                    pf.kill()
                    pf.wait()
                    pf.stdin.close()
                    pf.stdout.close()
                raise
            if pf:
                pf.stdout.close()
            self._procs, self.clock = (pf or pp, pp), clock_
            self._pieces, self._starts = pieces, [p["seq_ini"] for p in pieces]
        self._reader = threading.Thread(target=self._listen, args=(pp, clock_), daemon=True, name="audio-clock")
        self._feeder = threading.Thread(target=self._feed, args=((pf or pp).stdin, video, list(tracks), pieces, at, stopped),
                                        daemon=True, name="audio-program")
        self._reader.start()
        self._feeder.start()
        return None

    def _listen(self, player, clock_):
        buffer = bytearray()
        try:
            for value in iter(lambda: player.stderr.read(1), b""):
                if value in (b"\r", b"\n"):
                    line = buffer.decode("utf-8", "replace")
                    buffer.clear()
                    if not clock_.feed(line) and "M-A:" not in line:
                        self.error_tail = (self.error_tail + line + "\n")[-1000:]
                elif len(buffer) < 4096:
                    buffer.extend(value)
        finally:
            player.stderr.close()

    def _decoder(self, stopped, *args):
        """A new decoder that `stop` can reach, or None if it is already too late."""
        with self._lock:
            if stopped.is_set():
                return None
            decoder = _Decoder(*args)
            self._decoders.append(decoder)
            return decoder

    def _drop(self, decoder):
        with self._lock:
            if decoder in self._decoders:
                self._decoders.remove(decoder)
        decoder.close()

    def _feed(self, sink, video, tracks, pieces, at, stopped):
        """Write only the kept samples. The pipe of the player sets the pace."""
        decoder = ahead = None
        rate = block = written = 0
        try:
            for i, piece in enumerate(pieces):
                start = piece["source_ini"] + max(0.0, at - piece["seq_ini"])
                here = decoder and decoder.start + decoder.read / rate
                if decoder is None or not -1 / rate < start - here <= SKIP:
                    if decoder:
                        self._drop(decoder)
                    decoder = ahead if ahead and abs(ahead.start - start) < 1e-6 else \
                        self._decoder(stopped, video, tracks, start)
                    ahead = None
                    if decoder is None:
                        return
                    if not decoder.open():
                        if not rate:
                            self.error_tail = "El medio no entrega audio."
                            return
                        decoder.rate, decoder.block = rate, block  # Silence until the next stretch.
                    if not rate:
                        rate, block = decoder.rate, decoder.block
                        sink.write(decoder.header)
                step = max(1, round(STEP * rate))
                extra = round((start - decoder.start) * rate) - decoder.read
                while extra > 0 and not stopped.is_set():
                    decoder.take(min(extra, step * 10))
                    extra -= step * 10
                # Counted from the beginning of the sound, so that the rounding of many unions does not add up.
                left = round((piece["seq_fin"] - at) * rate) - written
                following = pieces[i + 1]["source_ini"] if i + 1 < len(pieces) else None
                far = following is not None and not 0 <= following - piece["source_fin"] <= SKIP
                while left > 0:
                    if stopped.is_set():
                        return
                    if far and ahead is None and left < AHEAD * rate:
                        ahead = self._decoder(stopped, video, tracks, following)
                    count = min(left, step)
                    sink.write(decoder.take(count).ljust(count * block, b"\0"))
                    left -= count
                    written += count
                sink.flush()
        except (OSError, ValueError):
            pass  # The player was closed. `stop` cleans up.
        finally:
            for one in (decoder, ahead):
                if one:
                    self._drop(one)
            try:
                sink.close()
            except OSError:
                pass

    def line(self):
        """Position on the timeline that is being played, which has no jumps at the unions."""
        return super().position()

    def position(self):
        """Position in the media, as when a single stretch plays."""
        t = super().position()
        if t is None or not self._pieces:
            return t
        piece = self._pieces[max(0, bisect_right(self._starts, t) - 1)]
        return min(piece["source_fin"], piece["source_ini"] + max(0.0, t - piece["seq_ini"]))

    def stop(self):
        self._stopped.set()
        with self._lock:
            decoders, self._pieces = list(self._decoders), None
        for decoder in decoders:
            if decoder.proc.poll() is None:
                decoder.proc.kill()
        super().stop()
        feeder, self._feeder = self._feeder, None
        if feeder:
            feeder.join(timeout=2)


def player():
    """A player that is also stopped when the app closes."""
    result = ProgramPlayer()
    medios._REPRO_GLOBAL.append(result)
    return result


# ---- clock ----
class ProgramMap:
    """What the cuts leave, one stretch after another, as `editorial_montaje.SequenceMap` does for clips."""

    keep_gaps = False

    def __init__(self, info, document, cuts):
        self.info, self.cuts = info, cuts
        self.program = exchange.Program(info, document)
        self.pieces = [{"seq_ini": at, "seq_fin": at + (b - a), "source_ini": a, "source_fin": b, "program": True}
                       for at, a, b in self.program.stretches]
        self.starts = [p["seq_ini"] for p in self.pieces]
        self.sources = [p["source_ini"] for p in self.pieces]
        self.extent = self.total = self.pieces[-1]["seq_fin"] if self.pieces else 0.0
        ends = [0.0, *(p["source_fin"] for p in self.pieces)]
        # [(position, start, end)] of what is missing at each union, and at both ends of the episode.
        self.joints = [(at, a, b) for at, a, b in
                       zip([*self.starts, self.extent], ends, [*self.sources, float(info["duracion"])]) if b - a > 1e-6]
        self.angle_at = self.angle_next = None

    def _piece(self, index, source):
        return {**self.pieces[index], "index": index, "source_t": source}

    def to_source(self, t):
        index = bisect_right(self.starts, float(t)) - 1
        if index < 0 or t >= self.pieces[index]["seq_fin"]:
            return None
        piece = self.pieces[index]
        return self._piece(index, piece["source_ini"] + (t - piece["seq_ini"]))

    def siguiente(self, piece_or_t):
        index = piece_or_t.get("index", -1) + 1 if isinstance(piece_or_t, dict) else bisect_right(self.starts, float(piece_or_t))
        return self._piece(index, self.sources[index]) if 0 <= index < len(self.pieces) else None

    @staticmethod
    def from_source(source, piece):
        return piece["seq_ini"] + (float(source) - piece["source_ini"])

    def to_program(self, source):
        """Position of a second of Fuente. What was cut is at its union."""
        index = bisect_right(self.sources, source) - 1
        if index < 0:
            return 0.0
        piece = self.pieces[index]
        return piece["seq_ini"] + min(source, piece["source_fin"]) - piece["source_ini"]

    def second(self, t, *, end=False):
        """Second of Fuente of a position. At a union, the one that follows, or the previous one with `end`."""
        if not self.pieces:
            return 0.0
        find = bisect_left if end else bisect_right
        piece = self.pieces[max(0, find(self.starts, t) - 1)]
        return min(piece["source_fin"], piece["source_ini"] + max(0.0, t - piece["seq_ini"]))


def _framed(view, t, length, now, extent, move):
    """The same zoom on another clock, with the playhead at the same place of the screen."""
    start, span = view
    if span >= length - 1e-6:
        return [0.0, extent]
    if not start <= t <= start + span:  # The playhead is out of sight, so what stays is what was being looked at.
        t = start + span / 2
        now = move(t)
    return [now - (t - start), span]


# ---- view ----
class ProgramView:
    """The switch **Original | Con cortes** and what the timeline shows with the cuts made."""

    def __init__(self, workspace):
        self.w = workspace
        self.button = None
        self.selected = None  # Index of a union.
        self._document = None  # (cuts of the document, its revision) of the last reading.
        self._cuts, self._map = (), None
        self._track = None, Track([])
        self._rows = {}  # Stretch → its cameras.
        self._back = None  # Where the view came from, to return to the very same second.
        self.room = 0  # Height of the whole timeline in Original.
        self.editor.vista = self

    @property
    def editor(self):
        return self.w.editor

    # ---- programme ----
    @property
    def document(self):
        """The draft under review, with its settings, or the active cuts."""
        review = getattr(getattr(self.w, "codex", None), "review", None)
        proposal = getattr(review, "proposal", None)
        return getattr(self.w, "trims", None) if proposal is None else proposal

    @property
    def cuts(self):
        """What the programme leaves out. The same tuple while it does not change."""
        document = self.document
        rows = document["cuts"] if document else None
        if self._document is None or self._document[0] is not rows or self._document[1] != (document or {}).get("revision"):
            cuts = tuple(trims.enabled_intervals(document))
            self._document = rows, (document or {}).get("revision")
            if cuts != self._cuts:
                self._cuts = cuts
        return self._cuts

    @property
    def map(self):
        """The clock of the current cuts, on screen or not."""
        info, cuts = self.editor.info, self.cuts
        if self._map is None or self._map.info is not info or self._map.cuts is not cuts:
            self._map = ProgramMap(info, self.document, cuts)
            self._map.angle_at, self._map.angle_next = self.camera, self.next_change
            self._track, self._rows = (None, Track([])), {}
        return self._map

    def to_program(self, t):
        """Position in the programme of a second of Fuente. Inside a cut, its union."""
        return self.map.to_program(t)

    def to_source(self, t):
        """Second of Fuente of a position of the programme."""
        return self.map.second(t)

    # ---- cameras ----
    @property
    def track(self):
        """Shots of the director for these cuts, the ones that their XML receives."""
        angles, info = getattr(self.w, "angles", None), self.editor.info
        if angles is None or angles.doc is None or "sequence" not in (info or {}):
            return Track([])
        cuts = self.map.cuts
        key = (id(angles.doc), angles.doc["revision"], id(angles.master or None), cuts, id(info["videos"]),
               info["sequence"]["camera"])
        if self._track[0] != key:
            same = tuple(angles.cuts) == cuts
            self._track = key, angles.track if same else Track(angles.shots(angles.doc, cuts))
            self._rows = {}
        return self._track[1]

    def on_air(self, index):
        """[(start, end, camera)] of a stretch in seconds of Fuente, as its XML leaves them on screen."""
        track = self.track
        if index not in self._rows:
            self._rows[index] = self.map.program.on_air(index, track)
        return self._rows[index]

    def _index(self, t, clip):
        return max(0, bisect_right(self.map.sources, t if clip is None else clip[0]) - 1)

    def camera(self, t, clip=None):
        """Camera for the monitor at a time of Fuente. None is the one of the sequence."""
        if not self.track.shots:
            return None
        if self.w.angles.pinned is not None:
            return self.w.angles.pinned
        rows = self.on_air(self._index(t, clip))
        return rows[max(0, bisect_right(rows, (t, float("inf"))) - 1)][2]

    def next_change(self, t, clip=None):
        """Time of Fuente of the next change of camera in the same stretch, or None."""
        if not self.track.shots or self.w.angles.pinned is not None:
            return None
        return next((a for a, *_ in self.on_air(self._index(t, clip)) if a > t), None)

    # ---- switch ----
    def build(self, parent):
        """The switch, with the look of Fuente | Montaje. The caller places it."""
        import customtkinter as ctk

        import keymap
        import toolbar_ui
        from inspector.theme import ACCENT, ACCENT_HOVER, BORDER, SURFACE_RAISED

        self.button = ctk.CTkSegmentedButton(
            parent, values=["Original", "Con cortes"], height=28, font=ctk.CTkFont(size=11), command=self._picked,
            selected_color=ACCENT, selected_hover_color=ACCENT_HOVER, unselected_color=SURFACE_RAISED,
            unselected_hover_color=BORDER)
        self.refresh()
        toolbar_ui.Tooltip(self.button, lambda: "Original: el episodio entero, para editarlo. Con cortes: el programa "
                           "como quedará, con sus cámaras. " + keymap.tooltip_text("view.program"))
        return self.button

    def _picked(self, label):
        self.set(label == "Con cortes")
        self.editor.tl.focus_set()

    def refresh(self):
        if self.button is not None:
            self.button.set("Con cortes" if self.on else "Original")

    @property
    def on(self):
        return isinstance(self.editor.mapa_tiempo, ProgramMap)

    def toggle(self):
        self.set(not self.on)

    def set(self, on, *, at=None):
        """Show the programme with or without its cuts, on the same instant. `at` is another second of Fuente."""
        ed, on = self.editor, bool(on)
        if on == self.on or not ed.info:
            self.refresh()
            if on and not ed.info:
                ed.status("Importa medios para ver el episodio con cortes.")
            return
        if on:
            if not self.map.pieces:
                self.refresh()
                ed.status("Los cortes activos quitan todo el episodio.")
                return
            if self.w.montage.mode == "montage":
                self.w.set_mode("source")
            # The timeline keeps its height, with the spare below the tracks, so that the window does
            # not have to be laid out again. That was most of the time of the switch.
            self.room = ed._alto_total()
        self._install(self.map if on else None, at)
        self.refresh()
        if on:
            missing = ed.info["duracion"] - self.map.extent
            ed.status(f"Con cortes · {len(self.map.joints)} uniones · {clock(missing)} menos · Doble clic en una "
                      "unión para verla en Original" if self.map.joints else "Con cortes · Todavía no hay ningún corte activo")
        else:
            ed.status("Original")

    def reset(self):
        """Another medium is loading, and the editor already left the view."""
        self._map = self._back = self.selected = self._document = None
        self.refresh()

    def changed(self):
        """The cuts, the draft, its settings, the voices or the cameras changed."""
        self._document = None  # A document edited in place keeps its identity.
        if not self.on:
            return
        ed, new = self.editor, self.map
        if not new.pieces:
            self.set(False)
            ed.status("Los cortes activos quitan todo el episodio.")
        elif new is ed.mapa_tiempo:
            ed.angles_changed()
            ed.refrescar_layout()
        else:
            self._install(new)

    def _source(self):
        """(instant, view or None, repeated range) of the editor in Fuente."""
        ed, old = self.editor, self.editor.mapa_tiempo
        if old is None:
            return ed.t_play, list(ed.view), ed.loop
        t, loop, view = old.second(ed.t_play), None, None
        if ed.loop:
            loop = old.second(ed.loop[0]), old.second(ed.loop[1], end=True)
        if self._back:  # What was not touched returns to exactly what it was, even inside a cut.
            source, line = self._back
            t = source[0] if ed.t_play == line[0] else t
            view = source[1] if list(ed.view) == line[1] else None
            loop = source[2] if ed.loop == line[2] else loop
        return t, view, loop

    def loop(self):
        """The repeated range in seconds of Fuente, the same in both views, or None."""
        return self._source()[2]

    def _install(self, new, at=None):
        """Change the clock of the timeline without losing the instant, the zoom or the playback."""
        ed, old = self.editor, self.editor.mapa_tiempo
        playing = ed._playback_activo() and not ed._reverse
        source = t, view, loop = self._source()
        if at is not None:
            source = t, view, loop = at, view, loop
        length, before = ed._dur(), (ed.t_play, list(ed.view))
        if ed._playback_activo():
            ed._stop_preview()
            ed.btn_play.configure(text="▶")
        if new is not None:
            now, extent = new.to_program(t), new.extent
            loop = loop and (new.to_program(loop[0]), new.to_program(loop[1]))
            view = None
        else:
            now, extent = t, float(ed.info["duracion"])
        if view is None:
            def move(line):
                second = line if old is None else old.second(line)
                return second if new is None else new.to_program(second)
            view = _framed(before[1], before[0], length, now, extent, move)
        ed.mapa_tiempo, ed._piece = new, None
        ed.nav.previous.pop(True, None)  # A view of the other clock.
        ed.view, ed.t_play = view, now
        ed.loop = tuple(loop) if loop and loop[1] - loop[0] >= 0.05 else None
        ed._clamp_view()
        view, self.selected = list(ed.view), None
        layers = getattr(self.w, "layers", None)
        if layers is not None:
            layers.leave()
        if playing:
            ed._play(reiniciar=True, desde=now)
        else:
            ed._set_playhead(now)
            ed.view = view  # Near an edge the playhead turns the page, and here nobody moved.
        ed.refrescar_layout()
        self._back = (source, (ed.t_play, list(ed.view), ed.loop)) if new is not None else None

    def captured(self):
        """What the project saves of the editor, always in Fuente. Empty outside this view."""
        if not self.on:
            return {}
        t, view, loop = self._source()
        ed = self.editor
        if view is None:
            view = _framed(list(ed.view), ed.t_play, ed._dur(), t, float(ed.info["duracion"]), ed.mapa_tiempo.second)
        return {"position": t, "view": view, "loop": list(loop) if loop else None, "program": True}

    # ---- unions ----
    def joint(self, x, g):
        """Index of the union under a pixel, or None."""
        joints, ed = self.map.joints, self.editor
        near = bisect_left(joints, (ed._x2t(x, g),))
        found = [(abs(x - ed._t2x(joints[i][0], g)), i) for i in (near - 1, near) if 0 <= i < len(joints)]
        best = min(found, default=None)
        return best[1] if best and best[0] <= GRAB else None

    def select(self, index):
        self.selected = index
        if index is not None:
            at, a, b = self.map.joints[index]
            rows = [c for c in self.document["cuts"] if c["enabled"] and c["t_ini"] < b and c["t_fin"] > a]
            reason = next((c["reason"] for c in rows if c.get("reason")), "")
            self.editor.status(
                f"Unión en {clock(at)} · Quita {b - a:.1f} s, de {clock(a)} a {clock(b)}"
                + (f" · {len(rows)} cortes" if len(rows) > 1 else "") + (f" · {reason}" if reason else "")
                + "\nMayús + Espacio la reproduce · Doble clic para verla en Original")
        self.editor._dibujar_timeline()

    def reveal(self, index):
        """Return to Original at a cut, with all of it in sight."""
        _, a, b = self.map.joints[index]
        self.set(False, at=a)
        ed = self.editor
        if not (ed.view[0] <= a and b <= sum(ed.view)):
            span = max(ed.view[1], (b - a) * 1.5)
            ed.view = [(a + b - span) / 2, span]
            ed._clamp_view()
            ed._dibujar_timeline()
        ed.status(f"Original · Corte de {clock(a)} a {clock(b)}")

    def _jump(self, step):
        ed = self.editor
        places = [at for at, *_ in self.map.joints]
        i = bisect_right(places, ed.t_play + 1e-6) if step > 0 else bisect_left(places, ed.t_play - 1e-6) - 1
        if 0 <= i < len(places):
            ed._mover_playhead(places[i])
        else:
            ed.status("No hay más uniones en esa dirección.")

    # ---- commands of the editor ----
    def allows(self, action):
        """Watching and moving around make sense here. Editing happens in Original."""
        return action in ("edit.undo", "edit.redo", "edit.deselect", "tools.hand", "tools.select") or (
            action.startswith(("transport.", "nav.", "view.", "loop.", "project.")) and action != "view.skip_trims")

    def action(self, action, event=None):
        """True if the command was for this view, which is asked before anyone else."""
        ed = self.editor
        if action == "view.program":
            self.toggle()
            return True
        if not self.on:
            return False
        if action in ("nav.prev_edge", "nav.prev_silence", "nav.next_edge", "nav.next_silence"):
            self._jump(-1 if "prev" in action else 1)
        elif action == "edit.deselect":
            self.select(None)
        elif action in ("nav.sel_start", "nav.sel_end", "view.zoom_sel", "transport.play_from_item"):
            if self.selected is None:
                ed.status("Haz clic en una unión del programa para seleccionarla.")
                return True
            at = self.map.joints[self.selected][0]
            if action == "view.zoom_sel":
                ed.zoom_a(at - 2 * LISTEN, at + 2 * LISTEN)
            elif action.startswith("nav."):
                ed._mover_playhead(at)
            else:
                ed._play(reiniciar=True, desde=max(0.0, at - LISTEN))
        elif self.allows(action):
            return False
        else:
            ed.status("Vuelve a Original para editar.")
        return True

    def menu(self, event, menu):
        g, lane = self.editor._tl_geo(), self.editor._carril_en(event.y)
        index = self.joint(event.x, g) if g and lane and lane[0]["nombre"] == LANE else None
        if index is not None:
            self.select(index)
            menu.add_command(label="Escuchar esta unión", command=lambda: self.action("transport.play_from_item"))
            menu.add_command(label="Ver este corte en Original", command=lambda: self.reveal(index))
        menu.add_command(label="Volver a Original", command=lambda: self.set(False))
        return True

    def hover(self, event):
        g, lane = self.editor._tl_geo(), self.editor._carril_en(event.y)
        over = g and lane and lane[0]["nombre"] == LANE and self.joint(event.x, g) is not None
        self.w.layers._set_cursor("hand2" if over else "arrow")

    def gesture(self, phase, event, g, y):
        """A click points at a union and two return to its cut. The rest moves the playhead."""
        if phase not in ("press", "doble"):
            return False
        index = self.joint(event.x, g)
        if index is None:
            if phase == "press" and self.selected is not None:
                self.select(None)
            return False
        if phase == "doble":
            self.reveal(index)
        else:
            self.select(index)
            self.editor._mover_playhead(self.map.joints[index][0])
        return True

    # ---- lanes ----
    def lanes(self):
        if not self.on:
            return []
        rows = [{"nombre": LANE, "title": "PROGRAMA", "swatch": JOIN, "dibujar": self.draw, "gesto": self.gesture}]
        if self.track.shots:
            from angles_lane import SWATCH

            rows.append({"nombre": "program:shots", "title": "PLANOS", "swatch": SWATCH, "dibujar": self.draw_shots})
        voices = getattr(self.w, "voices", None)
        if voices is not None and voices.review:
            for tid, lane in voices.review.lanes.items():
                rows.append({"nombre": "program:voice:" + tid,
                             "title": f"Voz {tid} · {voices.master['tracks'][tid]['label']}",
                             "swatch": voices.colors.get(lane.rows[0]["voice"], "#54667c") if lane.rows else "#54667c",
                             "dibujar": lambda c, g, y, t=tid: self.draw_voice(t, c, g, y)})
        return [dict(row, alto=HEIGHT) for row in rows]

    def _visible(self):
        """Indices of the stretches on screen."""
        start, span = self.editor.view
        starts = self.map.starts
        return range(max(0, bisect_right(starts, start) - 1), bisect_left(starts, start + span))

    def _runs(self, g, rows):
        """[(x, end, value)] of `rows` in positions of the programme, never more than there are pixels."""
        ed, edge, right = self.editor, g[0], sum(g)
        for a, b, value in rows:
            x, stop = max(edge, ed._t2x(a, g)), ed._t2x(b, g)
            if stop > edge and x < right:
                edge = min(right, max(x + 1, stop))
                yield x, edge, value

    @staticmethod
    def _label(canvas, x, stop, y, text, fill):
        room = int((stop - x - 10) / 7)
        if room >= 4:
            canvas.create_text(x + 6, y + HEIGHT / 2, anchor="w", font=FONT, fill=fill,
                               text=text if len(text) <= room else text[:room - 1] + "…", tags="program-label")

    def draw(self, canvas, g, y):
        ed, data = self.editor, self.map
        left, right = g[0], sum(g)
        canvas.create_rectangle(left, y, right, y + HEIGHT, fill=BG, outline=LINE)
        rows = ((data.starts[i], data.pieces[i]["seq_fin"], i) for i in self._visible())
        for x, stop, i in self._runs(g, rows):
            canvas.create_rectangle(x, y + 4, stop, y + HEIGHT - 4, fill=KEPT[i % 2], outline="", tags="program-kept")
            self._label(canvas, x, stop, y, clock(data.sources[i]), "#e4f3ed")
        first, last = (bisect_left(data.joints, (t,)) for t in (ed.view[0], sum(ed.view) + 1e-6))
        before = left - APART
        for i in range(first, last):
            x = min(right - 1, ed._t2x(data.joints[i][0], g))
            if x - before >= APART:
                canvas.create_line(x, y + 1, x, y + HEIGHT - 1, fill=JOIN, width=2, tags="program-joint")
                before = x
        if self.selected is not None and first <= self.selected < last:
            x = ed._t2x(data.joints[self.selected][0], g)
            canvas.create_rectangle(x - 4, y + 1, x + 4, y + HEIGHT - 1, outline="#ffffff", width=2, tags="program-selected")

    def draw_shots(self, canvas, g, y):
        """The camera on air. A union between two stretches of the same camera is not a change."""
        from angles_control import color
        from angles_lane import INK

        canvas.create_rectangle(g[0], y, sum(g), y + HEIGHT, fill=BG, outline=LINE)
        rows, pieces = [], self.map.pieces
        for i in self._visible():
            at = pieces[i]["seq_ini"] - pieces[i]["source_ini"]
            for a, b, camera in self.on_air(i):
                if rows and rows[-1][2] == camera:
                    rows[-1] = rows[-1][0], at + b, camera
                else:
                    rows.append((at + a, at + b, camera))
        names = {}
        for x, stop, camera in self._runs(g, rows):
            if camera not in names:
                names[camera] = f"V{camera + 1} · {self.w.angles.lane.name(camera)}"
            canvas.create_rectangle(x, y + 3, stop, y + HEIGHT - 5, fill=color(camera), outline="", tags="program-shot")
            if stop - x >= 4 and x > g[0]:
                canvas.create_line(x, y + 3, x, y + HEIGHT - 5, fill=BG)
            room = int((stop - x - 8) / 7)
            if room >= 2:
                canvas.create_text(x + 6, y + HEIGHT / 2 - 1, anchor="w", font=FONT, fill=INK, tags="program-label",
                                   text=names[camera] if len(names[camera]) <= room else f"V{camera + 1}")

    def draw_voice(self, tid, canvas, g, y):
        """The turns of a voice track, without what the cuts take away."""
        from voice_review import REJECT

        canvas.create_rectangle(g[0], y, sum(g), y + HEIGHT, fill="#151c24", outline="#2a3440")
        voices, rows, pieces = self.w.voices, [], self.map.pieces
        lane = voices.review.lanes[tid]
        for i in self._visible():
            piece = pieces[i]
            a, b, at = piece["source_ini"], piece["source_fin"], piece["seq_ini"] - piece["source_ini"]
            rows += [(at + max(a, row["t_ini"]), at + min(b, row["t_fin"]), row) for row in lane.visible(a, b)]
        for x, stop, row in self._runs(g, rows):
            who = row["voice"]
            canvas.create_rectangle(x, y + 3, stop, y + HEIGHT - 3, fill=voices.colors.get(who, "#525b6a"),
                                    outline="#121a22", tags="program-voice")
            if who == REJECT:
                canvas.create_line(x, y + HEIGHT / 2, stop, y + HEIGHT / 2, fill="#ff8490")
            self._label(canvas, x, stop, y, voices.review.labels.get(who, who) + " · " + row["text"], "#f3fbff")
