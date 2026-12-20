"""Translate recording, source and sequence clocks for non-rendered timeline interchange."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import editorial_montaje as montage
import editorial_trims as trims
import media_sequence as seq
from editorial_io import atomic_write_text


def rate(value):
    fps = Fraction(str(value or 25))
    for nominal in (24, 30, 60, 120):
        ntsc = Fraction(nominal * 1000, 1001)
        if abs(fps - ntsc) < Fraction(1, 1000):
            return ntsc
    if fps <= 0:
        raise ValueError("Frecuencia de fotogramas inválida.")
    return fps


def frames(seconds, fps):
    return round(Fraction(str(seconds)) * fps)


def spans(info, document=None, cuts=None):
    if document:
        clips = {c["clip_id"]: c for c in document["clips"]}
        for p in montage.flatten(document, gaps=True):
            if p.get("gap"):
                continue
            clip = clips[p["clip_id"]]
            yield (
                p["seq_ini"],
                p["source_ini"],
                p["source_fin"],
                clip.get("camera"),
                clip.get("label"),
            )
    else:
        cursor = 0.0
        for a, b in trims.kept_segments(
            trims.enabled_intervals(cuts), 0, info["duracion"], min_keep=0
        ):
            yield cursor, a, b, None, None
            cursor += b - a


def plan(info, document=None, cuts=None, marks=()):
    fps = rate(info.get("frame_rate") or (info.get("video") or {}).get("fps"))
    camera = info.get("sequence", {}).get("camera", 0)
    rows = seq.tracks(info)
    videos = info.get("videos") or (
        [{"duration": info["duracion"]}] if info["video"] else []
    )
    counts = {"audio": 0, "video": 0}
    for row in rows:
        if seq.is_sequence(row["path"]):
            raise ValueError("El intercambio necesita las rutas originales.")
        kind = row["kind"]
        n = counts[kind]
        counts[kind] += 1
        row["number"] = n
        row["pieces"] = []
        row["source"] = info.get("_sources", {}).get(row["path"], (info,))[0]
        if kind == "video":
            row["start"], row["length"] = seq.timing(row)[0], videos[n]["duration"]
        else:
            p = info["pistas"][n]
            row["start"], row["length"] = p["delta"], p["duracion"]
    markers = []
    end = 0
    for at, a, b, angle, label in spans(info, document, cuts):
        angle = camera if angle is None else angle
        if videos and not 0 <= angle < len(videos):
            raise ValueError("El montaje usa una cámara ausente.")
        end = max(end, frames(at + b - a, fps))
        for mark in marks:
            x = mark.get("t", mark.get("t_ini", 0))
            y = mark.get("t_fin", x)
            if a <= x < b or x < a < y:
                markers.append(
                    (
                        frames(at + max(x, a) - a, fps),
                        frames(at + min(y, b) - a, fps),
                        mark.get("prompt") or mark.get("id") or "Marca",
                    )
                )
        for row in rows:
            left = max(a, row["start"])
            right = min(b, row["start"] + row["length"])
            if right <= left:
                continue
            start = frames(at + left - a, fps)
            stop = frames(at + right - a, fps)
            if stop <= start:
                continue
            offset, scale = seq.timing(row)
            src = max(0, (left - offset) / scale)
            enabled = row["kind"] == "audio" or row["number"] == angle
            row["pieces"].append(
                {
                    "start": start,
                    "end": stop,
                    "in": src,
                    "scale": scale,
                    "enabled": enabled,
                    "name": label or row["label"],
                }
            )
    if not end or not any(row["pieces"] for row in rows):
        raise ValueError("No hay clips activos de un fotograma o más.")
    return {
        "fps": fps,
        "duration": end,
        "tracks": rows,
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


def timecode(parent, fps, tc=None):
    t = node(parent, "timecode")
    add_rate(t, fps)
    node(t, "string", tc or "00:00:00:00")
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
        source = row["source"]
        path = Path(row["path"]).resolve()
        src_rate = rate(
            source.get("frame_rate") or (source.get("video") or {}).get("fps") or fps
        )
        duration = frames(source["duracion"], src_rate)
        for n, p in enumerate(row["pieces"], 1):
            item = node(track, "clipitem", id=f"{row['kind']}-{row['number'] + 1}-{n}")
            node(item, "name", p["name"])
            node(item, "enabled", str(p["enabled"]).upper())
            node(item, "duration", duration)
            add_rate(item, src_rate)
            node(item, "start", p["start"])
            node(item, "end", p["end"])
            first = frames(p["in"], src_rate)
            length = round((p["end"] - p["start"]) * src_rate / fps / p["scale"])
            node(item, "in", first)
            node(item, "out", first + max(1, length))
            if path in files:
                node(item, "file", id=files[path])
            else:
                files[path] = f"file-{len(files) + 1}"
                file = node(item, "file", id=files[path])
                node(file, "name", path.name)
                node(file, "pathurl", path.as_uri())
                add_rate(file, src_rate)
                node(file, "duration", duration)
                timecode(file, src_rate, source.get("timecode"))
                streams = node(file, "media")
                if source["video"]:
                    picture(node(streams, "video"), source["video"], src_rate)
                for i, stream in enumerate(source["pistas"], 1):
                    sound = node(streams, "audio")
                    node(sound, "channelcount", stream["canales"])
                    node(sound, "trackindex", i)
            ref = node(item, "sourcetrack")
            node(ref, "mediatype", row["kind"])
            node(ref, "trackindex", row["stream"] + 1)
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

    def t(f):
        return f"{f * fps.denominator}/{fps.numerator}s"

    root = ET.Element("fcpxml", version="1.9")
    resources = node(root, "resources")
    vid = data["video"]
    node(
        resources,
        "format",
        id="r1",
        frameDuration=t(1),
        width=str(vid.get("display_width", 1920)),
        height=str(vid.get("display_height", 1080)),
    )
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
    for row in data["tracks"]:
        file = Path(row["path"]).resolve()
        source = row["source"]
        if file not in files:
            files[file] = f"r{len(files) + 2}"
            asset = node(
                resources,
                "asset",
                id=files[file],
                name=file.name,
                start="0s",
                duration=t(frames(source["duracion"], fps)),
            )
            if source["video"]:
                asset.attrib.update(hasVideo="1", format="r1")
            if source["pistas"]:
                asset.attrib.update(
                    hasAudio="1",
                    audioSources=str(len(source["pistas"])),
                    audioChannels=str(sum(p["canales"] for p in source["pistas"])),
                )
            node(asset, "media-rep", kind="original-media", src=file.as_uri())
        audio = row["kind"] == "audio"
        lane = (row["number"] + 1) * (-1 if audio else 1)
        for p in row["pieces"]:
            length = p["end"] - p["start"]
            start = frames(p["in"], fps)
            clip = node(
                gap,
                "asset-clip",
                ref=files[file],
                name=p["name"],
                lane=str(lane),
                offset=t(p["start"]),
                start=t(start),
                duration=t(length),
                srcEnable=row["kind"],
                enabled=str(int(p["enabled"])),
            )
            if p["scale"] != 1:
                curve = node(clip, "timeMap")
                node(curve, "timept", time=t(start), value=t(start), interp="linear")
                node(
                    curve,
                    "timept",
                    time=t(start + length),
                    value=t(start + round(length / p["scale"])),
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
                        enabled=str(int(i == row["stream"])),
                    )
                    first = last
    for a, b, title in data["markers"]:
        node(gap, "marker", start=t(a), duration=t(max(1, b - a)), value=str(title))
    return serialize(root)


def write(path, info, document=None, cuts=None, marks=()):
    path = Path(path)
    writer = {".xml": xmeml, ".fcpxml": fcpxml}.get(path.suffix.lower())
    if not writer:
        raise ValueError("Elige .xml o .fcpxml.")
    data = plan(info, document, cuts, marks)
    return atomic_write_text(path, writer(data, path.stem))
