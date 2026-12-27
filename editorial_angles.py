"""Which camera shows each voice.

The document keeps decisions only: the voices in frame for each camera, the pace and the
corrections made by hand. Shots are always derived from them, so a new cut or a corrected
voice never leaves a stale camera change behind. Every time is in Fuente seconds."""

from __future__ import annotations

import copy
import time
from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple

from editorial_io import atomic_write_json, finite_time, read_json
from editorial_trims import identity, kept_segments, same_identity

SCHEMA = "editorial-angles/1"
FILE = "angles.json"
PACES = ("calm", "balanced", "lively")
MIN_FIX = 0.2  # s. Shortest correction by hand.
EDGE = 0.6  # s. A shorter piece of a shot at the end of a clip of Montaje is a flash.
WORD_MAX = 1.2  # s. The aligner sometimes stretches a word over the pause that follows it.
JOIN = 0.35  # s. Gap between two words of the same phrase.
PHRASES = 40  # The longest ones of each voice are enough to recognise it.


class Shot(NamedTuple):
    t_ini: float
    t_fin: float
    camera: int
    reason: str  # voice, together, exchange, quiet, variety, manual, picture or hold


def new_document(fingerprint, duration, cameras):
    return {"schema": SCHEMA, "media": identity(fingerprint), "duration": round(float(duration), 3),
            "revision": 0, "updated_at": None, "active": True, "pace": "balanced", "variety": True,
            "cameras": [[] for _ in range(cameras)], "fixes": []}


def validate_document(document, *, fingerprint=None, duration=None):
    try:
        return _validated(document, fingerprint, duration)
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("El archivo de cámaras no es válido.") from error


def _validated(document, fingerprint, duration):
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ValueError("El archivo de cámaras no es válido.")
    doc = copy.deepcopy(document)
    if fingerprint is not None and not same_identity(doc.get("media"), fingerprint):
        raise ValueError("Las cámaras pertenecen a otra secuencia.")
    length = finite_time(doc.get("duration"), name="duration")
    if duration is not None and abs(length - float(duration)) > 0.05:
        raise ValueError("Las cámaras se eligieron con otra duración.")
    if type(doc.get("revision")) is not int:
        raise ValueError("La revisión de las cámaras no es válida.")
    if type(doc.get("active")) is not bool or type(doc.get("variety")) is not bool:
        raise ValueError("Opciones de cámaras inválidas.")
    if doc.get("pace") not in PACES:
        raise ValueError("Ritmo de cámaras desconocido.")
    cameras = doc.get("cameras")
    if not isinstance(cameras, list) or any(
            not isinstance(voices, list) or not all(isinstance(v, str) and v for v in voices) for voices in cameras):
        raise ValueError("Asignación de cámaras inválida.")
    doc["cameras"] = [list(dict.fromkeys(voices)) for voices in cameras]
    end, fixes = 0.0, []
    for fix in sorted(doc.get("fixes") or [], key=lambda f: finite_time(f["t_ini"], name="t_ini")):
        a, b = round(finite_time(fix["t_ini"], name="t_ini"), 3), round(finite_time(fix["t_fin"], name="t_fin"), 3)
        if type(fix.get("camera")) is not int or not 0 <= fix["camera"] < len(cameras):
            raise ValueError("Una corrección usa una cámara ausente.")
        if a < end or b <= a or b > length + 0.05:
            raise ValueError("Las correcciones de cámara se solapan o salen del episodio.")
        end = b
        if fixes and fixes[-1]["camera"] == fix["camera"] and a - fixes[-1]["t_fin"] < 0.001:
            fixes[-1]["t_fin"] = b
        else:
            fixes.append({"t_ini": a, "t_fin": b, "camera": fix["camera"]})
    doc["fixes"] = fixes
    doc["people"] = {voice: {"source": who["source"], "at": [[float(a), float(b)] for a, b in who["at"]]}
                     for voice, who in (doc.get("people") or {}).items()}
    return doc


def load_document(path, *, fingerprint=None, duration=None):
    path = Path(path)
    if not path.is_file():
        return None
    return validate_document(read_json(path), fingerprint=fingerprint, duration=duration)


def save_document(path, document):
    """Validate, raise the revision in place and write atomically."""
    clean = validate_document(document)
    clean.update(revision=int(document.get("revision") or 0) + 1, updated_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    atomic_write_json(path, clean)
    document.clear()
    document.update(clean)
    return Path(path)


# ---- voices ----
def voices(master):
    """[{id, label, track, microphone}] in track order. A microphone shared by several people gives one each.

    A word corrected by hand may name the person of another microphone, who is still one person."""
    rows = {}
    known = master.get("speakers") or {}
    tracks = master.get("tracks") or {}
    for tid, track in tracks.items():
        ids = dict.fromkeys(w.get("speaker_id") for w in track.get("words", ()) if w.get("speaker_id"))
        if not ids and track.get("words") and not track.get("diarization"):
            ids = [tid]
        for sid in ids:
            person = known.get(sid) or track.get("speakers", {}).get(sid) or {}
            home = person.get("track_id") if person.get("track_id") in tracks else tid
            rows.setdefault(sid, {"id": sid, "label": person.get("label") or track["label"], "track": home,
                                  "microphone": tracks[home]["label"]})
    order = list(tracks)
    return sorted(rows.values(), key=lambda row: order.index(row["track"]))


def speech(master):
    """{voice id: [(start, end)]} with the phrases of each voice, without the bleed of other microphones."""
    from editorial_master import excluded_words

    excluded = excluded_words(master) if master.get("conversation") else set()
    result = {row["id"]: [] for row in voices(master)}
    for tid, track in (master.get("tracks") or {}).items():
        for word in track.get("words", ()):
            runs = result.get(word.get("speaker_id") or tid)
            if runs is None or word["word_id"] in excluded or not word["text"].strip():
                continue
            runs.append((float(word["t_ini"]), min(float(word["t_fin"]), float(word["t_ini"]) + WORD_MAX)))
    return {voice: _join(runs) for voice, runs in result.items()}


def _join(runs):
    merged = []
    for a, b in sorted(runs):
        if merged and a - merged[-1][1] <= JOIN:
            merged[-1][1] = max(merged[-1][1], b)
        elif b > a:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


# ---- the same people in another transcript ----
def _sources(rows, info, master):
    """{voice: [file, channel]} of the microphone where each one speaks."""
    result = {}
    for row in rows:
        index = master["tracks"][row["track"]].get("stream_index")
        track = info["pistas"][index] if index is not None and index < len(info["pistas"]) else {}
        mark = track.get("source_fp")
        result[row["id"]] = [identity(mark), track.get("source_index")] if mark else None
    return result


def remember(document, info, master, transcript):
    """Note, in place, the microphone of each voice and when it speaks.

    The ids of the voices depend on the order of the tracks, on the diarization and on the names given
    by hand. This is what finds the same person again when they change."""
    rows, runs = voices(master), speech(master)
    sources = _sources(rows, info, master)
    document["transcript"] = transcript
    document["people"] = {row["id"]: {
        "source": sources[row["id"]],
        "at": sorted(sorted(runs[row["id"]], key=lambda r: r[0] - r[1])[:PHRASES])} for row in rows}


def follow(document, info, master, transcript):
    """The same decisions with the ids that each person has in this transcript."""
    rows, people = voices(master), document.get("people") or {}
    if not rows or not people:
        return document
    # In the same transcript an id only disappears when all its phrases are given to someone else.
    same = document.get("transcript") == transcript
    ids, runs, sources = {row["id"] for row in rows}, speech(master), _sources(rows, info, master)
    now = {}
    for voice, who in people.items():
        if same and voice in ids:
            continue
        here = [i for i in sources if sources[i] == who["source"]] or (list(sources) if same else [])
        shared = {i: _overlap(who["at"], runs[i]) for i in here}
        best = max(shared, key=shared.get, default=None)
        if len(here) != 1 and not shared.get(best):
            best = None
        now[voice] = best
    cameras = [list(dict.fromkeys(v for v in (now.get(v, v) for v in seen) if v)) for seen in document["cameras"]]
    return document if cameras == document["cameras"] else dict(copy.deepcopy(document), cameras=cameras)


def with_name(document, voice, named):
    """A voice just named stays in its cameras. What was corrected to it by hand keeps the old id, and stays too."""
    cameras = [[*seen, named] if voice in seen else seen for seen in document["cameras"]]
    return dict(copy.deepcopy(document), cameras=cameras)


def _shared(one, two):
    """[(start, end)] in both sorted lists of ranges."""
    result, i, j = [], 0, 0
    while i < len(one) and j < len(two):
        a, b = max(one[i][0], two[j][0]), min(one[i][1], two[j][1])
        if b > a:
            result.append((a, b))
        if one[i][1] < two[j][1]:
            i += 1
        else:
            j += 1
    return result


def _overlap(one, two):
    return sum(b - a for a, b in _shared(one, two))


def _recording(camera):
    """[(start, end)] of Fuente where a camera has picture."""
    import media_sequence as seq

    return [(a, b) for _, a, b in seq.spans(camera["parts"])]


def recorded(camera, start, end):
    """Whether a camera has enough picture there to be chosen by hand. A shorter stretch needs all of it."""
    return _overlap([(start, end)], _recording(camera)) >= min(MIN_FIX, end - start) - 1e-6


# ---- decisions ----
def with_voice(document, camera, voice, on):
    """Add or remove one voice from a camera."""
    doc = copy.deepcopy(document)
    row = [v for v in doc["cameras"][camera] if v != voice]
    doc["cameras"][camera] = row + [voice] if on else row
    return doc


def with_fix(document, start, end, camera):
    """Force a camera between two times. None gives the stretch back to the automatic director."""
    doc = copy.deepcopy(document)
    a, b = round(max(0.0, min(start, end)), 3), round(min(doc["duration"], max(start, end)), 3)
    if b - a < MIN_FIX:
        raise ValueError("El tramo es demasiado corto para cambiar de cámara.")
    fixes = []
    for fix in doc["fixes"]:
        if fix["t_ini"] < a:
            fixes.append(dict(fix, t_fin=min(fix["t_fin"], a)))
        if fix["t_fin"] > b:
            fixes.append(dict(fix, t_ini=max(fix["t_ini"], b)))
    if camera is not None:
        fixes.append({"t_ini": a, "t_fin": b, "camera": camera})
    # What is left of a correction must still be long enough to be seen.
    doc["fixes"] = [f for f in fixes if f["t_fin"] - f["t_ini"] >= MIN_FIX]
    return validate_document(doc)


def suggest(rows, cameras):
    """First assignment: one camera per voice in order, and everyone in any extra camera.

    With more people than cameras, the last camera takes those that are left."""
    ids = [row["id"] for row in rows]
    return [ids[i:] if i == cameras - 1 and i < len(ids) else [ids[i]] if i < len(ids) else list(ids)
            for i in range(cameras)]


def ready(document, rows, pictures):
    """Whether there is anything to choose between."""
    ids = {row["id"] for row in rows}
    return pictures > 1 and (sum(bool(ids & set(v)) for v in document["cameras"][:pictures]) > 1
                             or bool(document["fixes"]))


def problems(document, rows, pictures):
    """What stops the assignment from working, in plain words. Empty when it is ready."""
    ids = [row["id"] for row in rows]
    used = [set(v) & set(ids) for v in document["cameras"][:pictures]]
    if pictures < 2:
        return ["Añade al menos dos cámaras."]
    if not ids:
        return ["Procesa las voces para saber quién habla."]
    if sum(bool(v) for v in used) < 2:
        return ["Conecta al menos dos cámaras."]
    seen = set().union(*used)
    return [f"{row['label']} no sale en ninguna cámara." for row in rows if row["id"] not in seen]


def followed(old, new):
    """Where each camera is now, by its files. Without any of them, the camera is gone."""
    def files(camera):
        return {part["path"] for part in camera.get("parts", [camera])}

    return [[i for i, camera in enumerate(new.get("videos", [])) if files(camera) & files(before)]
            for before in old.get("videos", [])]


def remap(document, old, new):
    """Follow each camera by its files after adding, removing, reordering, joining or separating tracks."""
    import media_sequence as seq

    doc = copy.deepcopy(document)
    pictures, targets = new.get("videos", []), followed(old, new)
    cameras = [[] for _ in pictures]
    for found, seen in zip(targets, doc["cameras"]):
        for i in found:
            cameras[i] = list(dict.fromkeys(cameras[i] + seen))
    end, fixes = round(new["duracion"], 3), []
    for fix in doc["fixes"]:
        found = targets[fix["camera"]] if fix["camera"] < len(targets) else []
        for i in found:
            # Of a camera that is now several, each stretch belongs to the one that was recording.
            spans = [(a, b) for _, a, b in seq.spans(pictures[i]["parts"])] if len(found) > 1 else [(0.0, end)]
            fixes += [{"t_ini": max(a, fix["t_ini"]), "t_fin": min(b, end, fix["t_fin"]), "camera": i}
                      for a, b in spans]
    doc["cameras"] = cameras
    doc["fixes"] = [f for f in fixes if f["t_fin"] - f["t_ini"] >= MIN_FIX]
    doc.update(media=identity(new["sequence_fp"]), duration=end)
    return validate_document(doc)


# ---- shots ----
def shots(document, info, master, cuts=(), *, activity=None, rows=None):
    """The camera of every instant of Fuente: [Shot] without gaps from zero to the end.

    `cuts` are the active trims. The rhythm is measured on what remains after removing them."""
    pictures = info.get("videos") or []
    rows = voices(master) if rows is None else rows
    if not document or not document["active"] or not ready(document, rows, len(pictures)):
        return []
    import angle_director
    import media_sequence as seq

    known = {row["id"] for row in rows}
    seen = [frozenset(v) & known for v in (document["cameras"] + [[]] * len(pictures))[:len(pictures)]]
    length = float(info["duracion"])
    kept = kept_segments(cuts, 0.0, length, min_keep=0) or [(0.0, length)]
    available = [_recording(camera) for camera in pictures]
    # A correction counts where its camera has picture. What a cut leaves of it may be too short to be seen.
    fixes = [(a, b, f["camera"]) for f in document["fixes"] if f["camera"] < len(pictures)
             for a, b in _shared([(f["t_ini"], f["t_fin"])], available[f["camera"]])
             if _overlap([(a, b)], kept) >= MIN_FIX - 1e-6]
    return angle_director.direct(
        speech(master) if activity is None else activity, seen, kept, length,
        pace=document["pace"], variety=document["variety"],
        available=available, fixes=fixes, base=(info.get("sequence") or {}).get("camera", 0))


def unused(montage, length):
    """[(start, end)] of Fuente that no clip of Montaje needs from the director."""
    import editorial_montaje

    used = sorted((p["source_ini"], p["source_fin"]) for p in (editorial_montaje.program(montage) if montage else ())
                  if p.get("camera") is None)
    result, at = [], 0.0
    for a, b in used:
        if a > at:
            result.append((at, a))
        at = max(at, b)
    return result + ([(at, float(length))] if at < length else [])


class Track:
    """Fast lookup of the shot at any time."""

    def __init__(self, rows):
        self.shots = list(rows)
        self.starts = [s.t_ini for s in self.shots]

    def index(self, t):
        if not self.shots or t is None:
            return None
        return min(len(self.shots) - 1, max(0, bisect_right(self.starts, t) - 1))

    def at(self, t):
        i = self.index(t)
        return None if i is None else self.shots[i]

    def between(self, a, b):
        first = self.index(a)
        if first is None:
            return []
        return self.shots[first:max(first + 1, bisect_right(self.starts, b))]


def split(rows, start, end, *, shortest=0.0):
    """[(start, end, camera)] of a kept stretch of Fuente. Without shots, the camera is None.

    The shots do not know where the clips of Montaje begin and end. With `shortest`, what is left of
    a shot at either end is given to the one beside it, unless it was chosen by hand."""
    if not rows:
        return [(start, end, None)]
    pieces, fixed = [], []
    for shot in Track(rows).between(start, end):
        a, b = max(start, shot.t_ini), min(end, shot.t_fin)
        if b <= a:
            continue
        manual = shot.reason == "manual"
        if pieces and pieces[-1][2] == shot.camera:
            pieces[-1] = (pieces[-1][0], b, shot.camera)
            fixed[-1] = fixed[-1] or manual
        else:
            pieces.append((a, b, shot.camera))
            fixed.append(manual)
    if not pieces:
        return [(start, end, None)]
    for i in (0, -1):
        if len(pieces) > 1 and not fixed[i] and pieces[i][1] - pieces[i][0] < shortest:
            del pieces[i], fixed[i]
    # The stretch is covered exactly, whatever the rounding of the shots.
    pieces[0] = (start, *pieces[0][1:])
    pieces[-1] = (pieces[-1][0], end, pieces[-1][2])
    return pieces


def summary(rows, cuts=(), cameras=0):
    """Totals of the resulting program, for the interface."""
    length = rows[-1].t_fin if rows else 0.0
    pieces = [p for a, b in (kept_segments(cuts, 0.0, length, min_keep=0) if rows else ()) for p in split(rows, a, b)]
    runs = []
    for a, b, camera in pieces:
        if runs and runs[-1][1] == camera:
            runs[-1][0] += b - a
        else:
            runs.append([b - a, camera])
    lengths = sorted(r[0] for r in runs)
    total = sum(lengths)
    share = [sum(r[0] for r in runs if r[1] == i) / total if total else 0.0 for i in range(cameras)]
    return {"changes": max(0, len(runs) - 1), "typical": lengths[len(lengths) // 2] if lengths else 0.0,
            "seconds": total, "share": share}
