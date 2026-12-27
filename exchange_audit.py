"""Relee un XML ya exportado y dice en qué no coincide con lo aprobado.

No usa el código que lo escribe. Lee los clips del archivo, calcula qué segundo de la grabación enseña cada uno y lo
compara con lo que grabó cada pista, los cortes y los planos. Los tiempos de `cuts`, `shots` y `pieces` son de Fuente.
Los textos dicen el minuto del programa y nunca un título ni un nombre de archivo.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from collections import Counter
from fractions import Fraction
from itertools import pairwise
from operator import itemgetter
from pathlib import Path
from typing import NamedTuple

import media_sequence as seq
from editorial_angles import EDGE

SLACK = 1.5 + 1e-6  # Fotogramas. Se redondean el corte, el programa y el archivo, medio como mucho cada uno.
FLASH = 2 + 1e-6  # Fotogramas. Un plano que no llega a dos se lo queda el de al lado.
JOIN = 1.0  # s. Tras cambiar de archivo, una cámara puede tardar esto en volver para no dar un destello.
SAME = 1 / 2000  # Entre 29,97 y 30 hay el doble. Una cámara con el reloj algo irregular no llega a tanto.
VERTICAL = (1080, 1920)


class Clip(NamedTuple):
    start: int  # Fotogramas del programa.
    end: int
    first: int  # Fotogramas del archivo, con el reloj de la secuencia.
    last: int
    total: int
    speed: float
    on: bool
    source: tuple  # (dirección, pista dentro del archivo)
    size: tuple  # A qué tamaño se ve la imagen.
    center: tuple  # Cuánto se aparta del centro del cuadro.


class Sequence(NamedTuple):
    name: str
    fps: float
    length: int
    size: tuple
    video: list  # Una lista de clips por pista.
    audio: list


class Take(NamedTuple):
    """Lo que grabó un archivo en una pista, en segundos de Fuente."""

    start: float
    end: float
    source: tuple
    offset: float
    scale: float


def episode(path, info, cuts, shots):
    """[fallo] del XML del episodio. Vacío si es lo aprobado."""
    found, faults = _open(path)
    if faults:
        return faults
    if len(found) != 1:
        return [f"Hay {len(found)} secuencias y debía haber una."]
    return _compare(found[0], info, _kept(cuts, info["duracion"]), shots)


def shorts(path, info, rows, vertical):
    """[fallo] del XML de los shorts.

    Cada fila lleva `name`, `pieces` en orden de reproducción, `cameras` con la que fija cada tramo o None, y `shots`,
    los planos del director para ese short. Sin director, `shots` va vacío."""
    found, faults = _open(path)
    if faults:
        return faults
    wanted = {r["name"]: r for r in rows}
    names, asked = Counter(s.name for s in found), Counter(r["name"] for r in rows)
    faults += [f"{what}: {count}." for what, count in (("Shorts que faltan", (asked - names).total()),
                                                       ("Shorts que sobran", (names - asked).total())) if count]
    video = info["video"] or {}
    size = VERTICAL if vertical else (video.get("display_width", 1920), video.get("display_height", 1080))
    for n, sequence in enumerate(found, 1):
        if row := wanted.get(sequence.name):
            pieces = [(a, b, own) for (a, b, *_), own in zip(row["pieces"], row["cameras"], strict=True)]
            told = _compare(sequence, info, pieces, row["shots"], EDGE) + _framed(sequence, size, fill=vertical)
            faults += [f"Secuencia {n}: {text}" for text in told]
    return faults


# ---- leer el archivo ----
def _open(path):
    try:
        return _read(path), []
    except (OSError, ET.ParseError, ValueError, TypeError, KeyError, AttributeError):
        return [], ["El XML no se puede leer entero."]


def _read(path):
    root = ET.parse(path).getroot()
    files = {f.get("id"): f for f in root.iter("file") if len(f)}  # Cada archivo se describe una sola vez.
    found = []
    for node in root.iter("sequence"):
        fps = Fraction(int(node.findtext("rate/timebase")))
        if node.findtext("rate/ntsc") == "TRUE":
            fps *= Fraction(1000, 1001)
        if fps <= 0:
            raise ValueError("Sin reloj.")
        lanes = [[sorted((_clip(c, files, track.findtext("enabled") != "FALSE") for c in track.findall("clipitem")),
                         key=itemgetter(0)) for track in node.findall(f"media/{kind}/track")] for kind in ("video", "audio")]
        found.append(Sequence(node.findtext("name"), float(fps), int(node.findtext("duration")),
                              _size(node.find("media/video/format")), *lanes))
    return found


def _clip(item, files, on):
    def value(name, default, part=""):
        return float(item.findtext(f".//parameter[parameterid='{name}']/value{part}") or default)

    file = files[item.find("file").get("id")]
    width, height = _size(file.find("media/video"))
    return Clip(*(int(item.findtext(tag)) for tag in ("start", "end", "in", "out", "duration")),
                speed=value("speed", 100) / 100, on=on and item.findtext("enabled") != "FALSE",
                source=(file.findtext("pathurl"), int(item.findtext("sourcetrack/trackindex")) - 1),
                size=(width * value("scale", 100) / 100, height * value("scale", 100) / 100),
                center=(value("center", 0, "/horiz"), value("center", 0, "/vert")))


def _size(node):
    sample = None if node is None else node.find("samplecharacteristics")
    return (0, 0) if sample is None else (int(sample.findtext("width")), int(sample.findtext("height")))


# ---- lo que debería haber ----
def _kept(cuts, length):
    """[(inicio, fin, None)] de lo que queda: en el episodio ningún tramo fija su cámara."""
    pieces, at = [], 0.0
    for a, b, *_ in sorted(cuts):
        if a > at:
            pieces.append((at, min(a, length), None))
        at = max(at, b)
    return pieces + ([(at, length, None)] if at < length else [])


def _takes(info, fps):
    """(cámaras, voces), con lo que grabó cada archivo de cada una.

    Entre dos archivos de una cámara separados menos de un fotograma se sostiene la última imagen."""
    rows = seq.tracks(info)

    def take(row, start, seconds):
        source = Path(row["path"]).resolve().as_uri(), row["stream"]
        return Take(start, start + seconds, source, *seq.timing(row))

    cameras = []
    groups = seq.cameras(rows)
    for group, camera in zip(groups, info.get("videos") or [{"duration": info["duracion"]}] * len(groups), strict=True):
        files = {rows[i]["path"]: rows[i] for i in group}
        first = rows[group[0]]
        parts = camera.get("parts") or [{"path": first["path"], "offset": seq.timing(first)[0], "duration": camera["duration"]}]
        cameras.append([take(files[p["path"]], a, b - a) for p, a, b in seq.spans(parts, hold=1 / fps)])
    sound = [r for r in rows if r["kind"] == "audio"]
    return cameras, [[take(r, p["delta"], p["duracion"])] for r, p in zip(sound, info["pistas"], strict=True)]


def _lay(pieces, spans, fps):
    """[(inicio, fin, segundo de Fuente al empezar, span)] de lo que cae en el programa, en sus fotogramas."""
    laid, at = [], 0.0
    for a, b, *_ in pieces:
        for span in spans:
            x, y = max(a, span[0]), min(b, span[1])
            if y > x:
                laid.append(((at + x - a) * fps, (at + y - a) * fps, x, span))
        at += b - a
    return sorted(laid, key=itemgetter(0))


def _plans(pieces, shots, camera, edge, fps):
    """[(inicio, fin, cámara, si es firme)] en fotogramas del programa. Sin planos toca `camera`.

    Lo que asoma de un plano menos de `edge` segundos al empezar o acabar un tramo se lo queda el de al lado."""
    plans, at = [], 0.0
    for a, b, own in pieces:
        for x, y, n, *_ in shots if shots and own is None else [(a, b, camera if own is None else own)]:
            x, y = max(a, x), min(b, y)
            if y > x:
                firm = (x, y) == (a, b) or min(y - a, b - x) >= edge
                plans.append(((at + x - a) * fps, (at + y - a) * fps, n, firm))
        at += b - a
    return sorted(plans, key=itemgetter(0))


# ---- comparar ----
def _compare(sequence, info, pieces, shots, edge=0.0):
    fps, faults = sequence.fps, []
    clock = float(Fraction(str(info.get("frame_rate") or (info["video"] or {}).get("fps") or 25)))
    if abs(clock / fps - 1) > SAME:
        return [f"Va a {_number(fps)} fotogramas por segundo y debía ir a {_number(clock)}."]
    want = math.fsum(b - a for a, b, *_ in pieces)
    if abs(sequence.length - want * fps) > SLACK:
        faults.append(f"Dura {_number(sequence.length / fps)} s y debía durar {_number(want)} s.")
    cameras, voices = _takes(info, fps)
    for name, lanes, takes in (("cámara", sequence.video, cameras), ("voz", sequence.audio, voices)):
        if len(lanes) != len(takes):
            faults.append(f"Pistas de {name}: hay {len(lanes)} y debía haber {len(takes)}.")
            continue
        for n, (clips, files) in enumerate(zip(lanes, takes), 1):
            laid = _lay(pieces, files, fps)
            sounding = clips if name == "cámara" else [c for c in clips if c.on]  # Una cámara apagada sigue en su sitio.
            faults += _told(f"La {name} {n} no lleva lo que toca", _misplaced(clips, laid, fps), fps)
            faults += _told(f"A la {name} {n} le falta un trozo", _holes(sounding, laid), fps)
    if cameras and len(sequence.video) == len(cameras):
        plans = _plans(pieces, shots, info.get("sequence", {}).get("camera", 0), edge, fps)
        faults += _screen(sequence, cameras, pieces, plans, bool(shots))
    return faults


def _misplaced(clips, laid, fps):
    """Dónde empieza cada clip que no enseña el momento que toca, o que pisa al anterior."""
    starts, ends = [row[0] for row in laid], [row[1] for row in laid]

    def fits(clip):
        # El último fotograma de un archivo no se puede pasar, así que ahí el redondeo va hacia atrás.
        slack, length = SLACK + (clip.last >= clip.total), (clip.end - clip.start) * clip.speed
        if clip.end - clip.start == 1:
            return True  # Entre dos archivos se sostiene la última imagen, y un solo fotograma no se nota.
        if clip.end <= clip.start or abs(clip.last - clip.first - length) > slack:
            return False
        for at, _, moment, take in laid[bisect_left(ends, clip.end - SLACK):bisect_right(starts, clip.start + SLACK)]:
            # Un reloj que se desvía menos de un fotograma se deja como está.
            drift = [abs(take.offset + inside / fps * take.scale - moment - (frame - at) / fps) * fps
                     for frame, inside in ((clip.start, clip.first), (clip.end, clip.first + length))]
            if take.source == clip.source and drift[0] <= slack and drift[1] <= slack + 1:
                return True
        return False

    return [clip.start for before, clip in zip([None, *clips], clips)
            if not fits(clip) or before and before.end > clip.start]


def _holes(clips, laid):
    """Dónde falta algo que sí se grabó."""
    ends, holes = [c.end for c in clips], []
    for start, end, *_ in laid:
        at = start
        for clip in clips[bisect_right(ends, start):]:
            if clip.start >= end:
                break
            if clip.start - at > SLACK:
                holes.append(at)
            at = max(at, clip.end)
        if end - at > SLACK:
            holes.append(at)
    return holes


def _screen(sequence, cameras, pieces, plans, director):
    """Qué cámara se ve en cada momento: la elegida o, si no grabó y hay director, otra que sí. Nunca dos."""
    fps = sequence.fps
    shown = [[c for c in lane if c.on] for lane in sequence.video]
    filmed = [_lay(pieces, takes, fps) for takes in cameras]
    double, none, wrong = [], [], []

    def back(n, row):
        """Desde qué fotograma se exige ver una cámara que graba, si es la que toca."""
        at, _, moment, take = row
        return at if take is cameras[n][0] else max(at, at + (take.start + JOIN - moment) * fps + SLACK)

    def steady(n, t):
        return t > back(n, _at(filmed[n], t))

    points = {t for lane in (*shown, *filmed, plans) for row in lane for t in row[:2]}
    points |= {back(n, row) for n, lane in enumerate(filmed) for row in lane}
    for x, y in pairwise(sorted(points)):
        t = (x + y) / 2
        on = [n for n, lane in enumerate(shown) if _at(lane, t)]
        if len(on) > 1:
            double.append(x)
            continue
        if y - x <= FLASH:
            continue
        there = [n for n, lane in enumerate(filmed) if _at(lane, t)]
        _, _, want, firm = _at(plans, t) or (0, 0, None, False)
        if not on:
            if there and (director or want in there):
                none.append(x)
        elif firm and on != [want] and (not director or want in there and steady(want, t)):
            wrong.append(x)
    return [*_told("Se ven dos cámaras a la vez", double, fps), *_told("No se ve ninguna cámara", none, fps),
            *_told("No se ve la cámara elegida", wrong, fps)]


def _at(rows, t):
    """La fila que cubre un instante, o None."""
    k = bisect_right(rows, t, key=itemgetter(0)) - 1
    return rows[k] if k >= 0 and t < rows[k][1] else None


def _framed(sequence, size, *, fill):
    if sequence.size != size:
        return ["El formato es de {} × {} y debía ser de {} × {}.".format(*sequence.size, *size)]
    if not fill:
        return []
    clips = [c for lane in sequence.video for c in lane]
    small = [c.start for c in clips if min(c.size[0] - size[0], c.size[1] - size[1]) < -0.5]
    moved = [c.start for c in clips if any(c.center)]
    return [*_told("La imagen no llena el cuadro", small, sequence.fps),
            *_told("La imagen no está en el centro", moved, sequence.fps)]


def _told(what, frames, fps):
    """Un texto por clase de fallo, con el primer sitio y cuántos más hay."""
    if not frames:
        return []
    seconds = min(frames) / fps
    more = len(frames) - 1
    return [f"{what} en {int(seconds) // 60}:{int(seconds) % 60:02d}"
            + (f" y en {more} {'sitio' if more == 1 else 'sitios'} más." if more else ".")]


def _number(value):
    return f"{value:.2f}".replace(".", ",")
