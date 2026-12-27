"""Workspace side of the camera director: one document, one derived track of shots."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import editorial_angles as angles
from editorial_io import keep_aside

COLORS = ("#4d8fe0", "#e08a4d", "#57b884", "#b27be0", "#d9b64a", "#4dbac4", "#e06b8b", "#8b98a8")
PACES = {"calm": "Tranquilo", "balanced": "Normal", "lively": "Ágil"}


def color(camera):
    return COLORS[camera % len(COLORS)]


class Angles:
    def __init__(self, workspace):
        from angles_lane import AnglesLane

        self.w = workspace
        self.doc = self.path = self.window = None
        self.damaged = False  # The saved file could not be read. It is kept aside before another takes its place.
        self.pinned = None  # Camera picked by hand to look at. None while the monitor shows the shots.
        self._key = self._voice_key = None
        self._track, self._voices, self._activity = angles.Track([]), [], {}
        self._clip = None, None, None  # (track, range, its shots)
        self._unused = None, None, []  # (montage, revision, what its clips leave out)
        self.lane = AnglesLane(self)
        workspace.editor.angle_at = self.camera
        workspace.editor.angle_next = self.next_change

    # ---- document ----
    def reset(self):
        self.close()
        self.lane.reset()
        self.pinned, self.damaged = None, False
        self.doc = self.path = self._key = self._voice_key = None
        self._track, self._voices, self._activity = angles.Track([]), [], {}

    def load(self, root, info):
        """Read the decisions of this session. The caller reports a damaged file."""
        self.path = Path(root) / "views" / angles.FILE
        self.doc = self._key = None
        self.damaged = True
        self.doc = angles.load_document(self.path, fingerprint=info["sequence_fp"], duration=info["duracion"])
        self.damaged = False

    def restore(self, snapshot):
        """Undo and redo leave exactly what there was. None means there were no decisions."""
        if snapshot is None:
            if self.path:
                self.path.unlink(missing_ok=True)
            self.doc = self._key = None
        else:
            self._write(copy.deepcopy(snapshot))

    def save(self, document):
        if self.path is None:
            raise ValueError("Abre o crea un proyecto antes de elegir cámaras.")
        if self.voices:
            angles.remember(document, self.w.info, self.master, self.w.layers.store.source_digest)
        self._write(document)

    def _write(self, document):
        kept = keep_aside(self.path) if self.damaged else ""
        angles.save_document(self.path, document)
        self.doc, self._key, self.damaged = document, None, False
        if kept:
            text = f"No se pudieron leer las cámaras guardadas. Ese archivo se conserva aparte · {kept}"
            self.w._append_log(text)
            self._tell(text)

    def _tell(self, text):
        """After the message of what is being done, which would cover it."""
        self.w.f.after(1, self.w.editor.status, text)

    def follow_voices(self, *, save=False, named=None):
        """Another transcript, or a corrected voice, may have changed the ids of the same people.

        `named` is the voice that has just been given a name, with its old id and the new one."""
        if self.damaged and not save:
            self._tell("No se pudieron leer las cámaras guardadas. Si eliges otras, ese archivo se conserva aparte.")
        if self.doc is None or not self.voices:
            return
        document = angles.with_name(self.doc, *named) if named else self.doc
        document = angles.follow(document, self.w.info, self.master, self.w.layers.store.source_digest)
        if document["cameras"] == self.doc["cameras"]:
            return
        if save:
            self.save(document)
        else:
            # The notes go with the new ids. With the old ones, the next follow would translate them again.
            angles.remember(document, self.w.info, self.master, self.w.layers.store.source_digest)
            self.doc, self._key = document, None

    def change(self, label, document):
        """Every edit of the user goes through here: it is saved, undoable and visible at once."""
        self.w.layers.transact("cámaras: " + label, ["angles"], lambda: self.save(document))
        self.refresh()

    # ---- what the user has ----
    @property
    def cameras(self):
        return (self.w.info or {}).get("videos") or []

    @property
    def master(self):
        return self.w.voices.master if self.w.layers.store else {}

    @property
    def voices(self):
        self._read_voices()
        return self._voices

    @property
    def activity(self):
        """{voice: [(start, end)]} of what each person says in Fuente."""
        self._read_voices()
        return self._activity

    def _read_voices(self):
        master = self.master
        # A corrected voice replaces the whole projection, so its identity is enough.
        if self._voice_key is not master:
            self._voice_key = master
            self._voices, self._activity = angles.voices(master), angles.speech(master)

    @property
    def available(self):
        return bool(self.w.info and self.w.info.get("sequence") and len(self.cameras) > 1
                    and (self.voices or self.doc is not None))

    @property
    def active(self):
        return bool(self.track.shots)

    def ensure(self):
        """The current decisions, or a first proposal that is not saved yet."""
        count = len(self.cameras)
        if self.doc is None:
            doc = angles.new_document(self.w.info["sequence_fp"], self.w.info["duracion"], count)
            doc["cameras"] = angles.suggest(self.voices, count)
            return doc
        doc = copy.deepcopy(self.doc)
        doc["cameras"] += [[] for _ in range(count - len(doc["cameras"]))]
        return doc

    # ---- shots ----
    @property
    def program(self):
        """The view with the cuts made. It is missing only while the window is being built."""
        return getattr(self.w, "program", None)

    @property
    def cuts(self):
        """What the program on screen leaves out: the cuts under review or, in Montaje, all that no clip uses."""
        if self.w.montage.mode == "montage":
            return self.unused(self.w.montage.doc)
        return self.program.cuts if self.program else self.w._skip_intervals

    def unused(self, montage):
        key = montage, (montage or {}).get("revision")
        if self._unused[0] is not montage or self._unused[1] != key[1]:
            self._unused = *key, angles.unused(montage, self.w.info["duracion"])
        return self._unused[2]

    @property
    def track(self):
        """Shots of the program on screen. Empty while the director is off."""
        info = self.w.info
        if self.doc is None or not info or "sequence" not in info:
            return angles.Track([])
        self._read_voices()
        key = (id(self.doc), self.doc["revision"], id(self._voice_key), tuple(self.cuts), id(info["videos"]),
               info["sequence"]["camera"])
        if key != self._key:
            self._track = angles.Track(self.shots(self.doc))
            self._key = key
        return self._track

    def shots(self, document, cuts=None):
        """Shots for any decisions, saved or not, and for any program."""
        return angles.shots(document, self.w.info, self.master, self.cuts if cuts is None else cuts,
                            activity=self.activity, rows=self.voices)

    def _on_screen(self, clip):
        """Shots that the monitor follows. A clip of Montaje has its own, as in the exports."""
        track = self.track
        if clip is None or not track.shots:
            return track
        if self._clip[0] is not track or self._clip[1] != clip:
            pieces = angles.split(track.shots, *clip, shortest=angles.EDGE)
            self._clip = track, clip, angles.Track([angles.Shot(*piece, "") for piece in pieces])
        return self._clip[2]

    def camera(self, t, clip=None):
        """Camera for the monitor at a time of Fuente. None is the one of the sequence."""
        if self.pinned is not None:
            return self.pinned if self.active else None
        shot = self._on_screen(clip).at(t)
        return None if shot is None else shot.camera

    def next_change(self, t, clip=None):
        """Time of Fuente of the next change of camera on the monitor, or None."""
        if not self.follow:
            return None
        track = self._on_screen(clip)
        i = track.index(t)
        return None if i is None or i + 1 >= len(track.shots) else track.starts[i + 1]

    def speaking(self, t):
        """Ids of the voices heard at a time of Fuente."""
        from bisect import bisect_right

        result = []
        for voice, runs in self.activity.items():
            i = bisect_right(runs, (t, float("inf"))) - 1
            if i >= 0 and runs[i][0] <= t < runs[i][1]:
                result.append(voice)
        return result

    def frozen(self, cuts=None):
        """Copy for a background export. `cuts` is what that export leaves out, if it is not what is on screen.

        With a draft under review the screen shows its cuts, so whoever exports the applied ones must pass them."""
        if cuts is None or self.doc is None or "sequence" not in (self.w.info or {}):
            return list(self.track.shots)
        return self.shots(self.doc, cuts)

    @property
    def follow(self):
        return self.pinned is None

    def set_follow(self, on):
        if on != self.follow:
            self.look(None if on else self.w.info["sequence"]["camera"])

    def look(self, camera):
        """Show one camera on the monitor, or the shots with None, without changing what is exported.

        The camera of the sequence stays as it was, because it gives the exports their size and rate."""
        if camera != self.pinned:
            self.pinned = camera
            self.w.editor.angles_changed()
            self.w.editor.refrescar_layout()

    def fix(self, fixes, label):
        """Corrections by hand: [(start, end, camera)], where None gives the stretch back to the director."""
        document = self.ensure()
        for start, end, camera in fixes:
            if camera is not None and not angles.recorded(self.cameras[camera], start, end):
                raise ValueError(f"V{camera + 1} no tiene imagen en ese tramo.")
            document = angles.with_fix(document, start, end, camera)
        self.change(label, document)

    # ---- interface ----
    def open(self):
        w = self.w
        if not self.available:
            w.editor.status("Añade al menos dos cámaras a un episodio con las voces ya procesadas.")
            return
        if self.window:
            self.window.lift()
            return
        from angles_window import AnglesWindow

        self.window = AnglesWindow(self)

    def close(self):
        if self.window:
            window, self.window = self.window, None
            window.destroy()

    def edited(self):
        """The cuts, the draft, the voices or the decisions changed, and with them the shots."""
        review = self.w.codex.review
        review.follow()  # First, because the shots are those of the draft while it is under review.
        if self.program:
            self.program.changed()
        if self.pinned is not None and not self.active:
            self.pinned = None
        self.w.editor.angles_changed()
        if self.window:
            self.window.refresh()
        self.show_button()
        self.w.inspector.export.show_view()
        self.w.review_list.refresh()

    def show_button(self):
        """The toolbar only offers what this project can use."""
        button = self.w.angles_button
        if self.available:
            button.configure(text="Cámaras · auto" if self.active else "Cámaras")
            button.grid(row=0, column=3, rowspan=2, padx=(0, 6))
        else:
            button.grid_remove()

    def refresh(self):
        self.edited()
        self.w.editor.refrescar_layout()

    def on_playhead(self, t):
        """`t` is the position of the editor. In Montaje it is translated to Fuente first."""
        if not self.window:
            return
        source, piece = self.w.editor._src_of(t)
        try:
            self.window.tally(source, (piece or {}).get("camera"))
        except Exception:  # The window only informs. An error in it must not stop the playback.
            self.window._root().report_callback_exception(*sys.exc_info())
            self.close()
