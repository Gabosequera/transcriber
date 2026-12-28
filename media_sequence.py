"""Linked media for the editor. A .tseq is a list of local streams, never a rendered copy."""

from __future__ import annotations

import copy
import json
import math
import uuid
from fractions import Fraction
from pathlib import Path

from editorial_io import atomic_write_json, digest_json, make_folder

EXT = ".tseq"
SCHEMA = "transcriptor-sequence/1"
JOIN_GAP = 1.0  # s. Hueco máximo entre dos archivos de una misma toma partida por la cámara.
HOLD = 0.05  # s. Hueco que se cubre con la imagen anterior, poco más de un fotograma.
SOUND = (".wav", ".flac", ".aif", ".aiff", ".m4a", ".mp3", ".ogg", ".opus", ".mka", ".aac", ".caf", ".wma")
PICTURE = (".mp4", ".mov", ".mkv", ".mxf", ".webm", ".avi", ".m4v", ".mts", ".m2ts")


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


def cameras(rows):
    """Row indices of each camera. A take split across files is a single camera."""
    groups = {}
    for i, row in enumerate(rows):
        if row["kind"] == "video":
            groups.setdefault(row.get("group") or i, []).append(i)
    return list(groups.values())


def camera_index(rows, path):
    """Camera that shows a file, or the first one if the file is not on the timeline."""
    return next((n for n, group in enumerate(cameras(rows)) if any(rows[i]["path"] == path for i in group)), 0)


def _loose(source):
    """A recording of sound alone. The cover of an audio file does not make it a camera."""
    return bool(source["pistas"]) and (not source["video"] or Path(source["path"]).suffix.lower() in SOUND)


def microphones(rows):
    """Files that are on the timeline only for their sound."""
    pictures = {r["path"] for r in rows if r["kind"] == "video"}
    return {r["path"] for r in rows if r["kind"] == "audio"} - pictures


def without_guides(rows):
    """With microphones around, the sound of a camera only helps to place it and stops being a track."""
    mics = microphones(rows)
    return [r for r in rows if r["kind"] == "video" or r["path"] in mics] if mics else rows


def take(rows, path):
    """The files of a camera whose recorder split them, or only this one."""
    groups = ({rows[i]["path"] for i in group} for group in cameras(rows))
    return next((files for files in groups if path in files), {path})


def unheard(rows):
    """The only voice, if it is the first track of a video and nobody has looked at what the others have.

    Importing marks just that one. A choice of the editor and a comparison leave another mark."""
    sound = [r for r in rows if r["kind"] == "audio"]
    voices = [r for r in sound if r.get("voice")]
    if len(voices) != 1 or voices[0]["stream"]:
        return None
    files = take(rows, voices[0]["path"])
    known = ["repeats" in r or bool(r.get("focus")) for r in sound if r["path"] in files]
    return voices[0] if len(known) > 1 and not any(known) else None


def mark_voices(rows, path, *streams, repeats=()):
    """The sound of one camera is the voice, along every file of its take.

    With one person in each of its `streams`, they are compared like loose microphones. The tracks of `repeats` only
    have what those already say, and the rest of the camera has another sound, such as music."""
    files = take(rows, path)
    for row in rows:
        if row["kind"] == "audio":
            row["voice"] = row["path"] in files and row["stream"] in streams
            if row["voice"] and len(streams) > 1:
                row["focus"] = True
            elif row["path"] in files and not row["voice"]:
                row["repeats"] = row["stream"] in repeats


def lead_voice(rows, path, *streams, repeats=()):
    """Without microphones, one camera has the voices and the episode starts with it.

    More than one voice was a choice of the editor and stays, and so was unmarking one that had been compared."""
    sound = [r for r in rows if r["kind"] == "audio"]
    voices = sum(bool(r.get("voice")) for r in sound)
    if not voices or voices == 1 and not any(r.get("focus") and not r.get("voice") for r in sound):
        mark_voices(rows, path, *streams, repeats=repeats)
    files = take(rows, path)
    start = min(timing(r)[0] for r in rows if r["path"] in files)
    for row in rows:
        retime(row, timing(row)[0] - start, timing(row)[1])
    return rows


def spans(parts, hold=HOLD):
    """(part, start, end) without overlaps. A gap up to `hold` keeps the previous picture."""
    result = []
    for part, following in zip(parts, [*parts[1:], None]):
        end = part["offset"] + part["duration"]
        if following and following["offset"] - end <= hold:
            end = following["offset"]
        result.append((part, part["offset"], end))
    return result


def locate(camera, t):
    """(part, local time) of the picture at `t`. None while the camera is not recording."""
    for part, start, end in spans(camera["parts"]):
        if start <= t < end:
            # Seeking inside the last frame of a file finds nothing, so that frame is held.
            return part, max(0.0, min(t - start, part["duration"] - part.get("lead", 0.0) - HOLD)) / part["scale"]
    return None


def _take(source):
    """What cannot change between two files of the same take."""
    video, sound = source["video"], source["pistas"]
    keys = ("codec", "width", "height", "rotacion", "fps", "pix_fmt")
    return [video.get(k) for k in keys], [(p["codec"], p["canales"], p["sample_rate"]) for p in sound]


def join_splits(rows, sources, synced):
    """Give one camera to the files that a recorder split mid-take.

    Only clocks measured from sound count: same format, and each file starts where the
    previous one ends. A camera the editor separated by hand (group False) stays apart."""
    clips = [r for r in rows if r["kind"] == "video" and r["path"] in synced and r.get("group") is not False]
    joins = []
    for i, row in enumerate(clips):
        offset, scale = timing(row)
        end = offset + sources[row["path"]]["duracion"] * scale
        for j, following in enumerate(clips):
            gap = timing(following)[0] - end
            if i != j and -HOLD <= gap <= JOIN_GAP and _take(sources[following["path"]]) == _take(sources[row["path"]]):
                joins.append((abs(gap), i, j))
    # Two cameras of the same model may split almost together. The tightest joins go first.
    ended, started = set(), set()
    for _, i, j in sorted(joins):
        if i in ended or j in started:
            continue
        ended.add(i)
        started.add(j)
        names = {clips[i].get("group"), clips[j].get("group")} - {None}
        group = min(names) if names else "cam-" + uuid.uuid4().hex[:8]
        for row in clips:
            if row is clips[i] or row is clips[j] or row.get("group") in names:
                row["group"] = group
    return rows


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


def read(path, *, offline=False):
    """With `offline`, for those who only need to know which originals it has, their disk may be disconnected."""
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    return validate(path, doc, offline=offline)


def validate(path, doc, *, offline=False):
    validate_document(doc)
    for row in doc["tracks"]:
        file = Path(row["path"])
        if not file.is_absolute():
            file = path.parent / file
        if not offline and not file.is_file():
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
    # A transcribed episode keeps its origin and length. Cameras that started earlier are
    # placed before zero instead of pushing words, cuts and marks.
    program = doc.get("program")
    if program is not None and (type(program) not in (int, float) or not math.isfinite(program) or program <= 0):
        raise ValueError("Duración del programa no válida.")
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
            or (offset < 0 and program is None)
            or not 0.99 <= scale <= 1.01
        ):
            raise ValueError("Posición o reloj de pista no válido.")
        if is_sequence(row["path"]):
            raise ValueError("La pista debe vincular un original.")
        if row.get("group") not in (None, False) and not isinstance(row["group"], str):
            raise ValueError("Grupo de cámara no válido.")
    empty = doc.get("empty", [])
    if not isinstance(empty, list) or any(k not in ("video", "audio") for k in empty):
        raise ValueError("Lista de pistas vacías no válida.")
    count = len(cameras(doc["tracks"]))
    if type(doc.get("camera")) is not int or not 0 <= doc["camera"] < max(1, count):
        raise ValueError("La cámara elegida no existe.")
    return doc


def sift(paths, cancel=None):
    """(recordings, the rest). Notes, covers and hidden files come along when a whole folder is selected."""
    import medios

    media, ignored = [], []
    for path in map(Path, paths):
        if cancel and cancel.is_set():
            raise InterruptedError("Importación cancelada.")
        valid = not path.name.startswith(".")
        if valid and path.suffix.lower() not in (*SOUND, *PICTURE, EXT):
            try:
                valid = bool(medios.inspeccionar(path)["pistas"])
            except (RuntimeError, OSError, ValueError):
                valid = False
        (media if valid else ignored).append(path)
    return media, ignored


def copies(paths, cancel=None):
    """{copy: original} among files with the same content, such as the backup of a card."""
    block, sizes, result = 1 << 22, {}, {}

    def same(one, two, size):
        # Two microphones that are silent at times may match in a few samples. A long video is
        # compared at a thousand points, up to 4 GB.
        with open(one, "rb") as a, open(two, "rb") as b:
            for at in range(0, size, max(block, size >> 10)):
                if cancel and cancel.is_set():
                    raise InterruptedError("Importación cancelada.")
                a.seek(at)
                b.seek(at)
                if a.read(block) != b.read(block):
                    return False
        return True

    for path in paths:
        try:
            size = Path(path).stat().st_size
            alike = sizes.setdefault(size, [])
            original = next((other for other in alike if same(other, path, size)), None)
        except OSError:
            continue  # Whoever reads it explains the problem.
        if original is None:
            alike.append(path)
        else:
            result[path] = original
    return result


def tell_apart(rows, added):
    """Name the `added` voices that would be called like another one, as with two recorders that number their files alike.

    The file or its nearest folder with a different name says whose each one is, or else a number."""
    names = {}
    for row in rows:
        if row["kind"] == "audio":
            names.setdefault(row["label"].strip(), []).append(row)
    for label, group in names.items():
        places = list(zip(*((Path(r["path"]).stem, *Path(r["path"]).parts[-2:0:-1]) for r in group)))
        mark = next((place for place in places if len(set(place)) == len(group)), range(1, len(group) + 1))
        for row, name in zip(group, mark):
            if len(group) > 1 and any(row is new for new in added):
                row["label"] = f"{label} · {name}"


def collect(paths, existing=(), kind=None, cancel=None, *, guides=True, rejected=None):
    """Append unseen streams in selection order. Validate the entire batch before publishing.

    Next to a loose recording, the sound of a camera is only a guide and brings no track.
    `rejected`, if given, receives the files that cannot be used instead of stopping at the first."""
    import hardware
    import medios

    result, batch = copy.deepcopy(list(existing)), []
    for path in paths:
        if cancel and cancel.is_set():
            raise InterruptedError("Importación cancelada.")
        path = Path(path).resolve()
        try:
            if is_sequence(path):
                raise ValueError("Usa Abrir secuencia para cargar un archivo .tseq por separado.")
            source = medios.inspeccionar(path)
            if source["duracion"] <= 0 or not any(not kind or r["kind"] == kind for r in tracks(source)):
                raise ValueError(f"{path.name} no contiene una pista de {kind or 'audio o video'} válida.")
        except hardware.UserError:  # No es cosa del archivo: ninguno se podría leer.
            raise
        except (RuntimeError, OSError, ValueError) as error:
            if rejected is None:
                raise
            reason = str(error) if isinstance(error, ValueError) else "No se puede leer. Comprueba que esté completo."
            rejected.append({"path": str(path), "label": path.stem, "reason": reason})
            continue
        batch.append(source)
    recorded = kind != "video" and (
        any(map(_loose, batch)) or any(_loose(medios.inspeccionar(p)) for p in microphones(result)))
    loose = guides and recorded
    seen = {key(row) for row in result}
    added = []
    for source in batch:
        additions = [r for r in tracks(source) if not kind or r["kind"] == kind]
        if loose:
            unwanted = "video" if _loose(source) else "audio"
            additions = [r for r in additions if r["kind"] != unwanted]
            if not additions:
                raise ValueError(f"El sonido de {Path(source['path']).name} solo sirve de guía junto a los micros.")
        for row in additions:
            identifier = key(row)
            if identifier in seen:
                continue
            seen.add(identifier)
            sibling = next((r for r in result if r["path"] == row["path"] and "offset" in r), None)
            if sibling:  # The picture and the sound of a file start together.
                retime(row, *timing(sibling))
            if row["kind"] == "audio":
                row["voice"] = loose or _loose(source) or not any(r["kind"] == "audio" for r in result)
            result.append(row)
            added.append(row)
    if not added and rejected is None:
        raise ValueError("Esas pistas ya están en la secuencia.")
    tell_apart(result, added)
    if recorded:
        # One microphone per person: each one is compared with the rest. The choice made for two or more stays.
        paths = microphones(result)
        mics = [r for r in result if r["kind"] == "audio" and r["path"] in paths and r.get("voice", True)]
        fresh = [r for r in mics if r in added]
        if len(mics) > 1:
            for row in fresh if len(mics) - len(fresh) > 1 else mics:
                row["focus"] = True
    return result


def publish(rows, folder, name, camera=0, *, embeddings=True, empty=None):
    """Keep each structural edit as a recoverable sequence with its own project."""
    folder = make_folder(folder)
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
    audio, parts = [], {}
    end = 0.0
    for position, row in enumerate(doc["tracks"]):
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
            parts[position] = {
                "path": file,
                "label": row["label"],
                "duration": source["duracion"] * scale,
                "lead": medios.previo(file) * scale,  # The length of a file also counts what precedes its picture.
                "offset": offset,
                "scale": scale,
                "has_audio": bool(source["pistas"]),
                "video": source["video"],
            }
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
    end = doc.get("program") or end
    videos = [_camera([parts[i] for i in group]) for group in cameras(doc["tracks"])]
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


def _camera(parts):
    """One lane per camera. The first file names it and gives the monitor its format."""
    parts = sorted(parts, key=lambda p: p["offset"])
    first = parts[0]
    end = max(p["offset"] + p["duration"] for p in parts)
    label = first["label"] + (f" · {len(parts)} archivos" if len(parts) > 1 else "")
    return dict(first, label=label, duration=end - first["offset"], parts=parts,
                has_audio=any(p["has_audio"] for p in parts))


def audio_refs(path):
    return [(row["path"], row["stream"]) for row in read(path)["tracks"] if row["kind"] == "audio"]


def input_args(rows, start=0.0, duration=None, *, copying=False):
    """Seek each file at the local time of the requested timeline window."""
    import medios

    args, inputs, streams = [], {}, []
    for row in rows:
        offset, scale = timing(row)
        # Up to the first picture there is nowhere to seek: FFmpeg would skip sound. `audio_filter` trims it.
        seek = (start - offset) / scale + medios.previo(row["path"]) if start > offset or copying else 0.0
        key = (row["path"], seek, scale)
        if key not in inputs:
            inputs[key] = len(inputs)
            if seek:
                args += ["-ss", f"{seek:.8f}"] if copying else medios.desde(row["path"], seek, 8)
            if duration is not None:
                args += ["-t", f"{duration / scale:.8f}"]
            args += ["-i", row["path"]]
        streams.append(f"{inputs[key]}:{row['kind'][0]}:{row['stream']}")
    return args, streams


def audio_filter(row, start, duration):
    offset, scale = timing(row)
    delay = offset + row.get("source_delta", 0) * scale - start
    filters = ["asetpts=PTS-STARTPTS", *drift_filters(scale)]
    if delay < 0 and start <= offset:
        filters.append(f"atrim=start={-delay:.8f},asetpts=PTS-STARTPTS")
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
    # Every start gives the same clock: "Con cortes" joins several of these under a single header.
    return cmd + ["-ar", "48000", "-f", "wav", "-"]


def export_inputs(info, start, duration, script=None, *, cameras=None, hold=False):
    """Build a synchronized window before splitting into the exported cuts.

    `hold` keeps the last picture of a file for an instant, so that leaving a camera right when its
    recording ends does not show a black frame."""
    doc = info["sequence"]
    sound = [r for r in doc["tracks"] if r["kind"] == "audio"]
    rows, angles, reframe = [], [], bool(cameras)
    if info["video"]:
        wanted = list(dict.fromkeys(cameras or [doc["camera"]]))
        if any(type(i) is not int or not 0 <= i < len(info["videos"]) for i in wanted):
            raise ValueError("El montaje usa una cámara ausente.")
        for i in wanted:
            files = spans(info["videos"][i]["parts"])
            reframe |= len(files) > 1
            # A camera that is not recording in this window still needs an input for its black frames.
            angles.append([s for s in files if s[2] > start and s[1] < start + duration] or files[:1])
            rows += [dict(part, kind="video", stream=0) for part, _, _ in angles[-1]]
    pictures = len(rows)
    rows += sound
    args, streams = input_args(rows, start, duration, copying=script is None)
    if script is None:
        if any(timing(row) != (0, 1) for row in rows):
            raise ValueError("Para conservar la sincronía elige un formato con recodificación.")
        return args + [part for stream in streams for part in ("-map", stream)]
    graph = script.read_text(encoding="utf-8")
    prefix = []
    pending = iter(streams[:pictures])
    for idx, window in enumerate(angles):
        tag = f"linked{idx}"
        graph = graph.replace(f"[0:v:{idx}]", f"[{tag}]")
        prefix += _picture_filters(info, window, pending, tag, start, duration, reframe, hold)
    for idx, (row, stream) in enumerate(zip(sound, streams[pictures:])):
        tag = f"linked{len(angles) + idx}"
        graph = graph.replace(f"[0:a:{idx}]", f"[{tag}]")
        prefix.append(f"[{stream}]" + audio_filter(row, start, duration) + f"[{tag}]")
    script.write_text(";\n".join(prefix + [graph]), encoding="utf-8")
    return args


def _picture_filters(info, window, streams, tag, start, duration, reframe, hold=False):
    """Filters that fill [start, start + duration) with one camera, joining the files of a split take."""
    target = info["video"]
    rate = info.get("frame_rate") or target.get("fps") or 25
    width, height = target["display_width"], target["display_height"]
    split = len(window) > 1

    def grid(t):  # Joins fall on whole frames, so they add no time to the program. A half goes up, as in the filters.
        fps = Fraction(str(rate))
        return float(math.floor(Fraction(str(round(t, 6))) * fps + Fraction(1, 2)) / fps)

    joins = [0.0, *(grid(begin - start) for _, begin, _ in window[1:]), duration]
    result = []
    for n, ((part, begin, end), stream) in enumerate(zip(window, streams)):
        at, length = start + joins[n], joins[n + 1] - joins[n]
        delay = min(length, max(0.0, begin - at))
        if at >= end or delay >= length:
            filters = f"color=black:s={width}x{height}:r={rate}:d={length:.8f}"
        else:
            # Al entrar a mitad de un archivo, el primer fotograma llega un poco después. Llevarlo a 0 adelantaría la imagen.
            clock = "PTS" if start > part["offset"] else "(PTS-STARTPTS)"
            filters = f"[{stream}]settb=AVTB,setpts={clock}*{part['scale']:.10f}"
            if part["scale"] != 1 or part["offset"] or reframe:
                filters += f",fps={rate}:start_time=0"
            if reframe:
                filters += (f",scale={width}:{height}:force_original_aspect_ratio=decrease,"
                            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
            held = max(0.0, end - part["offset"] - part["duration"] + part.get("lead", 0.0))
            if hold or held > 1e-6:
                filters += f",tpad=stop_mode=clone:stop_duration={held + HOLD:.8f}"
            filters += f",tpad=start_duration={delay:.8f}:stop_duration={length:.8f},trim=duration={length:.8f}"
        result.append(f"{filters}[{tag}{f'p{n}' if split else ''}]")
    if split:
        result.append("".join(f"[{tag}p{n}]" for n in range(len(window)))
                      + f"concat=n={len(window)}:v=1:a=0[{tag}]")
    return result
