"""Linked media for the editor. A .tseq is a list of local streams, never a rendered copy."""

from __future__ import annotations

import copy
import json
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


def read(path):
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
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
        file = Path(row["path"])
        if not file.is_absolute():
            file = path.parent / file
        if is_sequence(file) or not file.is_file():
            raise ValueError(f"No se encuentra un original válido en {file}")
        row["path"] = str(file.resolve())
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
    import medios

    doc = read(path)
    files = {}
    fingerprints = {}
    audio, videos = [], []
    end = 0.0
    for row in doc["tracks"]:
        file = row["path"]
        if file not in files:
            files[file] = medios.inspeccionar(file)
            fingerprints[file] = medios.fingerprint(file, files[file])
        source = files[file]
        idx = row["stream"]
        if row["kind"] == "video":
            if idx or not source["video"]:
                raise ValueError("No se encuentra la imagen de " + file)
            videos.append(
                {
                    "path": file,
                    "label": row["label"],
                    "duration": source["duracion"],
                    "video": source["video"],
                }
            )
            end = max(end, source["duracion"])
        else:
            if idx >= len(source["pistas"]):
                raise ValueError(f"Falta la pista {idx + 1} en {file}.")
            p = source["pistas"][idx]
            audio.append(dict(p, idx=len(audio), titulo=row["label"], source_path=file, source_index=idx))
            end = max(end, p["duracion"] + p["delta"])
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
        "videos": videos,
        "pistas": audio,
        "sequence": doc,
        "sequence_fp": fp,
    }


def audio_refs(path):
    return [(row["path"], row["stream"]) for row in read(path)["tracks"] if row["kind"] == "audio"]


def input_args(refs, start=0.0, duration=None):
    """Open each original once. Return matching stream specifiers in track order."""
    args, inputs, streams = [], {}, []
    for path, kind, stream in refs:
        if path not in inputs:
            inputs[path] = len(inputs)
            if start > 0:
                args += ["-ss", f"{start:.6f}"]
            if duration is not None:
                args += ["-t", f"{duration:.6f}"]
            args += ["-i", path]
        streams.append(f"{inputs[path]}:{kind}:{stream}")
    return args, streams


def mix(path, active, t, speed):
    doc = read(path)
    audio = [(r["path"], r["stream"]) for r in doc["tracks"] if r["kind"] == "audio"]
    # Keep the clock running through silent tails, including when a short mic is soloed.
    remaining = max(0.0, float(doc.get("duration", 0)) - max(0.0, t))
    filters = ",".join(f for f in (f"apad=whole_dur={remaining:.6f}" if remaining else "", speed) if f)
    args, streams = input_args([(audio[i][0], "a", audio[i][1]) for i in active], max(0.0, t))
    cmd = ["ffmpeg", "-v", "error", "-nostdin", *args]
    if len(streams) == 1:
        cmd += ["-map", streams[0]]
        if filters:
            cmd += ["-af", filters]
    else:
        graph = "".join(f"[{s}]" for s in streams) + f"amix=inputs={len(streams)}:normalize=1"
        cmd += ["-filter_complex", graph + ("," + filters if filters else "") + "[out]", "-map", "[out]"]
    return cmd + ["-f", "wav", "-"]


def export_inputs(info, start, duration, script=None):
    """Map linked streams to the existing trim/concat graph, or stream-copy them."""
    refs = []
    if info["video"]:
        refs.append((info["video_path"], "v", 0))
    refs.extend((p["source_path"], "a", p["source_index"]) for p in info["pistas"])
    args, streams = input_args(refs, start, duration)
    if script is None:
        return args + [part for stream in streams for part in ("-map", stream)]
    graph = script.read_text(encoding="utf-8")
    prefix = []
    for pos, (ref, stream) in enumerate(zip(refs, streams)):
        kind = ref[1]
        idx = 0 if kind == "v" else pos - int(bool(info["video"]))
        tag = f"linked{pos}"
        graph = graph.replace(f"[0:{kind}:{idx}]", f"[{tag}]")
        pad = "tpad=stop_mode=add:stop_duration" if kind == "v" else "apad=whole_dur"
        prefix.append(f"[{stream}]{pad}={duration:.6f}[{tag}]")
    script.write_text(";\n".join(prefix + [graph]), encoding="utf-8")
    return args
