"""Who appears in each camera, from the picture itself.

Whoever is in frame moves more while speaking than while listening. Short stretches with a single
voice are read from each camera at low resolution, and each area of the picture is compared between
voices. The area is chosen with one part of the episode and judged with the others, so chance does not
pass for evidence. Nothing is downloaded and no picture leaves this Mac. Every time is in Fuente seconds."""

from __future__ import annotations

import math
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple

import numpy as np

import editorial_angles as angles
import media_sequence as seq
import medios
from editorial_trims import kept_segments

# ---- what is read ----
BURST, SHORT = 3.0, 1.8  # s. Usual and shortest stretch with a single voice.
QUIET = 0.4  # s. Silence of the others around it.
BREATH = 1.0  # s. Pause that does not end the turn of a voice.
SPOKEN = 0.6  # Part of a stretch that must be speech.
PER_VOICE, PER_CAMERA = 24, 64  # Stretches. With many voices each one gets fewer.
FPS = 8
CELLS, CELL = 16, 20  # Cells along the long side of the picture, and pixels of each one.
READERS = 3  # Files read at once.
BUDGET, READ_LIMIT = 90.0, 20.0  # s. For one camera, and for one stretch.
HARDWARE = ("hevc", "prores")  # The rest decodes faster without the video chip than copying back from it.
# ---- what counts as certain ----
ENOUGH = 10  # Stretches of each voice in each camera.
PARTS = 4  # Parts of the episode that are judged apart.
YES, NO = 0.8, 0.68  # Chance of moving more when speaking than when another speaks. 0.5 is a coin.
SURELY, MAYBE = 3.3, 1.7  # Deviations over a coin. With few stretches they ask for more than YES and NO.
AGREE = 0.65  # The same in a part of the episode. Three must reach it and none may fall under a coin.
GAIN = 0.4  # Doublings of movement. 0.4 is a third more.
EVEN = 0.35  # The weakest person of a wide shot, against the strongest.
MARGIN = 0.15  # Between the last one in frame and the first one out.
NEAR = 0.15  # Of the width. Two people closer than this may be one, who also moves while listening.
GAP = 0.5  # Between two people something moves at most this much. Inside one body it does not stop.
FLOOR = 0.004  # Movement that is only noise, in contrasts of the picture.
STILL = 0.01  # The liveliest cell of a frozen picture, with its noise.
CUT = 0.15  # Half of the picture changing this much is a cut or a shaken camera.


class Response(NamedTuple):
    score: float  # Against the voice that is hardest to tell apart.
    needed: float  # Score that chance does not reach with these stretches.
    ignored: float  # Score that chance reaches now and then.
    parts: tuple
    gain: float
    x: float  # Where in the width, from 0 to 1.
    across: tuple  # Movement of each column of the picture.

    def apart(self, other):
        """Whether the two answers come from two people and not from two areas of the same one."""
        count = len(self.across)
        # The cell that answers best may be the edge of a person. The column beside it has the body.
        a, b = sorted(max(range(max(0, i - 1), min(count, i + 2)), key=self.across.__getitem__)
                      for i in (int(r.x * count) for r in (self, other)))
        return b - a >= NEAR * count and min(self.across[a:b + 1]) <= GAP * min(self.across[a], self.across[b])


# ---- which stretches ----
def _solo(activity, length):
    """{voice: [(start, end)]} where nobody else is heard."""
    result = {}
    for voice, runs in activity.items():
        mine = []
        for a, b in runs:
            if mine and a - mine[-1][1] <= BREATH:
                mine[-1][1] = max(mine[-1][1], b)
            else:
                mine.append([a, b])
        others = [(a - QUIET, b + QUIET) for other, rows in activity.items() if other != voice for a, b in rows]
        result[voice] = angles._shared(mine, kept_segments(others, 0.0, length, min_keep=SHORT))
    return result


def _recording(camera, length):
    """[(part, start, end)] with picture inside the episode, away from the ends of each file."""
    rows = ((part, max(0.0, start + 0.1), min(length, end, part["offset"] + part["duration"]) - 0.3)
            for part, start, end in seq.spans(camera["parts"]))
    return [row for row in rows if row[2] > row[1]]


def _windows(solo, activity, files, count):
    """[(start, end, voice, part)] spread over the recording, mixed so that any first part is balanced."""
    lanes = []
    first, last = files[0][1], files[-1][2]
    for voice, runs in solo.items():
        slots = {}
        for part, start, end in files:
            for a, b in angles._shared(runs, [(start, end)]):
                pieces = max(1, int((b - a) // BURST)) if b - a >= SHORT else 0
                for n in range(pieces):
                    middle, half = a + (b - a) * (n + 0.5) / pieces, min(BURST, (b - a) / pieces) / 2
                    window = middle - half, middle + half
                    if angles._overlap([window], activity[voice]) >= SPOKEN * 2 * half:
                        slot = int((middle - first) / (last - first) * count)
                        slots.setdefault(slot, []).append((*window, voice, part))
        ranked = [(n, window) for rows in slots.values()
                  for n, window in enumerate(sorted(rows, key=lambda w: w[0] - w[1]))]
        lane = [window for _, window in sorted(ranked, key=lambda row: row[0])[:count]]
        random.Random(len(lane)).shuffle(lane)
        lanes.append(lane)
    return [window for row in zip_longest(*lanes) for window in row if window]


def _moments(solo, activity, files, first, count=8):
    """[[time, voice]] where someone speaks alone, to recognise the people of a camera."""
    spans, lanes = [(a, b) for _, a, b in files], []
    for voice in sorted(activity, key=lambda v: v not in first):
        runs = angles._shared(solo[voice], spans) or angles._shared(activity[voice], spans)
        longest = sorted(runs, key=lambda r: r[0] - r[1])[:count]
        lanes.append([[round((a + b) / 2, 3), voice] for a, b in longest])
    return [moment for row in zip_longest(*lanes) for moment in row if moment][:count]


# ---- pictures ----
def _run(command, stop, limit=READ_LIMIT):
    """Output of a command, or nothing if it is stopped or takes too long. It never outlives the call."""
    deadline = time.monotonic() + limit
    process = medios.popen_gestionado(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        while not stop() and time.monotonic() < deadline:
            try:
                return process.communicate(timeout=0.1)[0]
            except subprocess.TimeoutExpired:
                pass
        return b""
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def _frames(part, start, seconds, size, stop, *, color=False, one=False):
    """Pictures of a stretch of a file, [n, height, width] in gray or [n, height, width, 3]."""
    width, height = size
    local, chip = (start - part["offset"]) / part["scale"], (part.get("video") or {}).get("codec") in HARDWARE
    local = max(0.0, local) + medios.previo(part["path"])
    for hardware in (("-hwaccel", "videotoolbox"), ()) if chip and sys.platform == "darwin" else ((),):
        data = _run(["ffmpeg", "-v", "error", "-nostdin", *hardware, *medios.desde(part["path"], local),
                     "-t", f"{seconds / part['scale']:.3f}", "-i", str(part["path"]), "-map", "0:v:0", "-an",
                     *(("-frames:v", "1") if one else ()), "-vf",
                     ("" if one else f"fps={FPS},") + f"scale={width}:{height}:flags=area",
                     "-pix_fmt", "rgb24" if color else "gray", "-f", "rawvideo", "-"], stop)
        frame = width * height * (3 if color else 1)
        if len(data) >= frame:
            shape = (-1, height, width, 3) if color else (-1, height, width)
            return np.frombuffer(data[:len(data) // frame * frame], np.uint8).reshape(shape)
        if stop():
            break
    return np.empty((0, height, width), np.uint8)


def still(camera, t, stop=lambda: False, width=600):
    """One picture of a camera at a time of Fuente, or at the nearest one it recorded. None if there is none."""
    from PIL import Image

    found = seq.locate(camera, t)
    if found is None:
        _, a, b = min(seq.spans(camera["parts"]), key=lambda s: max(s[1] - t, t - s[2]))
        found = seq.locate(camera, min(max(t, a), max(a, b - seq.HOLD)))
    if found is None:
        return None
    part, local = found
    video = part["video"]
    size = width, max(2, round(width * video["display_height"] / max(1, video["display_width"]) / 2) * 2)
    frames = _frames(part, part["offset"] + local * part["scale"], 1.0, size, stop, color=True, one=True)
    return Image.fromarray(frames[0]) if len(frames) else None


# ---- movement ----
def _grid(part):
    """(columns, rows) of cells, almost square, for the shape of the picture."""
    video = part["video"]
    ratio = video["display_height"] / max(1, video["display_width"])
    return (CELLS, max(3, round(CELLS * ratio))) if ratio <= 1 else (max(3, round(CELLS / ratio)), CELLS)


def _movement(frames):
    """How much each cell changes from one picture to the next, or None if they do not tell.

    What changes everywhere at once is not a person: exposure and flicker are fitted out of each pair,
    the bands of a light out of each row, and what half of the picture still changes out of every cell."""
    if len(frames) < 4:
        return None
    count, height, width = frames.shape
    picture = frames.astype(np.float32).reshape(count, -1)
    before, after = picture[:-1], picture[1:]
    weight = np.ones_like(before)
    for _ in range(3):
        total = weight.sum(1, keepdims=True) + 1e-6
        x, y = (weight * before).sum(1, keepdims=True) / total, (weight * after).sum(1, keepdims=True) / total
        slope = (weight * (before - x) * (after - y)).sum(1, keepdims=True) / (
            (weight * (before - x) ** 2).sum(1, keepdims=True) + total)
        change = after - y - slope * (before - x)
        size = np.abs(change)
        weight = (size <= 2.5 * np.median(size, axis=1, keepdims=True) + 0.5).astype(np.float32)
    change = change.reshape(count - 1, height, width)
    change = np.abs(change - np.median(change, axis=2, keepdims=True)) / (before.std(1)[:, None, None] + 8)
    cells = change.reshape(count - 1, height // CELL, CELL, width // CELL, CELL).mean((2, 4))
    everywhere = np.median(cells, axis=(1, 2))
    useful = everywhere < CUT
    if useful.sum() < max(3, len(useful) / 2):
        return None
    return np.median(np.maximum(0, cells - everywhere[:, None, None])[useful], axis=0)


class _Mouths:
    """Mouths that open and close, with the face model that `cara` uses. Only if it is already here."""

    @staticmethod
    def ready():
        import cara

        return cara.available() and cara.MODEL_PATH.is_file() and cara.MODEL_PATH.stat().st_size >= 1_000_000

    def __init__(self, people):
        import cara
        import mediapipe as mp
        from mediapipe.tasks.python import vision

        # `cara` looks for one face, and a wide shot has several.
        self.model = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(cara.MODEL_PATH)),
            running_mode=vision.RunningMode.IMAGE, num_faces=people))
        self.image = lambda frame: mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(frame))
        self.lock = threading.Lock()

    def faces(self, frame):
        """[(x, y, opening)] with the opening of the lips against the height of the face."""
        with self.lock:
            found = self.model.detect(self.image(frame)).face_landmarks
        ratio = frame.shape[0] / frame.shape[1]

        def apart(face, a, b):
            return math.hypot(face[a].x - face[b].x, (face[a].y - face[b].y) * ratio)

        return [(face[1].x, face[1].y, apart(face, 13, 14) / max(1e-6, apart(face, 10, 152))) for face in found]

    def movement(self, frames):
        """The same as `_movement`, for the cell of each face. None when most pictures have no face."""
        rows, columns = frames.shape[1] // (2 * CELL), frames.shape[2] // (2 * CELL)
        result, last, seen = np.zeros((rows, columns)), [], 0
        for frame in frames:
            faces = self.faces(frame)
            seen += bool(faces)
            for x, y, opening in faces:
                near = min(last, key=lambda f: math.hypot(f[0] - x, f[1] - y), default=None)
                if near and math.hypot(near[0] - x, near[1] - y) < 0.1:
                    cell = min(rows - 1, max(0, int(y * rows))), min(columns - 1, max(0, int(x * columns)))
                    result[cell] += abs(opening - near[2])
            last = faces
        # `_compare` averages nine cells, and a face fills only this one.
        return 9 * result / max(1, len(frames) - 1) if len(frames) and seen >= len(frames) / 2 else None

    def close(self):
        self.model.close()


def _look(windows, mouths, stop, tick):
    """[(window, movement or None, mouths or None)] of the stretches that could be read in time."""
    failed = threading.Event()

    def halt():
        return failed.is_set() or stop()

    def read(window):
        if halt():
            return None
        a, b, _, part = window
        columns, rows = _grid(part)
        zoom = 2 if mouths else 1
        frames = _frames(part, a, b - a, (columns * CELL * zoom, rows * CELL * zoom), halt, color=bool(mouths))
        if not mouths or not len(frames):
            return window, _movement(frames), None
        gray = frames.mean(3).reshape(len(frames), rows * CELL, 2, columns * CELL, 2).mean((2, 4))
        return window, _movement(gray), mouths.movement(frames)

    result = []
    with ThreadPoolExecutor(READERS, thread_name_prefix="camaras") as pool:
        try:
            for n, row in enumerate(pool.map(read, windows), 1):
                if row:
                    result.append(row)
                tick(n / len(windows))
        except BaseException:
            failed.set()  # Leaving the pool waits for what it still has to read.
            raise
    return result


# ---- evidence ----
def _blur(grid):
    """Average of each cell and its neighbours, the size of a head and its gestures."""
    padded = np.pad(grid, 1, mode="edge")
    return sum(padded[i:i + grid.shape[0], j:j + grid.shape[1]] for i in range(3) for j in range(3)) / 9


def _wins(one, two):
    """How often a value of the first list is above one of the second. Ties count half."""
    difference = np.asarray(one)[:, None] - np.asarray(two)[None, :]
    return float((difference > 0).sum() + (difference == 0).sum() / 2)


def _compare(rows, voices):
    """{voice: Response} of one camera, from [(time, voice, grid)] with enough stretches of every voice."""
    when, who = np.array([t for t, _, _ in rows]), np.array([voice for _, voice, _ in rows])
    values = np.log2(np.stack([_blur(grid) for _, _, grid in rows]) + FLOOR)
    # The parts follow the voice that is heard in the shortest span, so that all of them meet in each one.
    narrow = min(voices, key=lambda v: np.ptp(when[who == v]))
    part = np.searchsorted(np.quantile(when[who == narrow], np.arange(1, PARTS) / PARTS), when)
    here = {(v, p): values[(who == v) & (part == p)] for v in voices for p in range(PARTS)}
    valid = [p for p in range(PARTS) if all(len(here[v, p]) > 1 for v in voices)]
    if len(valid) < 3:
        return {}
    middle = {key: np.median(rows, axis=0) for key, rows in here.items() if key[1] in valid}
    spread = {p: np.mean([np.median(np.abs(here[v, p] - middle[v, p]), axis=0) for v in voices], axis=0)
              for p in valid}
    heard = {v: sum(len(here[v, p]) for p in valid) for v in voices}
    grids = np.stack([grid for _, _, grid in rows])
    across = tuple(float(m) for m in np.max([np.median(grids[who == v], axis=0) for v in voices], axis=(0, 1)))
    result = {}

    def steady(gains, among):
        """The cell that answers best to a voice every time, not the one that did it most once."""
        best = np.mean([gains[p] for p in among], axis=0) / (0.2 + np.mean([spread[p] for p in among], axis=0))
        return np.unravel_index(np.argmax(best), best.shape)

    for v in voices:
        others = [u for u in voices if u != v]
        gains = {p: middle[v, p] - np.max([middle[u, p] for u in others], axis=0) for p in valid}
        won, pairs, parts = dict.fromkeys(others, 0.0), dict.fromkeys(others, 0), []
        for p in valid:
            y, x = steady(gains, [q for q in valid if q != p])
            scores = []
            for u in others:
                wins, total = _wins(here[v, p][:, y, x], here[u, p][:, y, x]), len(here[v, p]) * len(here[u, p])
                won[u], pairs[u] = won[u] + wins, pairs[u] + total
                scores.append(wins / total)
            parts.append(min(scores))
        y, x = steady(gains, valid)
        few = min(heard[u] for u in others)
        doubt = math.sqrt((heard[v] + few + 1) / (12 * heard[v] * few))
        result[v] = Response(
            score=min(won[u] / pairs[u] for u in others), needed=max(YES, min(0.98, 0.5 + SURELY * doubt)),
            ignored=max(NO, 0.5 + MAYBE * doubt), parts=tuple(parts),
            gain=float(np.mean([gains[p][y, x] for p in valid])), x=float(x + 0.5) / values.shape[2], across=across)
    return result


def _verdict(found):
    """(in frame, doubtful, too close together) for one camera."""
    clear = [v for v, r in found.items() if r.score >= r.needed and r.gain >= GAIN
             and sum(p >= AGREE for p in r.parts) >= 3 and min(r.parts) >= 0.5]
    top = max((found[v].gain for v in clear), default=0.0)
    seen, close = [], False
    for v in sorted(clear, key=lambda v: -found[v].gain):
        if found[v].gain < EVEN * top:
            continue
        if not all(found[v].apart(found[u]) for u in seen):
            close = True
        else:
            seen.append(v)
    doubtful = [v for v, r in found.items() if v not in seen and r.score >= r.ignored and r.gain >= _faint(top)]
    return [v for v in found if v in seen], doubtful, close


def _faint(top):
    """Movement too small to be a person, however often it repeats."""
    return 0.15 * max(1.0, top)


def _margin(found, seen):
    if not seen:
        return 0.0
    least = _faint(max(found[v].gain for v in seen))
    rest = [r.score for v, r in found.items() if v not in seen and r.gain >= least]
    return round(min(found[v].score for v in seen) - max(rest, default=0.5), 3)


# ---- decision ----
def deduce(info, master, *, cancel=None, progress=None, log=None):
    """Who appears in each camera, and whether it is certain enough not to ask.

    `cameras` has what is clear and, without certainty, also the best hint for a camera left empty.
    A score of 0.5 is chance. `moments` are times where someone speaks, to show to the user.
    `progress` receives a fraction. Raises InterruptedError when cancelled. It does not take the turn
    of `jobs`: the caller may already have it."""
    log, progress = log or (lambda text: None), progress or (lambda fraction: None)
    rows, cameras, length = angles.voices(master), info.get("videos") or [], float(info["duracion"])
    activity = {voice: runs for voice, runs in angles.speech(master).items() if runs}
    rows = [row for row in rows if row["id"] in activity]
    repeated = len({row["label"] for row in rows}) < len(rows)
    names = {row["id"]: f"{row['label']} ({row['microphone']})" if repeated else row["label"] for row in rows}
    solo = _solo(activity, length)
    files = [_recording(camera, length) for camera in cameras]
    result = {"cameras": [[] for _ in cameras], "sure": False, "why": "", "evidence": [
        {"camera": i, "scores": dict.fromkeys(names, 0.5), "margin": 0.0,
         "moments": _moments(solo, activity, files[i], ()) if files[i] else []} for i in range(len(cameras))]}
    if len(cameras) < 2 or len(names) < 2:
        if len(cameras) == 1 and names:
            return dict(result, cameras=[list(names)], sure=True, why="Solo hay una cámara.")
        return dict(result, why="No hay cámaras." if not cameras else
                    "Aún no se sabe quién habla." if not names else
                    "Solo hay una voz, así que no hay con quién comparar.")

    mouths = None
    try:
        mouths = _Mouths(min(6, len(names) + 1)) if _Mouths.ready() else None
    except Exception as error:
        log(f"El modelo de caras no se puede usar: {error}. Se compara el movimiento de la imagen.")
    count, found, doubts = min(PER_VOICE, PER_CAMERA // len(names)), [], []
    try:
        for i, camera in enumerate(cameras):
            windows = _windows(solo, activity, files[i], count) if files[i] else []
            started = time.monotonic()

            def stop():
                return bool(cancel and cancel.is_set()) or time.monotonic() - started > BUDGET

            looked = _look(windows, mouths, stop, lambda part: progress((i + part) / len(cameras))) if windows else []
            if cancel and cancel.is_set():
                raise InterruptedError("Cancelado")
            answer, doubt = _judge(f"la cámara {i + 1}", windows, looked, names, len(looked) < len(windows))
            found.append(answer)
            doubts += doubt
            seen = _verdict(answer)[0]
            result["cameras"][i] = seen
            result["evidence"][i].update(
                scores={v: round(answer[v].score, 3) if v in answer else 0.5 for v in names},
                margin=_margin(answer, seen), moments=_moments(solo, activity, files[i], seen) if files[i] else [])
            log(f"Cámara {i + 1}: {_join(names[v] for v in seen) or 'sin una persona clara'} · "
                f"{len(looked)} ratos en {time.monotonic() - started:.0f} s")
            progress((i + 1) / len(cameras))
    finally:
        if mouths:
            mouths.close()

    seen = result["cameras"]
    single = [v for v in names if sum(row == [v] for row in seen) > 1]
    if single:
        twice = [str(i + 1) for i, row in enumerate(seen) if row == single[:1]]
        doubts.append(f"Las cámaras {_join(twice)} parecen mostrar a la misma persona, {names[single[0]]}.")
    lost = [v for v in names if not any(v in row for row in seen)]
    if lost:
        doubts.append(f"No está claro en qué cámara sale {_join((names[v] for v in lost), 'ni')}.")
    away = next((part["path"] for camera in cameras for part in camera["parts"] if not Path(part["path"]).is_file()), None)
    if doubts and away:  # Not a doubt to ask about: its disk is disconnected.
        raise ValueError(f"No se encuentra un original válido en {away}")
    if not doubts:
        return dict(result, sure=True, why="Cada cámara se mueve con quien habla en ella: " + "; ".join(
            f"cámara {i + 1}, {_join(names[v] for v in row)}" for i, row in enumerate(seen)) + ".")
    # A hint for the question. It is never used without asking.
    for i, row in enumerate(seen):
        hint = [v for v in _verdict(found[i])[1] if not row]
        if hint:
            result["cameras"][i] = [max(hint, key=lambda v: found[i][v].score)]
    empty = [row for row in result["cameras"] if not row]
    lost = [v for v in names if not any(v in row for row in result["cameras"])]
    if len(empty) == len(lost) == 1:
        empty[0].append(lost[0])
    return dict(result, why=doubts[0])


def _judge(name, windows, looked, names, late):
    """({voice: Response}, reasons to ask) of one camera."""
    signals = [[((w[0] + w[1]) / 2, w[2], row[n]) for w, *row in looked if row[n] is not None] for n in (0, 1)]
    # A face model that finds no faces, as in a very wide shot, says nothing.
    use = 1 if len(signals[1]) >= max(1, len(signals[0]) / 2) else 0
    title = name[0].upper() + name[1:]
    if not windows:
        return {}, [f"{title} no tiene imagen mientras alguien habla solo."]
    if not signals[use]:
        return {}, [f"{title} no se puede leer." if not late else f"No ha dado tiempo a mirar {name}."]
    # Voice by voice: who listens still for most of the episode does not make a frozen picture.
    moving = signals[0] or signals[use]
    if max(np.median([_blur(grid) for _, who, grid in moving if who == v], axis=0).max()
           for v in {who for _, who, _ in moving}) < STILL:
        return {}, [f"{title} tiene la imagen fija o en negro."]
    answers, doubts = [], []
    for rows in signals if use else signals[:1]:
        heard = {v: sum(who == v for _, who, _ in rows) for v in names}
        ready = [v for v in names if heard[v] >= ENOUGH]
        answers.append(_compare([row for row in rows if row[1] in ready], ready) if len(ready) > 1 else {})
    answer, scarce = answers[use], [names[v] for v in names if heard[v] < ENOUGH]
    if scarce:
        doubts.append(f"No ha dado tiempo a mirar bien {name}." if late else
                      f"En {name} casi no hay ratos en los que hable solo {_join(scarce, 'ni')}.")
    if not answer:
        return answer, doubts or [f"En {name} las voces hablan en partes distintas del episodio."]
    seen, doubtful, close = _verdict(answer)
    if use and answers[0] and set(_verdict(answers[0])[0]) - set(seen):
        doubts.append(f"En {name} la boca y el resto de la imagen no coinciden.")
    if doubtful:
        doubts.append(f"En {name} no está claro si {'también ' if seen else ''}sale "
                      f"{_join((names[v] for v in doubtful), 'o')}"
                      + (": se mueve en el mismo sitio con varias voces." if close else "."))
    elif not seen:
        doubts.append(f"{title} no se mueve más con ninguna voz.")
    elif _margin(answer, seen) < MARGIN:
        doubts.append(f"En {name} la diferencia entre voces es pequeña.")
    return answer, doubts


def _join(names, word="y"):
    """«Ana, Luis e Inés». The same rule as in the window of cameras, without loading the interface."""
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    last = names[-1].lower()
    if word == "y" and last.startswith(("i", "í", "hi")) and not last.startswith(("hia", "hie")):
        word = "e"
    elif word == "o" and last.startswith(("o", "ó", "ho")):
        word = "u"
    return ", ".join(names[:-1]) + f" {word} {names[-1]}"
