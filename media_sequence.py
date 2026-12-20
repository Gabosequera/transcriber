"""Linked media for the editor. A .tseq is a list of local streams, never a rendered copy."""

from __future__ import annotations

import copy
import json
import math
from fractions import Fraction
from pathlib import Path

from editorial_io import atomic_write_json, digest_json

EXT = ".tseq"
SCHEMA = "transcriptor-sequence/1"


def is_sequence(path):
    return str(path).lower().endswith(EXT)


def tracks(info):
    if not info:
        return []
    if "sequence" in info:
        return copy.deepcopy(info["sequence"]["tracks"])
    path = info["path"]
    rows = []
    if info["video"]:
        rows.append({"kind": "video", "path": path, "stream": 0, "label": Path(path).stem})
    for track in info["pistas"]:
        i = track["idx"]
        suffix = f" · {i + 1}" if len(info["pistas"]) > 1 else ""
        rows.append(
            {"kind": "audio", "path": path, "stream": i, "label": track["titulo"] or Path(path).stem + suffix}
        )
    return rows


def key(row):
    return (row["kind"], str(Path(row["path"]).resolve()), row["stream"])


def timing(row):
    """Map original file time to timeline seconds with offset + time * scale."""
    return row.get("offset", 0.0), row.get("scale", 1.0)


def retime(row, offset, scale):
    """Keep voice examples and protected ranges attached to their original recording."""
    old, speed = timing(row)
    offset, scale = round(offset, 6), round(scale, 10)
    if (old, speed) == (offset, scale):
        return

    def move(pair):
        return [max(0.0, round(offset + (v - old) * scale / speed, 6)) for v in pair]

    if row.get("sample"):
        row["sample"] = move(row["sample"])
    if row.get("protected"):
        row["protected"] = [move(pair) for pair in row["protected"]]
    row.update(offset=offset, scale=scale)


def drift_filters(scale):
    """Correct small recorder clock differences without rounding to whole Hz."""
    if scale == 1:
        return []
    ratio = Fraction(scale).limit_denominator(384000)
    if ratio.numerator == ratio.denominator:
        return []
    mult = max(1, 96000 // ratio.denominator)
    return [f"aresample={ratio.numerator * mult}", f"asetrate={ratio.denominator * mult}", "aresample=48000"]


def read(path):
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    return validate(path, doc)


def validate(path, doc):
    validate_document(doc)
    for row in doc["tracks"]:
        file = Path(row["path"])
        if not file.is_absolute():
            file = path.parent / file
        if not file.is_file():
            raise ValueError(f"No se encuentra un original válido en {file}")
        row["path"] = str(file.resolve())
    return doc


def validate_document(doc):
    """Validate saved metadata before asking to relink files that may be offline."""
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != SCHEMA
        or not isinstance(doc.get("tracks"), list)
        or not doc["tracks"]
    ):
        raise ValueError("Secuencia de Transcriptor no válida.")
    for row in doc["tracks"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("path"), str)
            or not isinstance(row.get("label"), str)
            or row.get("kind") not in ("video", "audio")
            or type(row.get("stream")) is not int
            or row["stream"] < 0
        ):
            raise ValueError("Referencia de pista no válida.")
        offset, scale = timing(row)
        if (
            not all(
                type(t) in (int, float) and math.isfinite(t)
                for t in (offset, scale, row.get("source_delta", 0))
            )
            or offset < 0
            or not 0.99 <= scale <= 1.01
        ):
            raise ValueError("Posición o reloj de pista no válido.")
        if is_sequence(row["path"]):
            raise ValueError("La pista debe vincular un original.")
    empty = doc.get("empty", [])
    if not isinstance(empty, list) or any(k not in ("video", "audio") for k in empty):
        raise ValueError("Lista de pistas vacías no válida.")
    cameras = sum(r["kind"] == "video" for r in doc["tracks"])
    if type(doc.get("camera")) is not int or not 0 <= doc["camera"] < max(1, cameras):
        raise ValueError("La cámara elegida no existe.")
    return doc


def collect(paths, existing=(), kind=None, cancel=None):
    """Append unseen streams in selection order. Validate the entire batch before publishing."""
    import medios

    result = copy.deepcopy(list(existing))
    seen = {key(row) for row in result}
    for path in paths:
        if cancel and cancel.is_set():
            raise InterruptedError("Importación cancelada.")
        path = Path(path).resolve()
        if is_sequence(path):
            raise ValueError("Usa Abrir secuencia para cargar un archivo .tseq por separado.")
        source = medios.inspeccionar(path)
        additions = [r for r in tracks(source) if not kind or r["kind"] == kind]
        if not additions or source["duracion"] <= 0:
            raise ValueError(f"{path.name} no contiene una pista de {kind or 'audio o video'} válida.")
        for row in additions:
            identifier = key(row)
            if identifier in seen:
                continue
            seen.add(identifier)
            if row["kind"] == "audio":
                row["voice"] = not source["video"] or not any(r["kind"] == "audio" for r in result)
            result.append(row)
    if len(result) == len(existing):
        raise ValueError("Esas pistas ya están en la secuencia.")
    return result


def publish(rows, folder, name, camera=0, *, embeddings=True, empty=None):
    """Keep each structural edit as a recoverable sequence with its own project."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(1, 10000):
        path = folder / (f"{name} {index:02d}" + EXT)
        if path.with_suffix("").exists() or path.with_suffix(".marcas.json").exists():
            continue
        try:
            path.touch(exist_ok=False)
        except FileExistsError:
            continue
        try:
            doc = {
                "schema": SCHEMA,
                "tracks": rows,
                "camera": camera,
                "embeddings": embeddings,
                "empty": empty or [],
            }
            atomic_write_json(path, doc)
            data = inspect(path)
            atomic_write_json(path, data["sequence"])
            return path, data
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    raise ValueError("Elige otra carpeta para la secuencia.")


def inspect(path):
    return compose(path, read(path))


def compose(path, doc, *, cached=None):
    """Build a new timebase from immutable stream inventories when only positions change."""
    import medios

    doc = validate(Path(path), copy.deepcopy(doc))
    sources = (cached or {}).get("_sources", {})
    files = {}
    fingerprints = {}
    audio, videos = [], []
    end = 0.0
    for row in doc["tracks"]:
        file = row["path"]
        if file not in files:
            stat = Path(file).stat()
            previous = sources.get(file)
            if previous and (previous[0]["size"], previous[0]["mtime_ns"]) == (stat.st_size, stat.st_mtime_ns):
                files[file], fingerprints[file] = previous
            else:
                files[file] = medios.inspeccionar(file)
                fingerprints[file] = medios.fingerprint(file, files[file])
        source = files[file]
        idx = row["stream"]
        offset, scale = timing(row)
        if row["kind"] == "video":
            if idx or not source["video"]:
                raise ValueError("No se encuentra la imagen de " + file)
            videos.append(
                {
                    "path": file,
                    "label": row["label"],
                    "duration": source["duracion"] * scale,
                    "offset": offset,
                    "scale": scale,
                    "has_audio": bool(source["pistas"]),
                    "video": source["video"],
                }
            )
            end = max(end, offset + source["duracion"] * scale)
        else:
            if idx >= len(source["pistas"]):
                raise ValueError(f"Falta la pista {idx + 1} en {file}.")
            p = source["pistas"][idx]
            row["source_delta"] = p["delta"]
            delta = offset + p["delta"] * scale
            audio.append(
                dict(
                    p,
                    idx=len(audio),
                    titulo=row["label"],
                    source_path=file,
                    source_index=idx,
                    source_fp=fingerprints[file],
                    source_duration=p["duracion"],
                    offset=offset,
                    scale=scale,
                    delta=delta,
                    duracion=p["duracion"] * scale,
                )
            )
            end = max(end, p["duracion"] * scale + delta)
    camera = doc["camera"]
    doc["duration"] = end
    selected = videos[camera] if videos else None
    # Switching the program monitor or changing text must not invalidate speech and marks.
    ids = [
        (
            r["kind"],
            r["stream"],
            fingerprints[r["path"]]["hash_muestreado"],
            fingerprints[r["path"]]["inventario_sha256"],
        )
        for r in doc["tracks"]
    ]
    # Preserve the original identity of pre-sync .tseq projects at zero.
    if any(timing(r) != (0, 1) for r in doc["tracks"]):
        ids.append(["timing", [timing(r) for r in doc["tracks"]]])
    fp = {
        "size": sum(f["size"] for f in fingerprints.values()),
        "mtime_ns": max(f["mtime_ns"] for f in fingerprints.values()),
        "hash_muestreado": digest_json([SCHEMA, ids]),
        "inventario_sha256": digest_json([ids, end]),
    }
    return {
        "path": str(path),
        "size": fp["size"],
        "mtime_ns": fp["mtime_ns"],
        "duracion": end,
        "t0": 0.0,
        "video": selected["video"] if selected else None,
        "video_path": selected["path"] if selected else None,
        "frame_rate": files[selected["path"]].get("frame_rate") if selected else None,
        "videos": videos,
        "pistas": audio,
        "sequence": doc,
        "sequence_fp": fp,
        "_sources": {file: (source, fingerprints[file]) for file, source in files.items()},
    }


def audio_refs(path):
    return [(row["path"], row["stream"]) for row in read(path)["tracks"] if row["kind"] == "audio"]


def input_args(rows, start=0.0, duration=None):
    """Seek each file at the local time of the requested timeline window."""
    args, inputs, streams = [], {}, []
    for row in rows:
        offset, scale = timing(row)
        seek = max(0.0, (start - offset) / scale)
        key = (row["path"], seek, scale)
        if key not in inputs:
            inputs[key] = len(inputs)
            if seek:
                args += ["-ss", f"{seek:.8f}"]
            if duration is not None:
                args += ["-t", f"{duration / scale:.8f}"]
            args += ["-i", row["path"]]
        streams.append(f"{inputs[key]}:{row['kind'][0]}:{row['stream']}")
    return args, streams


def audio_filter(row, start, duration):
    offset, scale = timing(row)
    delay = offset + row.get("source_delta", 0) * scale - start
    filters = ["asetpts=PTS-STARTPTS", *drift_filters(scale)]
    if delay > 0:
        if scale == 1:
            filters.append("aresample=48000")
        filters.append(f"adelay={round(min(duration, delay) * 48000)}S:all=1")
    # A stream may have ended before the seek, or may not have started yet.
    filters.extend([f"apad=whole_dur={duration:.8f}", f"atrim=duration={duration:.8f}"])
    return ",".join(filters)


def mix(path, active, t, speed):
    doc = read(path)
    audio = [r for r in doc["tracks"] if r["kind"] == "audio"]
    rows = [audio[i] for i in active]
    start = max(0.0, t)
    remaining = max(0.0, float(doc["duration"]) - start)
    args, streams = input_args(rows, start)
    cmd = ["ffmpeg", "-v", "error", "-nostdin", *args]
    filters = [audio_filter(r, start, remaining) for r in rows]
    tail = "," + speed if speed else ""
    if len(streams) == 1:
        cmd += ["-map", streams[0], "-af", filters[0] + tail]
    else:
        prefix = [f"[{s}]{f}[mic{i}]" for i, (s, f) in enumerate(zip(streams, filters))]
        graph = (
            "".join(f"[mic{i}]" for i in range(len(rows)))
            + f"amix=inputs={len(rows)}:normalize=1"
            + tail
            + "[out]"
        )
        cmd += ["-filter_complex", ";".join(prefix + [graph]), "-map", "[out]"]
    return cmd + ["-f", "wav", "-"]


def export_inputs(info, start, duration, script=None, *, cameras=None):
    """Build a synchronized window before splitting into the exported cuts."""
    doc = info["sequence"]
    rows = [r for r in doc["tracks"] if r["kind"] == "audio"]
    angles = []
    if info["video"]:
        video_rows = [r for r in doc["tracks"] if r["kind"] == "video"]
        angles = list(dict.fromkeys(cameras or [doc["camera"]]))
        if any(type(i) is not int or not 0 <= i < len(video_rows) for i in angles):
            raise ValueError("El montaje usa una cámara ausente.")
        rows = [video_rows[i] for i in angles] + rows
    args, streams = input_args(rows, start, duration)
    if script is None:
        if any(timing(row) != (0, 1) for row in rows):
            raise ValueError("Para conservar la sincronía elige un formato con recodificación.")
        return args + [part for stream in streams for part in ("-map", stream)]
    graph = script.read_text(encoding="utf-8")
    prefix = []
    for pos, (row, stream) in enumerate(zip(rows, streams)):
        kind = row["kind"][0]
        idx = pos if kind == "v" else pos - len(angles)
        tag = f"linked{pos}"
        graph = graph.replace(f"[0:{kind}:{idx}]", f"[{tag}]")
        if kind == "v":
            offset, scale = timing(row)
            v = info["videos"][angles[pos]]
            target = info["video"]
            rate = info.get("frame_rate") or target.get("fps") or 25
            width, height = target["display_width"], target["display_height"]
            delay = min(duration, max(0.0, offset - start))
            if start >= offset + v["duration"] or delay >= duration:
                filters = f"color=black:s={width}x{height}:r={rate}:d={duration:.8f}"
            else:
                filters = f"[{stream}]settb=AVTB,setpts=(PTS-STARTPTS)*{scale:.10f}"
                if scale != 1 or offset or cameras:
                    filters += f",fps={rate}"
                if cameras:
                    filters += (f",scale={width}:{height}:force_original_aspect_ratio=decrease,"
                                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
                filters += f",tpad=start_duration={delay:.8f}:stop_duration={duration:.8f},trim=duration={duration:.8f}"
        else:
            filters = f"[{stream}]" + audio_filter(row, start, duration)
        prefix.append(f"{filters}[{tag}]")
    script.write_text(";\n".join(prefix + [graph]), encoding="utf-8")
    return args
