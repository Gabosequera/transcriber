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
    # The end of a stretch and the start of the next one are the same instant added up in two ways.
    # Without the six decimals, half a frame would fall on a different side in each.
    return round(Fraction(str(round(seconds, 6))) * fps)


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


def visible(angles, recorded, fps, default):
    """[(start, end, camera)] in frames, with one camera on each frame and no useless changes.

    `angles` are the chosen cameras in order and `recorded` the ranges where each one has picture.
    A camera without picture gives way to its neighbours first, so that a frame of difference
    between a shot and its file is not seen as a flash of a third camera."""
    steady = []
    for ranges in recorded:
        # Between two files, another camera for an instant would be a flash. It stays a second.
        steady.append([(min(stop, start + round(fps)) if before and 0 < start - before[1] < fps else start, stop)
                       for before, (start, stop) in zip([None, *ranges], ranges)])
    first, last = angles[0][0], angles[-1][1]
    ends = [start for start, *_ in angles[1:]] + [last]
    # What is left of a shot next to a cut can be a single frame. The shot beside it takes it.
    angles = [(a, b, n) for (a, _, n), b in zip(angles, ends) if b - a > 1] or [(first, last, angles[0][2])]
    result = []
    for i, (start, _, camera) in enumerate(angles):
        start, end = start if i else first, angles[i + 1][0] if i + 1 < len(angles) else last
        near = [n for *_, n in angles[i + 1:i + 2]] + [default, *range(len(recorded))]
        edges = {t for ranges in (*steady, *recorded) for pair in ranges for t in pair if start < t < end}
        points = [start, *sorted(edges), end] if end > start else []
        for a, b in zip(points, points[1:]):
            def seen(ranges):
                return any(x <= a and b <= y for x, y in ranges)
            now = [n for *_, n in result[-1:]]
            options = [camera, *now, *near]
            # The camera on screen does not wait, and one that has just come back is better than black.
            ready = [n for n in options if seen(steady[n]) or n in now and seen(recorded[n])]
            chosen = [*ready, *(n for n in options if seen(recorded[n])), camera][0]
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


def frame_rate(info):
    return rate(info.get("frame_rate") or (info.get("video") or {}).get("fps"))


def _videos(info):
    return info.get("videos") or ([{"duration": info["duracion"]}] if info["video"] else [])


def _lanes(info, fps, origin=0):
    """One lane per camera and per microphone. A camera split across files fills a single lane.

    Its times count from `origin`, in seconds of Fuente."""
    rows = seq.tracks(info)
    if any(seq.is_sequence(row["path"]) for row in rows):
        raise ValueError("El intercambio necesita las rutas originales.")
    cameras, videos = seq.cameras(rows), _videos(info)

    def clip(row, start, end):
        # Half a frame goes up, as in the padding with which the render places each file.
        first, last = (math.floor(Fraction(str(round(t - origin, 6))) * fps + Fraction(1, 2)) for t in (start, end))
        return dict(row, start=start - origin, stop=end - origin, first=first, last=last,
                    source=info.get("_sources", {}).get(row["path"], (info,))[0])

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
    return lanes


def _placed(lanes, at, a, b, frame):
    """[(lane, file, start, end)] in frames of what each track has recorded in a stretch.

    A file starts and ends on its frame of Fuente, which is where the render has it. Rounding it on the
    clock of the program could leave a frame that only one of them shows."""
    begin, end = frame(at), frame(at + b - a)
    shift = begin - frame(a)
    placed = []
    for lane in lanes:
        for row in lane["clips"]:
            # Cuts and the program are measured in milliseconds, so a file as long as the program reaches its end.
            if row["start"] > b - .001:
                continue
            start = max(begin, row["first"] + shift)
            stop = end if row["stop"] > b - .001 else min(end, row["last"] + shift)
            if stop > start:
                placed.append((lane, row, start, stop))
    return placed


def _on_air(angles, placed, count, fps, camera):
    """The chosen cameras of a stretch, resolved with the pictures there really are."""
    recorded = [[] for _ in range(count)]
    for lane, _, start, stop in placed:
        if lane["kind"] == "video":
            recorded[lane["number"]].append((start, stop))
    return visible(angles, recorded, fps, camera)


class Program:
    """What some cuts leave, with the same stretches and cameras as its XML.

    The cameras of a stretch are resolved when it is asked for, so that watching one does not wait for
    the rest."""

    def __init__(self, info, cuts):
        self.stretches = [(at, a, b) for at, a, b, *_ in spans(info, None, cuts)]
        self.info, self.fps = info, frame_rate(info)
        self.camera, self.count = info.get("sequence", {}).get("camera", 0), len(_videos(info))
        self.lanes = None

    def on_air(self, index, track):
        """[(start, end, camera)] of a stretch in seconds of Fuente, for an `editorial_angles.Track`."""
        at, a, b = self.stretches[index]
        if self.lanes is None:
            self.lanes = [lane for lane in _lanes(self.info, self.fps) if lane["kind"] == "video"]

        def frame(t):
            return frames(t, self.fps)
        angles = [(frame(at + x - a), frame(at + y - a), self.camera if n is None else n)
                  for x, y, n in editorial_angles.split(track.between(a, b), a, b)]
        rows = _on_air(angles, _placed(self.lanes, at, a, b, frame), self.count, self.fps, self.camera)
        rows = rows or angles[:1]  # Less than a frame does not reach the XML, but the monitor goes through it.
        edges = [a, *(min(b, max(a, a + float(x / self.fps) - at)) for x, *_ in rows[1:]), b]
        return [(x, y, n) for x, y, (*_, n) in zip(edges, edges[1:], rows)]


def plan(info, document=None, cuts=None, marks=(), *, shots=(), cancel=None):
    """Clips of every track in frames of the sequence. `shots` choose the camera on screen, and the
    rest stay in place but disabled, so any change can still be corrected by hand in the editor."""
    fps = frame_rate(info)
    camera = info.get("sequence", {}).get("camera", 0)
    videos, lanes = _videos(info), _lanes(info, fps)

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
        placed = _placed(lanes, at, a, b, frame)
        if shots and videos:
            angles = _on_air(angles, placed, len(videos), fps, camera)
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


def recorded_timecode(source, fps):
    """Label of a file. A variable camera counts it in the rate it declares, not in the grid of its average,
    so a label that does not fit there is left out: the cuts do not depend on it."""
    tc = source.get("timecode")
    try:
        source_origin(tc, fps)
    except ValueError:
        if rate((source.get("video") or {}).get("fps") or fps) == fps:
            raise
        return None
    return tc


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


def fill(video, frame):
    """Scale that covers the frame, in percent of the clip's own size, which is how Premiere measures it."""
    width, height = video.get("display_width", 1920), video.get("display_height", 1080)
    return 100 * max(frame["display_width"] / width, frame["display_height"] / height)


def fit(video, frame):
    """Scale that shows the whole clip in the frame, which is how the monitor and the render place it."""
    return 100 * min(frame.get("display_width", 1920) / video.get("display_width", 1920),
                     frame.get("display_height", 1080) / video.get("display_height", 1080))


def _motion(item, scale):
    """The clip centred at that scale, as an adjustable Motion instead of a rendered crop."""
    effect = node(node(item, "filter"), "effect")
    for tag, val in (("name", "Basic Motion"), ("effectid", "basic"), ("effectcategory", "motion"),
                     ("effecttype", "motion"), ("mediatype", "video")):
        node(effect, tag, val)
    for tag, title in (("scale", "Scale"), ("rotation", "Rotation"), ("center", "Center")):
        param = node(effect, "parameter")
        node(param, "parameterid", tag)
        node(param, "name", title)
        if tag == "center":  # Measured from the middle of the frame.
            value = node(param, "value")
            node(value, "horiz", 0)
            node(value, "vert", 0)
        else:
            for limit, val in zip(("valuemin", "valuemax"), (0, 1000) if tag == "scale" else (-8640, 8640)):
                node(param, limit, val)
            node(param, "value", f"{scale:.6f}" if tag == "scale" else 0)


def xmeml(data, name):
    root = ET.Element("xmeml", version="5")
    _sequence(root, data, name, {})
    return serialize(root)


def _width(piece, stream=None):
    """How many channels that audio track of the file has."""
    return max(1, piece["source"]["pistas"][piece["stream"] if stream is None else stream].get("canales") or 1)


def _channels(rows):
    """(track, channel, whether it is half of a stereo one): this format wants a track for each channel."""
    for row in rows:
        widths = {_width(p) for p in row["pieces"]} if row["kind"] == "audio" else {1}
        for channel in range(max(widths, default=1)):
            yield row, channel, widths == {2}


def _sequence(parent, data, name, files, *, number=1, prefix="", frame=None):
    """One sequence under `parent`. `files` holds the media already defined in the document, and
    `frame` is another picture size, which every clip has to fill. Without it they fit the main camera."""
    fps = data["fps"]
    sequence = node(parent, "sequence", id=f"sequence-{number}")
    node(sequence, "name", name)
    node(sequence, "duration", data["duration"])
    add_rate(sequence, fps)
    timecode(sequence, fps)
    media = node(sequence, "media")
    video = node(media, "video")
    picture(node(video, "format"), frame or data["video"], fps)
    audio = node(media, "audio")
    node(audio, "numOutputChannels", 2)
    sample = node(node(audio, "format"), "samplecharacteristics")
    node(sample, "depth", 24)
    node(sample, "samplerate", 48000)
    for row, channel, stereo in _channels(data["tracks"]):
        is_video = row["kind"] == "video"
        track = node(video if is_video else audio, "track")
        if stereo:  # Premiere joins the two halves in one stereo track. Other editors ignore this.
            track.attrib.update(currentExplodedTrackIndex=str(channel), totalExplodedTrackCount="2", premiereTrackType="Stereo")
        for n, p in enumerate(row["pieces"], 1):
            source = p["source"]
            if not is_video and channel >= _width(p):
                continue
            path = Path(p["path"]).resolve()
            src_rate = rate(
                source.get("frame_rate") or (source.get("video") or {}).get("fps") or fps
            )
            # Premiere reads a clip's in and out on the clock of the sequence, whatever rate the
            # clip declares. On that same clock every editor agrees. Only the file keeps its own.
            total = math.ceil(Fraction(str(source["duracion"])) * fps)
            item = node(track, "clipitem", id=f"{prefix}{row['kind']}-{row['number'] + 1}-{n}" + f"-{channel + 1}" * bool(channel))
            if stereo:
                item.set("premiereChannelType", "stereo")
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
                timecode(file, src_rate, recorded_timecode(source, src_rate))
                streams = node(file, "media")
                if source["video"]:
                    picture(node(streams, "video"), source["video"], src_rate)
                # Premiere only finds the first channel of a wider track unless each one is described apart.
                sounds = [(stream, width) for stream in source["pistas"] for width in (
                    [stream["canales"]] if stream["canales"] <= 2 else [1] * stream["canales"])]
                for i, (stream, width) in enumerate(sounds, 1):
                    sound = node(streams, "audio")
                    if stream.get("sample_rate"):
                        node(node(sound, "samplecharacteristics"), "samplerate", stream["sample_rate"])
                    node(sound, "channelcount", width)
                    node(sound, "trackindex", i)
            ref = node(item, "sourcetrack")
            node(ref, "mediatype", row["kind"])
            # In a file with several tracks this counts channels, not tracks.
            before = 0 if is_video else sum(_width(p, i) for i in range(p["stream"]))
            node(ref, "trackindex", p["stream"] + 1 if is_video else before + channel + 1)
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
            if is_video:
                size = source.get("video") or {}
                scale = fill(size, frame) if frame else fit(size, data["video"])
                if frame or round(scale, 6) != 100:  # A camera of another size does not adjust itself in Premiere.
                    _motion(item, scale)
        node(track, "enabled", "TRUE")
        node(track, "locked", "FALSE")
    for a, b, title in data["markers"]:
        marker = node(sequence, "marker")
        node(marker, "name", title)
        node(marker, "in", a)
        node(marker, "out", b if b > a else -1)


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
    labels = {file: recorded_timecode(source, clocks[file]) for file, source in sources.items()}
    for file, source in sources.items():
        clock = clocks[file]
        origin = source_origin(labels[file], clock)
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
            origin = source_origin(labels[file], clock)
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
                tcFormat="DF" if ";" in (labels[file] or "") else "NDF",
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


# 9:16 at the usual delivery size: a 1080p camera is enlarged once, here, and a 4K one keeps its detail.
VERTICAL = {"display_width": 1080, "display_height": 1920}


def write_many(path, info, sequences, *, vertical=False, cancel=None):
    """One XML with a sequence for each {"name", "document", "shots", "marks"}, ready to import at once.

    With `vertical` the sequences are 9:16 and each clip is scaled to fill the height, centred."""
    path = Path(path)
    if path.suffix.lower() != ".xml":
        raise ValueError("Varias secuencias juntas necesitan un archivo .xml.")
    sequences = list(sequences)
    if not sequences:
        raise ValueError("No hay secuencias que exportar.")
    root = ET.Element("xmeml", version="5")
    project = node(root, "project")
    node(project, "name", path.stem)
    children = node(project, "children")
    files = {}
    for number, row in enumerate(sequences, 1):
        _check_cancel(cancel)
        data = plan(info, row["document"], None, row.get("marks") or (),
                    shots=row.get("shots") or (), cancel=cancel)
        _sequence(children, data, row["name"], files, number=number, prefix=f"s{number}-",
                  frame=VERTICAL if vertical else None)
    text = serialize(root)
    _check_cancel(cancel)
    return atomic_write_text(path, text)
