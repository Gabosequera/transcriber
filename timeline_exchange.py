"""Translate recording, source and sequence clocks for non-rendered timeline interchange."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import editorial_angles
import editorial_montaje as montage
import editorial_trims as trims
import media_sequence as seq
import medios
from editorial_io import atomic_write_text
from editorial_master import EventIndex


def rate(value):
    """Exact rate of a clip. A slightly irregular camera clock still means its standard rate."""
    fps = Fraction(str(value or 25))
    if fps <= 0:
        raise ValueError("Frecuencia de fotogramas inválida.")
    return medios.standard_rate(fps) or fps


def frames(seconds, fps):
    return round(Fraction(str(seconds)) * fps)


def spans(info, document=None, cuts=None, *, shots=()):
    """(program start, source start, source end, angles, label) of every stretch.

    `angles` is [(source start, source end, camera)]. A clip with its own camera keeps it, the rest
    follow the shots. None stands for the camera of the monitor."""
    if document:
        clips = {c["clip_id"]: c for c in document["clips"]}
        for p in montage.program(document):
            clip = clips[p["clip_id"]]
            a, b, own = p["source_ini"], p["source_fin"], clip.get("camera")
            angles = [(a, b, own)] if own is not None else \
                editorial_angles.split(shots, a, b, shortest=editorial_angles.EDGE)
            yield p["seq_ini"], a, b, angles, clip.get("label")
    else:
        cursor = 0.0
        for a, b in trims.kept_segments(
            trims.enabled_intervals(cuts), 0, info["duracion"], min_keep=0
        ):
            yield cursor, a, b, editorial_angles.split(shots, a, b), None
            cursor += b - a


def visible(angles, pictures, default):
    """[(start, end, camera)] in frames, with one camera on each frame and no useless changes.

    `angles` are the chosen cameras in order and `pictures` the ranges where each one has picture.
    A camera without picture gives way to its neighbours first, so that a frame of difference
    between a shot and its file is not seen as a flash of a third camera."""
    first, last = angles[0][0], angles[-1][1]
    ends = [start for start, *_ in angles[1:]] + [last]
    # What is left of a shot next to a cut can be a single frame. The shot beside it takes it.
    angles = [(a, b, n) for (a, _, n), b in zip(angles, ends) if b - a > 1] or [(first, last, angles[0][2])]
    result = []
    for i, (start, _, camera) in enumerate(angles):
        start, end = start if i else first, angles[i + 1][0] if i + 1 < len(angles) else last
        near = [n for *_, n in angles[i + 1:i + 2]] + [default, *range(len(pictures))]
        edges = {t for ranges in pictures for pair in ranges for t in pair if start < t < end}
        points = [start, *sorted(edges), end] if end > start else []
        for a, b in zip(points, points[1:]):
            options = [camera, *(n for *_, n in result[-1:]), *near]
            chosen = next((n for n in options if any(x <= a and b <= y for x, y in pictures[n])), camera)
            if result and result[-1][2] == chosen:
                a = result.pop()[0]
            result.append((a, b, chosen))
    return result


def _states(start, end, shown):
    """(start, end, enabled) of a clip that is on screen only in some ranges."""
    for a, b in shown:
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        if a > start:
            yield start, a, False
        yield a, b, True
        start = b
    if end > start:
        yield start, end, False


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Exportación de timeline cancelada.")


def plan(info, document=None, cuts=None, marks=(), *, shots=(), cancel=None):
    """Clips of every track in frames of the sequence. `shots` choose the camera on screen, and the
    rest stay in place but disabled, so any change can still be corrected by hand in the editor."""
    fps = rate(info.get("frame_rate") or (info.get("video") or {}).get("fps"))
    camera = info.get("sequence", {}).get("camera", 0)
    rows = seq.tracks(info)
    if any(seq.is_sequence(row["path"]) for row in rows):
        raise ValueError("El intercambio necesita las rutas originales.")
    cameras = seq.cameras(rows)
    videos = info.get("videos") or (
        [{"duration": info["duracion"]}] if info["video"] else []
    )

    def clip(row, start, end):
        return dict(row, start=start, stop=end,
                    source=info.get("_sources", {}).get(row["path"], (info,))[0])

    # One lane per camera and per microphone. A camera split across files fills a single lane.
    lanes = []
    for i, row in enumerate(rows):
        if row["kind"] == "audio":
            n = sum(lane["kind"] == "audio" for lane in lanes)
            p = info["pistas"][n]
            clips = [clip(row, p["delta"], p["delta"] + p["duracion"])]
        else:
            n = next(n for n, group in enumerate(cameras) if i in group)
            if i != cameras[n][0]:
                continue
            files = {rows[k]["path"]: rows[k] for k in cameras[n]}
            parts = videos[n].get("parts") or [
                dict(path=row["path"], offset=seq.timing(row)[0], duration=videos[n]["duration"])]
            # A join shorter than a frame belongs to the previous file, not to a black frame.
            clips = [clip(files[part["path"]], start, end)
                     for part, start, end in seq.spans(parts, hold=float(1 / fps))]
        lanes.append({"kind": row["kind"], "number": n, "clips": clips, "pieces": []})

    @lru_cache(maxsize=64)
    def frame(t):
        # All synchronized streams frequently share both boundaries of the same clip.
        return frames(t, fps)

    events = []
    for mark in marks:
        start = mark.get("t", mark.get("t_ini", 0))
        events.append({"t_ini": start, "t_fin": mark.get("t_fin", start),
                       "name": mark.get("prompt") or mark.get("id") or "Marca"})
    index = EventIndex(events)
    markers = []
    end = 0
    for at, a, b, angles, label in spans(info, document, cuts, shots=shots):
        _check_cancel(cancel)
        angles = [(frame(at + x - a), frame(at + y - a), camera if n is None else n) for x, y, n in angles]
        if videos and not all(0 <= n < len(videos) for *_, n in angles):
            raise ValueError("El montaje usa una cámara ausente.")
        end = max(end, frame(at + b - a))
        for mark in index.between(a, b, points=True):
            x, y = max(mark["t_ini"], a), min(mark["t_fin"], b)
            markers.append((frame(at + x - a), frame(at + y - a), mark["name"]))
        placed = []
        for lane in lanes:
            for row in lane["clips"]:
                left, right = max(a, row["start"]), min(b, row["stop"])
                if right <= left:
                    continue
                start = frame(at + left - a)
                stop = frame(at + right - a)
                if stop > start:
                    placed.append((lane, row, start, stop))
        if shots and videos:
            pictures = [[] for _ in videos]
            for lane, _, start, stop in placed:
                if lane["kind"] == "video":
                    ranges = pictures[lane["number"]]
                    if ranges and 0 < start - ranges[-1][1] < fps:
                        # Between two files, another camera for an instant would be a flash. It stays a second.
                        start = min(stop, start + round(fps))
                    ranges.append((start, stop))
            angles = visible(angles, pictures, camera)
        for lane, row, first, last in placed:
            offset, scale = seq.timing(row)
            # Only the picture is divided. The sound keeps one clip per stretch.
            shown = [(first, last)] if lane["kind"] == "audio" else [
                (x, y) for x, y, n in angles if n == lane["number"]]
            for start, stop, enabled in _states(first, last, shown):
                # Every track reads the same instant on the same frame, so rounding does not separate them.
                moment = float((frame(a) + start - frame(at)) / fps)
                src = max(0, (moment - offset) / scale)
                drift = abs(float((stop - start) / fps) * (1 - 1 / scale))
                lane["pieces"].append(
                    {
                        "start": start,
                        "end": stop,
                        "in": src,
                        # Each cut starts in sync. Premiere starts a retimed clip one frame late, so a
                        # retime is only worth it if the clip drifts more than that.
                        "scale": scale if drift >= float(1 / fps) else 1.0,
                        "enabled": enabled,
                        "name": label or row["label"],
                        "path": row["path"],
                        "stream": row["stream"],
                        "source": row["source"],
                    }
                )
    if not end or not any(lane["pieces"] for lane in lanes):
        raise ValueError("No hay clips activos de un fotograma o más.")
    return {
        "fps": fps,
        "duration": end,
        "tracks": lanes,
        "markers": markers,
        "video": info.get("video") or {},
    }


def node(parent, tag, content=None, **attrs):
    e = ET.SubElement(parent, tag, attrs)
    if content is not None:
        e.text = str(content)
    return e


def serialize(root):
    ET.indent(root)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE {root.tag}>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )


def add_rate(parent, fps):
    nominal = round(fps)
    ntsc = fps == Fraction(nominal * 1000, 1001)
    if not ntsc and nominal != fps:
        raise ValueError(f"FCP 7 XML no representa {fps} fps. Usa FCPXML.")
    r = node(parent, "rate")
    node(r, "timebase", nominal)
    node(r, "ntsc", str(ntsc).upper())


def source_origin(tc, fps):
    """Convert a SMPTE label to elapsed frames, including 29.97/59.94 drop frame."""
    if not tc:
        return 0
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})([:;])(\d{2,3})", tc)
    if not match:
        raise ValueError(f"Código de tiempo no reconocido: {tc}")
    hour, minute, second, frame = (int(match[i]) for i in (1, 2, 3, 5))
    nominal = round(fps)
    if max(minute, second) >= 60 or frame >= nominal:
        raise ValueError(f"Código de tiempo fuera de rango: {tc}")
    minutes = hour * 60 + minute
    position = (minutes * 60 + second) * nominal + frame
    if match[4] == ";":
        if fps not in (Fraction(30000, 1001), Fraction(60000, 1001)):
            raise ValueError(f"Drop frame incompatible con {fps} fps.")
        skip = nominal // 15
        if minute % 10 and not second and frame < skip:
            raise ValueError(f"Código de tiempo drop frame inválido: {tc}")
        position -= skip * (minutes - minutes // 10)
    return position


def timecode(parent, fps, tc=None):
    t = node(parent, "timecode")
    add_rate(t, fps)
    node(t, "string", tc or "00:00:00:00")
    node(t, "frame", source_origin(tc, fps))
    node(t, "displayformat", "DF" if ";" in (tc or "") else "NDF")


def picture(parent, video, fps):
    sample = node(parent, "samplecharacteristics")
    add_rate(sample, fps)
    node(sample, "width", video.get("display_width", 1920))
    node(sample, "height", video.get("display_height", 1080))
    node(sample, "pixelaspectratio", "square")
    node(sample, "fielddominance", "none")


def xmeml(data, name):
    fps = data["fps"]
    root = ET.Element("xmeml", version="5")
    sequence = node(root, "sequence", id="sequence-1")
    node(sequence, "name", name)
    node(sequence, "duration", data["duration"])
    add_rate(sequence, fps)
    timecode(sequence, fps)
    media = node(sequence, "media")
    video = node(media, "video")
    picture(node(video, "format"), data["video"], fps)
    audio = node(media, "audio")
    node(audio, "numOutputChannels", 2)
    sample = node(node(audio, "format"), "samplecharacteristics")
    node(sample, "depth", 24)
    node(sample, "samplerate", 48000)
    files = {}
    for row in data["tracks"]:
        is_video = row["kind"] == "video"
        track = node(video if is_video else audio, "track")
        for n, p in enumerate(row["pieces"], 1):
            source = p["source"]
            path = Path(p["path"]).resolve()
            src_rate = rate(
                source.get("frame_rate") or (source.get("video") or {}).get("fps") or fps
            )
            # Premiere reads a clip's in and out on the clock of the sequence, whatever rate the
            # clip declares. On that same clock every editor agrees. Only the file keeps its own.
            total = math.ceil(Fraction(str(source["duracion"])) * fps)
            item = node(track, "clipitem", id=f"{row['kind']}-{row['number'] + 1}-{n}")
            node(item, "name", p["name"])
            node(item, "enabled", str(p["enabled"]).upper())
            node(item, "duration", total)
            add_rate(item, fps)
            node(item, "start", p["start"])
            node(item, "end", p["end"])
            length = max(1, round((p["end"] - p["start"]) / Fraction(p["scale"])))
            first = min(frames(p["in"], fps), total - 1)
            if first + length == total + 1:  # Rounding must not leave the last frame without picture.
                first = max(0, first - 1)
            node(item, "in", first)
            node(item, "out", min(first + length, total))
            if path in files:
                node(item, "file", id=files[path])
            else:
                files[path] = f"file-{len(files) + 1}"
                file = node(item, "file", id=files[path])
                node(file, "name", path.name)
                node(file, "pathurl", path.as_uri())
                add_rate(file, src_rate)
                node(file, "duration", frames(source["duracion"], src_rate))
                timecode(file, src_rate, source.get("timecode"))
                streams = node(file, "media")
                if source["video"]:
                    picture(node(streams, "video"), source["video"], src_rate)
                for i, stream in enumerate(source["pistas"], 1):
                    sound = node(streams, "audio")
                    if stream.get("sample_rate"):
                        node(node(sound, "samplecharacteristics"), "samplerate", stream["sample_rate"])
                    node(sound, "channelcount", stream["canales"])
                    node(sound, "trackindex", i)
            ref = node(item, "sourcetrack")
            node(ref, "mediatype", row["kind"])
            node(ref, "trackindex", p["stream"] + 1)
            if p["scale"] != 1:
                effect = node(node(item, "filter"), "effect")
                for tag, val in (
                    ("name", "Time Remap"),
                    ("effectid", "timeremap"),
                    ("effecttype", "motion"),
                    ("mediatype", row["kind"]),
                ):
                    node(effect, tag, val)
                param = node(effect, "parameter")
                node(param, "parameterid", "speed")
                node(param, "name", "speed")
                node(param, "value", f"{100 / p['scale']:.9f}")
        node(track, "enabled", "TRUE")
        node(track, "locked", "FALSE")
    for a, b, title in data["markers"]:
        marker = node(sequence, "marker")
        node(marker, "name", title)
        node(marker, "in", a)
        node(marker, "out", b if b > a else -1)
    return serialize(root)


def fcpxml(data, name):
    fps = data["fps"]

    def t(f, clock=fps):
        return f"{f * clock.denominator}/{clock.numerator}s"

    root = ET.Element("fcpxml", version="1.9")
    resources = node(root, "resources")
    formats = {}

    def format_id(vid, clock):
        size = (vid.get("display_width", 1920), vid.get("display_height", 1080))
        key = (*size, clock)
        if key not in formats:
            identifier = f"r{len(formats) + 1}"
            formats[key] = identifier
            node(resources, "format", id=identifier, frameDuration=t(1, clock),
                 width=str(size[0]), height=str(size[1]))
        return formats[key]

    format_id(data["video"], fps)
    project = node(
        node(node(root, "library"), "event", name="Transcriptor"), "project", name=name
    )
    sequence = node(
        project, "sequence", format="r1", duration=t(data["duration"]), tcStart="0s"
    )
    gap = node(
        node(sequence, "spine"),
        "gap",
        name="Secuencia",
        offset="0s",
        start="0s",
        duration=t(data["duration"]),
    )
    files = {}
    sources = {}
    for piece in (p for row in data["tracks"] for p in row["pieces"]):
        sources.setdefault(Path(piece["path"]).resolve(), piece["source"])
    clocks = {file: rate(source.get("frame_rate") or (source.get("video") or {}).get("fps") or fps)
              for file, source in sources.items()}
    for file, source in sources.items():
        clock = clocks[file]
        origin = source_origin(source.get("timecode"), clock)
        if file not in files:
            files[file] = f"asset{len(files) + 1}"
            asset = node(
                resources,
                "asset",
                id=files[file],
                name=file.name,
                start=t(origin, clock),
                duration=t(frames(source["duracion"], clock), clock),
            )
            if source["video"]:
                asset.attrib.update(hasVideo="1", format=format_id(source["video"], clock))
            if source["pistas"]:
                asset.attrib.update(
                    hasAudio="1",
                    audioSources=str(len(source["pistas"])),
                    audioChannels=str(sum(p["canales"] for p in source["pistas"])),
                )
            node(asset, "media-rep", kind="original-media", src=file.as_uri())
    for row in data["tracks"]:
        audio = row["kind"] == "audio"
        lane = (row["number"] + 1) * (-1 if audio else 1)
        for p in row["pieces"]:
            file, source = Path(p["path"]).resolve(), p["source"]
            clock = clocks[file]
            origin = source_origin(source.get("timecode"), clock)
            length = p["end"] - p["start"]
            start = origin + frames(p["in"], clock)
            clip = node(
                gap,
                "asset-clip",
                ref=files[file],
                name=p["name"],
                lane=str(lane),
                offset=t(p["start"]),
                start=t(start, clock),
                duration=t(length),
                tcFormat="DF" if ";" in (source.get("timecode") or "") else "NDF",
                srcEnable=row["kind"],
                enabled=str(int(p["enabled"])),
            )
            if p["scale"] != 1:
                curve = node(clip, "timeMap")
                node(curve, "timept", time=t(start, clock), value=t(start, clock), interp="linear")
                span = length * clock / fps
                node(
                    curve,
                    "timept",
                    time=t(start + round(span), clock),
                    value=t(start + round(span / p["scale"]), clock),
                    interp="linear",
                )
            if audio and len(source["pistas"]) > 1:
                first = 1
                for i, stream in enumerate(source["pistas"]):
                    last = first + stream["canales"]
                    node(
                        clip,
                        "audio-channel-source",
                        srcCh=", ".join(map(str, range(first, last))),
                        enabled=str(int(i == p["stream"])),
                    )
                    first = last
    for a, b, title in data["markers"]:
        node(gap, "marker", start=t(a), duration=t(max(1, b - a)), value=str(title))
    return serialize(root)


def write(path, info, document=None, cuts=None, marks=(), *, shots=(), cancel=None):
    path = Path(path)
    writer = {".xml": xmeml, ".fcpxml": fcpxml}.get(path.suffix.lower())
    if not writer:
        raise ValueError("Elige .xml o .fcpxml.")
    _check_cancel(cancel)
    data = plan(info, document, cuts, marks, shots=shots, cancel=cancel)
    text = writer(data, path.stem)
    _check_cancel(cancel)
    return atomic_write_text(path, text)
