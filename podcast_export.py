"""Exportación precisa y cancelable de un plan editorial aceptado, con o sin recortes."""
from __future__ import annotations

import functools
import math
import os
import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path

import editorial_angles
import editorial_chunks
import editorial_trims
import medios
import media_sequence
import timeline_exchange
import voice_review
from editorial_io import atomic_write_json, digest_json, make_folder, read_json


VIDEO_PAD = "pad=ceil(iw/2)*2:ceil(ih/2)*2"

# ---- formatos de salida (la UI muestra `label`; `fmt` viaja como clave) ----
# Los que recodifican cortan EXACTO en el tiempo pedido y aceptan recortes. «copy»
# conserva el códec y la calidad del original byte a byte, pero solo puede arrancar en
# un fotograma clave y no puede aplicar recortes (unir segmentos exige recodificar).
_AAC = ["-c:a", "aac", "-b:a", "192k"]
FORMATS = {
    "h264": dict(label="H.264 (compatible)", container="mp4",
                 video=["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"],
                 audio=_AAC,
                 help="Recodifica en H.264 CRF 20 + AAC: se abre en cualquier lado y "
                      "corta en el tiempo exacto."),
    "share": dict(label="H.264 (para compartir)", container="mp4",
                  video=["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"],
                  audio=_AAC, mix=True,
                  help="Como H.264, con todas las voces juntas en una sola pista. Es un archivo final: no crea un "
                       "proyecto para seguir editándolo."),
    "hevc": dict(label="HEVC (más pequeño)", container="mp4",
                 video=["-c:v", "libx265", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
                        "-tag:v", "hvc1"],
                 audio=_AAC,
                 help="Recodifica en H.265 CRF 22: archivos mucho más chicos a igual calidad, "
                      "pero varias veces más lento en CPU."),
    "prores": dict(label="ProRes 422 HQ (edición)", container="mov",
                   video=["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"],
                   audio=["-c:a", "pcm_s24le"],
                   help="Intermedio de 10 bits para seguir editando (Premiere, Resolve); "
                        "archivos muy grandes, audio PCM sin pérdida."),
    "copy": dict(label="Copia exacta (sin recodificar)", container=None,
                 video=["-c:v", "copy"], audio=["-c:a", "copy"],
                 help="Mismo códec y calidad que el original, muy rápido. Cada límite se "
                      "mueve al fotograma clave anterior (exacto si el original es intra: "
                      "ProRes, DNxHR, raw) y no aplica recortes."),
}
DEFAULT_FORMAT = "h264"
# La configuración se guarda entera con cualquier ajuste, y «h264» es su valor inicial. Si alguien lo elige, se anota así.
CHOSEN_DEFAULT = "h264-elegido"
# Sin FLAC: su cabecera copiada sigue diciendo la duración del original.
COPY_CONTAINERS = {"mp4", "mov", "mkv", "webm", "m4a", "mp3", "wav", "ogg", "opus", "aac"}


def chosen_format(saved):
    """El formato que eligió la persona, o None si lo guardado es solo el valor inicial."""
    if saved == CHOSEN_DEFAULT:
        return DEFAULT_FORMAT
    return saved if saved in FORMATS and saved != DEFAULT_FORMAT else None


def mixes(fmt, info) -> bool:
    """El archivo lleva todas las voces en una pista. Es final: no crea un proyecto para seguir editándolo."""
    return bool(FORMATS[fmt].get("mix")) and len(info["pistas"]) > 1


def output_container(spec, info, has_video) -> str:
    """Extensión de salida: la del formato; sin video siempre .m4a (AAC); al copiar, la
    del original si es conocida y si no Matroska, que admite cualquier códec."""
    if spec["container"] is None:
        files = {row["path"] for row in info.get("sequence", {}).get("tracks", ())}  # Un episodio puede ser un solo archivo.
        extension = Path(files.pop() if len(files) == 1 else info["path"]).suffix.lower().lstrip(".")
        return extension if extension in COPY_CONTAINERS else ("mkv" if has_video else "mka")
    return spec["container"] if has_video else "m4a"


def keyframe_before(source, timestamp) -> float:
    """pts (reloj del contenedor) del fotograma clave de video anterior o igual a
    `timestamp`: ahí arranca `-ss` cuando se copia sin recodificar. Es un seek por índice
    (mp4/mkv), no una lectura del archivo."""
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-read_intervals", f"{max(0.0, float(timestamp)):.6f}%+#1",
                             "-show_entries", "packet=pts_time,dts_time", "-of", "csv=p=0",
                             str(source)], capture_output=True, text=True, check=True,
                            timeout=120, **medios.flags_subprocess())
    for line in result.stdout.splitlines():
        for field in line.strip().split(","):
            if field not in ("", "N/A"):
                return float(field)
    raise RuntimeError("no se encontró un fotograma clave en el video")


def snap_blocks_to_keyframes(source, blocks, t0):
    """Al copiar, cada límite ENTRE bloques se mueve al fotograma clave anterior o igual y
    lo comparten los dos bloques (ni hueco ni solape). El inicio del primero y el final
    del último no cambian. `t0` traduce tiempos del proyecto al reloj del contenedor."""
    starts = [blocks[0][0]]
    for start, _ in blocks[1:]:
        snapped = keyframe_before(source, t0 + start) - t0
        starts.append(max(starts[-1], min(start, snapped)))
    return [(starts[i], starts[i + 1] if i + 1 < len(blocks) else blocks[i][1])
            for i in range(len(blocks))]


def source_matches(master, source, info=None):
    actual = medios.fingerprint(source, info)
    expected = master["media"]["fingerprint"]
    return all(actual.get(key) == expected.get(key) for key in
               ("size", "hash_muestreado", "inventario_sha256"))


def _placed(kept, positions=None):
    """[(source, program start, program end, end of the previous one)] of every segment, without rounding."""
    spans = []
    cursor = Fraction()
    if positions is not None and len(positions) != len(kept):
        raise ValueError("Faltan posiciones de montaje.")
    for index, (start, end) in enumerate(kept):
        a, b = Fraction(str(start)), Fraction(str(end))
        if b <= a:
            raise ValueError("El intervalo de montaje debe tener duración positiva.")
        placed = cursor if positions is None else Fraction(str(positions[index]))
        if placed < cursor:
            raise ValueError("Posiciones de montaje solapadas.")
        spans.append((a, placed, placed + b - a, cursor))
        cursor = placed + b - a
    return spans


def _picture(info, kept, shots, clock, *, origin=0.0, positions=None, cameras=None):
    """[(source frame, program start, program end, camera)] with the picture divided by the shots.

    Only the picture is divided, and each segment keeps the frames it had, so the sound and the
    length of the program do not change. `kept` counts from `origin`, in seconds of Fuente.
    `cameras` has the camera of each clip of Montaje, or None where it follows the shots."""
    fps, origin = timeline_exchange.rate(clock), Fraction(str(origin))
    camera, count = info["sequence"]["camera"], len(info["videos"])
    lanes = [lane for lane in timeline_exchange._lanes(info, fps, origin) if lane["kind"] == "video"]

    def frame(t):
        return timeline_exchange.frames(t, fps)
    result = []
    for k, (a, start, end, _) in enumerate(_placed(kept, positions)):
        b = a + end - start
        own = cameras[k] if cameras else None
        pieces = [(origin + a, origin + b, own)] if own is not None else editorial_angles.split(
            shots, float(origin + a), float(origin + b), shortest=editorial_angles.EDGE if cameras else 0.0)
        angles = [(*(frame(start + Fraction(str(t)) - origin - a) for t in span), camera if n is None else n)
                  for *span, n in pieces]
        if any(not 0 <= n < count for *_, n in angles):
            raise ValueError("El montaje usa una cámara ausente.")
        shift = frame(start) - frame(a)  # From frames of the source to frames of the program.
        result += [(x - shift, x, y, n) for x, y, n in timeline_exchange._on_air(
            angles, timeline_exchange._placed(lanes, start, a, b, frame), count, fps, camera)]
    return result


def _changes(shots):
    """What the shots decide, without the reasons: [[time, camera]] of every change."""
    result = []
    for shot in shots:
        if not result or result[-1][1] != shot.camera:
            result.append([shot.t_ini, shot.camera])
    return result


def _linked_filter(kept, n_audio, has_video, cameras, clock, positions, picture=None):
    """Cut already synchronized, padded inputs on one cumulative program clock.

    Joint AV concat pads short audio to the last video frame at every edit.
    Count output frames and samples independently, rounding absolute endpoints
    only. Every audio stream gets exactly the same number of samples per cut.
    `picture` replaces the segments of the video when it changes camera by itself.
    """
    fps = timeline_exchange.rate(clock)
    spans = _placed(kept, positions)
    lines = []
    if has_video:
        angles = cameras if cameras is not None else [0] * len(spans)
        if len(angles) != len(spans):
            raise ValueError("Falta la cámara de un segmento.")
        runs = picture if picture is not None else [
            (round(source * fps), round(a * fps), round(b * fps), camera)
            for (source, a, b, _), camera in zip(spans, angles)]
        skipped = {}
        for index, camera in enumerate(dict.fromkeys(run[3] for run in runs)):
            mine = [k for k, run in enumerate(runs) if run[3] == camera]
            head = f"[0:v:{index}]fps={fps}:start_time=0,tpad=stop=2:stop_mode=clone,"
            if picture is None:
                lines.append(head + f"split={len(mine)}" + "".join(f"[v_{k}]" for k in mine))
                continue
            # Every copy of a split receives every frame. With hundreds of shots, two short levels
            # cost ten times less than a single one, and nothing waits in memory.
            size = math.isqrt(len(mine) - 1) + 1
            groups = [mine[i:i + size] for i in range(0, len(mine), size)]
            lines.append(head + f"split={len(groups)}" + "".join(f"[g{index}_{i}]" for i in range(len(groups))))
            for i, group in enumerate(groups):
                begin = min(runs[k][0] for k in group)
                stop = max(runs[k][0] + runs[k][2] - runs[k][1] for k in group)
                lines.append(f"[g{index}_{i}]trim=start_frame={begin}:end_frame={stop},split={len(group)}"
                             + "".join(f"[v_{k}]" for k in group))
                skipped.update(dict.fromkeys(group, begin))
        clips = []
        emitted = 0
        for k, (source, a, b, _) in enumerate(runs):
            if a == b:
                lines.append(f"[v_{k}]nullsink")
                continue
            start = source - skipped.get(k, 0)
            pad = f",tpad=start={a - emitted}:color=black" if a > emitted else ""
            lines.append(f"[v_{k}]trim=start_frame={start}:end_frame={start + b - a},"
                         f"setpts=PTS-STARTPTS{pad}[vc{k}]")
            emitted = b
            clips.append(f"[vc{k}]")
        if not clips:
            raise ValueError("El montaje dura menos de un fotograma.")
        lines.append("".join(clips) + f"concat=n={len(clips)}:v=1:a=0,"
                     f"settb=expr={fps.denominator}/{fps.numerator},setpts=N,{VIDEO_PAD}[vout]")
    cuts = [(round(source * 48000), round(b * 48000) - round(a * 48000)) for source, a, b, _ in spans]
    size = math.isqrt(len(spans) - 1) + 1  # Two short levels, as in the picture.
    groups = [range(k, min(k + size, len(spans))) for k in range(0, len(spans), size)]
    for i in range(n_audio):
        tags = [f"a{i}_{k}" for k in range(len(spans))]
        lines.append(f"[0:a:{i}]aresample=48000,apad=pad_len=2,asplit={len(groups)}"
                     + "".join(f"[h{i}_{g}]" for g in range(len(groups))))
        for g, group in enumerate(groups):
            # The clips of Montaje may come in any order.
            begin, stop = min(cuts[k][0] for k in group), max(sum(cuts[k]) for k in group)
            lines.append(f"[h{i}_{g}]atrim=start_sample={begin}:end_sample={stop},asplit={len(group)}"
                         + "".join(f"[{tags[k]}]" for k in group))
            for k in group:
                (source, samples), (_, a, _, previous) = cuts[k], spans[k]
                gap = round(a * 48000) - round(previous * 48000)
                pad = f",adelay={gap}S:all=1" if gap else ""
                lines.append(f"[{tags[k]}]atrim=start_sample={source - begin}:end_sample={source - begin + samples},"
                             f"asetpts=N/SR/TB{pad}[{tags[k]}t]")
        lines.append("".join(f"[{tag}t]" for tag in tags)
                     + f"concat=n={len(tags)}:v=0:a=1,asetpts=N/SR/TB[ac{i}]")
    return ";\n".join(lines) + "\n"


def filter_script(kept, n_audio: int, has_video: bool, *, cameras=None, clock=None, positions=None,
                  picture=None) -> str:
    """Grafo `trim`/`atrim` + `concat` para conservar SOLO `kept` (tiempos RELATIVOS al
    inicio del bloque: el `-ss` de entrada rebasa los timestamps a 0).

    `setpts=PTS-S/TB` en vez de `PTS-STARTPTS`: una pista de audio que arranca tarde
    (offset OBS) conserva su desfase en el primer segmento y no reaparece en los demás.
    Las secuencias vinculadas ya traen sus desfases aplicados y usan un reloj acumulado."""
    count = len(kept)
    if count < 1:
        raise ValueError("no hay segmentos que conservar")
    if clock is not None:
        return _linked_filter(kept, n_audio, has_video, cameras, clock, positions, picture)
    streams = []
    if has_video:
        streams.append(("v", "[0:v:0]", "split", "trim", "setpts"))
    for index in range(n_audio):
        streams.append((f"a{index}", f"[0:a:{index}]", "asplit", "atrim", "asetpts"))
    if not streams:
        raise ValueError("el medio no tiene video ni audio")
    lines = []
    for name, source, split, trim, setpts in streams:
        if name == "v" and cameras:
            if len(cameras) != count:
                raise ValueError("Falta la cámara de un segmento.")
            # Route each occurrence independently. The same source time can
            # appear more than once in the program, from different angles.
            groups = {}
            for k, camera in enumerate(cameras):
                groups.setdefault(camera, []).append(f"[v_{k}]")
            for index, labels in enumerate(groups.values()):
                lines.append(f"[0:v:{index}]split={len(labels)}" + "".join(labels))
        else:
            outputs = "".join(f"[{name}_{k}]" for k in range(count))
            lines.append(f"{source}{split}={count}{outputs}")
        for k, (start, end) in enumerate(kept):
            lines.append(f"[{name}_{k}]{trim}=start={start:.6f}:end={end:.6f},"
                         f"{setpts}=PTS-{start:.6f}/TB[{name}_{k}t]")
    inputs = "".join(f"[{name}_{k}t]" for k in range(count) for name, *_ in streams)
    outputs = ("[vc]" if has_video else "") + "".join(f"[ac{i}]" for i in range(n_audio))
    lines.append(f"{inputs}concat=n={count}:v={int(has_video)}:a={n_audio}{outputs}")
    if has_video:
        lines.append(f"[vc]{VIDEO_PAD}[vout]")
    return ";\n".join(lines) + "\n"


def _heard(info, master):
    """Las pistas que se juntan. El sonido de una cámara repetiría desde lejos la voz de los micros o de otra cámara, así
    que solo entra si se transcribió. Si se transcribieron varias pistas de un archivo, las demás suelen ser su mezcla,
    salvo que al importarlo se viera que no la repiten, como una música. Y si solo se transcribió la mezcla, no entra lo
    que ya lleva."""
    rows, tracks = media_sequence.tracks(info), info["pistas"]
    if not master:
        return range(len(tracks))
    takes = {rows[i]["path"]: n for n, camera in enumerate(media_sequence.cameras(rows)) for i in camera}
    mics, spoken = media_sequence.microphones(rows), {}  # {toma: sus pistas transcritas}
    repeats = {(row["path"], row["stream"]): row["repeats"] for row in rows if "repeats" in row}

    def source(track):
        path = track.get("source_path")
        return path, takes.get(path, path), track.get("source_index")

    for voice in master["tracks"].values():
        _, take, stream = source(tracks[voice["stream_index"]])
        spoken.setdefault(take, set()).add(stream)

    def heard(track):
        path, take, stream = source(track)
        voices, repeated = spoken.get(take, ()), repeats.get((path, stream))
        if stream in voices:
            return True
        return repeated is False if len(voices) > 1 else not repeated and (bool(voices) or path in mics)

    return [i for i, track in enumerate(tracks) if heard(track)] or range(len(tracks))


def _mixed(graph, info, master) -> str:
    """El mismo grafo con las pistas sumadas en una, al volumen de cada micro. El limitador evita que saturen a la vez."""
    lines, heard = [], _heard(info, master)
    for i, track in enumerate(info["pistas"]):
        if i not in heard:
            lines.append(f"[ac{i}]anullsink")
            continue
        # `aformat` le quita 3 dB a un micro mono al pasarlo a estéreo.
        stereo = "pan=stereo|c0=c0|c1=c0" if track.get("canales") == 1 else "aformat=channel_layouts=stereo"
        # Una pista de un archivo suelto puede empezar más tarde, y `amix` no mira los tiempos.
        lines.append(f"[ac{i}]aresample=48000:async=1:first_pts=0,{stereo}[in{i}]")
    lines.append("".join(f"[in{i}]" for i in heard)
                 + f"amix=inputs={len(heard)}:normalize=0,alimiter=limit=0.9:level=disabled[mix]")
    return graph.rstrip("\n") + ";\n" + ";\n".join(lines) + "\n"


@functools.lru_cache(maxsize=1)
def filter_script_option() -> str:
    """Cómo pasar un grafo de filtros por ARCHIVO a este ffmpeg: FFmpeg ≥ 7 acepta
    `-/filter_complex ruta` (y el 8 ya no tiene `-filter_complex_script`); los más viejos
    solo la forma antigua. Se sondea una vez con un comando trivial."""
    with tempfile.TemporaryDirectory(prefix=".ffprobe-opt-") as temporary:
        script = Path(temporary) / "graph.txt"
        script.write_text("[0:a:0]atrim=start=0:end=0.05,asetpts=PTS-0/TB[ac0]\n", encoding="utf-8")
        try:
            result = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-f", "lavfi", "-i",
                                     "anullsrc=d=0.1", "-/filter_complex", str(script),
                                     "-map", "[ac0]", "-f", "null", "-"],
                                    capture_output=True, timeout=30, **medios.flags_subprocess())
        except (OSError, subprocess.SubprocessError):
            return "-filter_complex_script"
    return "-/filter_complex" if result.returncode == 0 else "-filter_complex_script"


def export_plan(master_path, document, source, output_dir, *, trims=None, fmt=DEFAULT_FORMAT,
                layers=None, lane_order=None, shots=(), cancel=None, progress_cb=None, log_cb=None):
    """Publica una carpeta completa; nunca sobrescribe el medio ni una exportación.

    `document` es el plan de bloques (None = todo el medio en un bloque, solo con
    recortes). `trims` es el documento de recortes revisado: se quitan las UNIONES de
    sus recortes activos dentro de cada bloque. `fmt` es una clave de FORMATS: los que
    recodifican cortan exacto; «copy» conserva el original y mueve los límites al
    fotograma clave anterior (los hijos heredan los tiempos REALES del corte).
    `layers` (capas visibles del padre) y `lane_order` viajan al proyecto hijo
    remapeados a su reloj (plan §6). `shots` eligen la cámara de cada instante de Fuente;
    solo dividen la imagen, así que los segmentos y la duración no cambian."""
    if fmt not in FORMATS:
        raise ValueError(f"Formato de salida desconocido: {fmt}")
    spec, copy_mode = FORMATS[fmt], fmt == "copy"
    master = read_json(master_path)
    duration = float(master["media"]["duration"])
    if document is None:
        if not trims:
            raise ValueError("Sin plan de bloques ni recortes no hay nada que exportar.")
        plan = editorial_trims.whole_plan(master)
    else:
        plan = editorial_chunks.validate_plan(document, master)
        if plan.get("source_master_digest") != editorial_chunks.source_master_digest(master):
            raise ValueError("El plan no corresponde a la metadata actual.")
        # Revalidar los cortes exactos que se mostraron, sin moverlos al aceptar.
        for chunk in plan["chunks"][:-1]:
            safety = editorial_chunks.boundary_safety(master, chunk["t_fin"])
            if safety["word_conflicts"] or safety["laughter_conflicts"]:
                raise ValueError("El plan atraviesa palabras o risas; vuelve a revisar sus límites.")
    intervals = []
    enabled_cuts = []
    if trims is not None:
        trims = editorial_trims.validate_document(
            trims, fingerprint=master["media"]["fingerprint"], duration=duration)
        intervals = editorial_trims.enabled_intervals(trims)
        enabled_cuts = [cut for cut in trims["cuts"] if cut["enabled"]]
        if enabled_cuts and log_cb:
            index = editorial_trims.BoundaryIndex(master)
            risky = [(cut, index.cut_warnings(cut)) for cut in enabled_cuts]
            risky = [(cut, warnings) for cut, warnings in risky if warnings]
            for cut, warnings in risky[:20]:
                log_cb(f"⚠ {cut['cut_id']} [{cut['t_ini']:.1f}–{cut['t_fin']:.1f}s]: "
                       + "; ".join(warnings))
            if len(risky) > 20:
                log_cb(f"⚠ … y {len(risky) - 20} recorte(s) más con bordes dentro de palabras/risas.")
    if copy_mode and intervals:
        raise ValueError("La copia exacta no puede aplicar recortes: elige un formato que "
                         "recodifique o desactiva los recortes.")
    source = Path(source).resolve()
    info = medios.inspeccionar(source)
    if not source_matches(master, source, info):
        raise ValueError("El video no corresponde a la metadata del proyecto.")
    if copy_mode and any(media_sequence.timing(r)!=(0,1) for r in info.get("sequence",{}).get("tracks",[])):
        raise ValueError("Elige un formato con recodificación para conservar la sincronía de las pistas.")
    shots = list(shots or ()) if info.get("videos") else []  # A single file has nothing to choose.
    angle = None
    if copy_mode and shots:
        used = {camera for chunk in plan["chunks"]
                for *_, camera in editorial_angles.split(shots, chunk["t_ini"], chunk["t_fin"])}
        if len(used) > 1:
            raise ValueError("La copia exacta no puede cambiar de cámara: elige un formato que recodifique.")
        angle = used.pop()
        if not 0 <= angle < len(info["videos"]):
            raise ValueError("El montaje usa una cámara ausente.")
    output = make_folder(Path(output_dir).resolve())
    key = {"plan": plan, "trims": intervals} if intervals else plan
    if fmt != DEFAULT_FORMAT:              # el mismo plan en otro formato es otra carpeta
        key = {"plan": plan, "trims": intervals, "format": fmt}
    if "sequence" in info:
        key = {"plan":key, "camera":info["sequence"]["camera"]}
    if shots:
        key = {"plan": key, "shots": _changes(shots)}
    corrected = voice_review.reviewed_master(Path(master_path).parent, master)
    if corrected is not master:
        master = corrected
        key = {"plan": key, "voices": editorial_chunks.source_master_digest(master)}
    plan_id = digest_json(key)[:12]
    destination = output / f"podcast-{plan_id}"
    _check_new(destination)
    cancel = cancel or threading.Event()
    results = []
    linked = "sequence" in info
    origin = 0.0 if linked else info["t0"] - float(_container_start(source))
    has_video = bool(info.get("video"))
    n_audio = len(info["pistas"])
    mixed = mixes(fmt, info)
    sounds = ["[mix]"] if mixed else [f"[ac{i}]" for i in range(n_audio)]
    frame = 1.0 / ((info.get("video") or {}).get("fps") or 25) if has_video else 0.03
    extension = output_container(spec, info, has_video)
    blocks = [(float(chunk["t_ini"]), float(chunk["t_fin"])) for chunk in plan["chunks"]]
    if copy_mode and has_video:
        shown = info["videos"][angle]["path"] if angle is not None else info.get("video_path") or source
        blocks = snap_blocks_to_keyframes(shown, blocks, float(medios.inspeccionar(shown)["t0"]))
        blocks[-1] = blocks[-1][0], min(blocks[-1][1], info["duracion"] - medios.previo(shown))
    if log_cb:
        log_cb(f"Formato de salida: {spec['label']}")
    with tempfile.TemporaryDirectory(prefix=".podcast-", dir=output) as temporary:
        stage = Path(temporary)
        for index, chunk in enumerate(plan["chunks"]):
            if cancel.is_set():
                raise InterruptedError("exportación cancelada")
            block = blocks[index]
            if block[1] - block[0] < frame:
                raise ValueError(f"El bloque {chunk['chunk_id']} queda vacío al mover su inicio "
                                 "al fotograma clave; junta bloques o elige un formato que recodifique.")
            kept = editorial_trims.kept_segments(intervals, *block) if intervals else [block]
            if kept and intervals and linked:
                # The same stretches as its XML and its view with the cuts made, however short.
                kept = [s for s in editorial_trims.kept_segments(intervals, *block, min_keep=0) if s[1] > s[0]]
            if not kept:
                if log_cb:
                    log_cb(f"Bloque {chunk['chunk_id']} omitido: queda vacío tras los recortes.")
                results.append({"file": None, "chunk_id": chunk["chunk_id"], "title": chunk["title"],
                                "t_ini": chunk["t_ini"], "t_fin": chunk["t_fin"],
                                "skipped": "vacío tras los recortes"})
                continue
            trimmed = (len(kept) != 1 or abs(kept[0][0] - block[0]) > 1e-6
                       or abs(kept[0][1] - block[1]) > 1e-6)
            expected = sum(end - start for start, end in kept)
            block_duration = block[1] - block[0]
            # Nombres numéricos portables: títulos/IDs del agente nunca son rutas Windows.
            filename = f"{index + 1:03d}.{extension}"
            target = stage / filename
            # Seek preciso con recodificación: conserva los offsets A/V y no
            # decodifica las horas previas para cada bloque. Al copiar, block[0] ya
            # ES un fotograma clave, así que el seek cae justo ahí.
            command = ["ffmpeg", "-hide_banner", "-nostdin", "-n",
                       "-ss", f"{origin + block[0]:.6f}"]
            script = None
            if trimmed or mixed or (linked and not copy_mode):
                script = stage / f"{index + 1:03d}.filters.txt"
                relative = [(start - block[0], end - block[0]) for start, end in kept]
                clock = (info.get("frame_rate") or (info.get("video") or {}).get("fps") or 25) if linked else None
                picture = _picture(info, relative, shots, clock, origin=block[0]) if shots else None
                graph = filter_script(relative, n_audio, has_video, clock=clock, picture=picture)
                script.write_text(_mixed(graph, info, master) if mixed else graph, encoding="utf-8")
                # `-t` de ENTRADA: solo se lee el bloque; el script evita el límite de
                # longitud de la línea de comandos de Windows con cientos de segmentos.
                if linked:
                    command = command[:-2] + media_sequence.export_inputs(
                        info, block[0], block_duration, script, hold=True,
                        cameras=[run[3] for run in picture] if picture else None)
                else:
                    command += ["-t", f"{block_duration:.6f}", "-i", str(source)]
                command += [filter_script_option(), str(script)]
                if has_video:
                    command += ["-map", "[vout]"]
                command += [item for sound in sounds for item in ("-map", sound)]
                command += ["-map_metadata", "0", "-map_chapters", "-1"]
            elif linked:
                command = command[:-2] + media_sequence.export_inputs(
                    info, block[0], block_duration, cameras=None if angle is None else [angle])
                command += ["-map_chapters", "-1"]
            else:
                command += ["-i", str(source), "-t", f"{block_duration:.6f}",
                            "-map", "0:v:0?", "-map", "0:a?", "-map_metadata", "0",
                            "-map_chapters", "-1"]
                if has_video and not copy_mode:
                    command += ["-vf", VIDEO_PAD]
            if has_video:
                command += spec["video"]
            # Sin video no hay ProRes ni PCM que valga: AAC en .m4a (salvo copia).
            audio_options = spec["audio"] if has_video or copy_mode else FORMATS[DEFAULT_FORMAT]["audio"]
            command += audio_options
            if linked and audio_options == _AAC:
                # FFmpeg's two-loop AAC coder can stall on padded mono streams at 192 kb/s.
                command += ["-aac_coder", "fast"]
            if copy_mode:
                command += ["-avoid_negative_ts", "make_zero"]
            if extension in ("mp4", "mov", "m4a"):
                command += ["-movflags", "+faststart"]
            command += ["-progress", "pipe:1", "-loglevel", "error", str(target)]
            shift = float(chunk["t_ini"]) - block[0]
            if log_cb:
                removed = block_duration - expected
                log_cb(f"Bloque {index + 1}/{len(plan['chunks'])} · {chunk['title']}: "
                       f"{expected / 60:.1f} min"
                       + (f" ({len(kept)} segmentos, se quitan {removed:.0f} s)" if trimmed else "")
                       + (f" · empieza {shift:.2f} s antes, en el fotograma clave"
                          if shift > frame / 2 else ""))
            _encode(command, cancel, lambda fraction: progress_cb(
                (index + fraction) / len(plan["chunks"])) if progress_cb else None, expected)
            if script is not None:
                script.unlink(missing_ok=True)
            actual = medios.inspeccionar(target)
            tolerance = (max(0.15, 2 * frame) + (len(kept) * frame if trimmed and not linked else 0.0)
                         + (2 * frame if copy_mode else 0.0))   # copia: corte a paquete entero
            if abs(actual["duracion"] - expected) > tolerance or len(actual["pistas"]) != len(sounds):
                raise RuntimeError(f"Duración o pistas incorrectas en {filename}; no se publicó la exportación."
                                   + " Esta grabación no se puede copiar por bloques: elige otro formato." * bool(copy_mode))
            if bool(actual.get("video")) != has_video:
                raise RuntimeError(f"Falta el video en {filename}.")
            results.append({"file": filename, "chunk_id": chunk["chunk_id"],
                            "title": chunk["title"], "t_ini": block[0], "t_fin": block[1],
                            "kept_seconds": round(expected, 3),
                            "removed_seconds": round(block_duration - expected, 3),
                            "segments": [[start, end] for start, end in kept]})
            if copy_mode:
                results[-1].update(requested_t_ini=chunk["t_ini"], shift_seconds=round(shift, 3))
            if not mixed:  # Un proyecto necesita la pista de cada voz.
                import editorial_projects
                child_root = stage / "projects" / target.stem / "editorial"
                child = editorial_projects.publish_child(
                    child_root, master, target, kept, parent_path=Path(master_path).resolve(),
                    final_media=destination / filename, layers=layers, lane_order=lane_order)
                results[-1]["project_master"] = child.relative_to(stage).as_posix()
            results[-1]["fingerprint"] = medios.fingerprint(target, actual)
        atomic_write_json(stage / "accepted-plan.json", plan)
        if trims is not None:
            atomic_write_json(stage / "accepted-trims.json", {
                "schema": "editorial-trims-export/1", "revision": trims.get("revision"),
                "intervals": [[start, end] for start, end in intervals],
                "removed_seconds": round(sum(end - start for start, end in intervals), 3),
                "cuts": enabled_cuts})
        atomic_write_json(stage / "exports.json", {"schema": "editorial-exports/1",
                                                   "trimmed": bool(intervals), "format": fmt,
                                                   "files": results})
        if cancel.is_set():
            raise InterruptedError("exportación cancelada")
        # Renombrado de carpeta en el mismo volumen: no quedan resultados parciales.
        _rename_with_retry(stage, destination)
    return destination


class AlreadyExported(FileExistsError):
    """Lo mismo ya está exportado, y entero, en la carpeta `path`."""

    def __init__(self, path):
        super().__init__(f"La exportación ya existe: {path}")
        self.path = path


def _check_new(destination):
    if not destination.exists():
        return
    try:
        names = [row["file"] for row in read_json(destination / "exports.json")["files"] if row.get("file")]
    except (OSError, ValueError, KeyError, TypeError):  # Sin la lista, se mira lo que hay.
        names = [path.name for path in destination.glob("[!.]*.*") if path.suffix != ".json"]
    missing = next((name for name in names or ("el video",) if not (destination / name).is_file()), None)
    if missing:  # Alguien se llevó el video. El nombre va antes que la ruta: en la barra de estado puede no caber entera.
        raise FileExistsError(f"Esto ya se exportó, pero {missing} no está en su carpeta. Para exportarlo otra vez, "
                              f"borra la carpeta {destination.name}, que está en {destination.parent}")
    raise AlreadyExported(destination)


def _rename_with_retry(source, destination, *, attempts: int = 8):
    """En Windows el antivirus o el indexador pueden tener abierto un archivo recién
    escrito unos cientos de ms; un `PermissionError` transitorio no debe tirar una
    exportación de una hora. Reintenta con espera creciente (≈ 6 s en total)."""
    import time
    for attempt in range(attempts):
        try:
            os.rename(source, destination)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * 2 ** attempt)


def export_montage(master_path, montage, source, output_dir, *, fmt=DEFAULT_FORMAT, layers=None,
                   lane_order=None, marks=(), shots=(), cancel=None, progress_cb=None, log_cb=None):
    """Renderiza el montaje (plan §7.4): UN archivo con los tramos aplanados en ORDEN
    DE SECUENCIA (`filter_script` concatena en el orden de la lista, así que un orden
    no cronológico funciona sin cambios), sin `-ss/-t` de bloque. Escribe
    `exports.json` (`editorial-montage-export/1`), `accepted-montage.json` (el
    documento congelado) y publica un proyecto hijo con `derivation.segments` en
    ese orden: el «último video antes de Resolve» también tiene su master. Un clip sin
    cámara propia sigue los `shots`, que están en tiempos de Fuente."""
    import editorial_montaje
    if fmt not in FORMATS:
        raise ValueError(f"Formato de salida desconocido: {fmt}")
    if fmt == "copy":
        raise ValueError("La copia exacta no puede unir tramos: elige un formato que recodifique.")
    spec = FORMATS[fmt]
    source = Path(source).resolve()
    info = medios.inspeccionar(source)
    master = read_json(master_path) if master_path is not None else None
    if master is not None and not source_matches(master, source, info):
        raise ValueError("El video no corresponde a la metadata del proyecto.")
    duration = float(info["duracion"])
    fingerprint = master["media"]["fingerprint"] if master is not None else medios.fingerprint(source, info)
    document = editorial_montaje.validate_document(montage, fingerprint=fingerprint, duration=duration)
    pieces = editorial_montaje.program(document)
    if not pieces:
        raise ValueError("El montaje no tiene clips activos.")
    output = make_folder(Path(output_dir).resolve())
    segments = [(p["source_ini"], p["source_fin"]) for p in pieces]
    positions = [p["seq_ini"] for p in pieces]
    content = sum(end - start for start, end in segments)
    expected = pieces[-1]["seq_fin"]
    has_gaps = expected > content + 0.000001
    key = {"montage": editorial_montaje.content_digest(document), "format": fmt, "marks": marks}
    if master is None:
        key["manual"] = True
    else:
        corrected = voice_review.reviewed_master(Path(master_path).parent, master)
        if corrected is not master:
            master = corrected
            key["voices"] = editorial_chunks.source_master_digest(master)
    if has_gaps:
        key["positions"] = positions
    # Normalize a legacy single file through the same synchronized input graph
    # so every cut uses the same independent sample and frame clocks.
    if "sequence" not in info:
        info = media_sequence.compose(source, {
            "schema": media_sequence.SCHEMA, "tracks": media_sequence.tracks(info), "camera": 0,
        })
    cameras = picture = None
    clock = info.get("frame_rate") or (info.get("video") or {}).get("fps") or 25
    shots = list(shots or ()) if info["video"] else []
    if info["video"]:
        default = info["sequence"]["camera"]
        cameras = [piece.get("camera", default) for piece in pieces]
        key["camera"] = default
        key["angles"] = cameras
    if shots:
        picture = _picture(info, segments, shots, clock, positions=positions,
                           cameras=[piece.get("camera") for piece in pieces])
        key["shots"] = _changes(shots)
    if mixes(fmt, info):  # Con otra VOZ marcada, el mismo montaje suena distinto.
        key["heard"] = list(_heard(info, master))
    destination = output / f"montaje-{digest_json(key)[:12]}"
    _check_new(destination)
    cancel = cancel or threading.Event()
    has_video = bool(info.get("video"))
    n_audio = len(info["pistas"])
    mixed = mixes(fmt, info)
    sounds = ["[mix]"] if mixed else [f"[ac{i}]" for i in range(n_audio)]
    frame = 1.0 / ((info.get("video") or {}).get("fps") or 25) if has_video else 0.03
    extension = output_container(spec, info, has_video)
    if log_cb:
        log_cb(f"Formato de salida: {spec['label']} · montaje de {len(pieces)} tramos, "
               f"{expected / 60:.1f} min")
    with tempfile.TemporaryDirectory(prefix=".montaje-", dir=output) as temporary:
        stage = Path(temporary)
        filename = f"montaje.{extension}"
        target = stage / filename
        script = stage / "montaje.filters.txt"
        graph = filter_script(segments, n_audio, has_video, cameras=cameras, clock=clock,
                              positions=positions, picture=picture)
        script.write_text(_mixed(graph, info, master) if mixed else graph, encoding="utf-8")
        command = ["ffmpeg", "-hide_banner", "-nostdin", "-n"]
        command += media_sequence.export_inputs(info, 0.0, duration, script, hold=True,
                                                cameras=[run[3] for run in picture] if picture else cameras)
        command += [filter_script_option(), str(script)]
        if has_video:
            command += ["-map", "[vout]"]
        command += [item for sound in sounds for item in ("-map", sound)]
        command += ["-map_metadata", "0", "-map_chapters", "-1"]
        if has_video:
            command += spec["video"]
        audio_options = spec["audio"] if has_video else FORMATS[DEFAULT_FORMAT]["audio"]
        command += audio_options
        if audio_options == _AAC:
            command += ["-aac_coder", "fast"]
        if extension in ("mp4", "mov", "m4a"):
            command += ["-movflags", "+faststart"]
        command += ["-progress", "pipe:1", "-loglevel", "error", str(target)]
        _encode(command, cancel, lambda fraction: progress_cb(fraction) if progress_cb else None, expected)
        script.unlink(missing_ok=True)
        actual = medios.inspeccionar(target)
        tolerance = max(0.15, 2 * frame)
        if abs(actual["duracion"] - expected) > tolerance or len(actual["pistas"]) != len(sounds):
            raise RuntimeError(f"Duración o pistas incorrectas en {filename}; no se publicó el montaje.")
        if bool(actual.get("video")) != has_video:
            raise RuntimeError(f"Falta el video en {filename}.")
        child = None
        if master is not None and not mixed:
            import editorial_projects
            child_root = stage / "projects" / "montaje" / "editorial"
            child = editorial_projects.publish_child(
                child_root, master, target, segments, parent_path=Path(master_path).resolve(),
                final_media=destination / filename, layers=layers, lane_order=lane_order,
                chronological=False, positions=positions)
        atomic_write_json(stage / "accepted-montage.json", document)
        # El render ya se validó. Un formato de intercambio incompatible no debe descartarlo.
        fps = float(timeline_exchange.rate(clock))
        from editorial_io import atomic_write_text
        atomic_write_text(stage / "montaje.edl", editorial_montaje.to_cmx3600(document, fps, reel=source.stem[:8]))
        warnings = []
        for suffix in ("fcpxml", "xml"):
            try:
                timeline_exchange.write(stage / f"montaje.{suffix}", info, document, marks=marks, shots=shots)
            except ValueError as error:
                message = f"Se omitió montaje.{suffix} · {error}"
                warnings.append(message)
                if log_cb:
                    log_cb(message)
        atomic_write_json(stage / "exports.json", {
            "schema": "editorial-montage-export/1", "format": fmt, "warnings": warnings,
            "files": [{"file": filename, "kept_seconds": round(content, 3),
                       "gap_seconds": round(expected - content, 3),
                       "pieces": [[p["seq_ini"], p["seq_fin"], p["source_ini"], p["source_fin"], p["clip_id"]]
                                  for p in pieces],
                       "project_master": child.relative_to(stage).as_posix() if child else None,
                       "fingerprint": medios.fingerprint(target, actual)}],
            "total_seconds": round(expected, 3), "clips": len(document["clips"]),
            "target_seconds": document.get("target_seconds")})
        if cancel.is_set():
            raise InterruptedError("exportación cancelada")
        _rename_with_retry(stage, destination)
    return destination


def _container_start(source):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time",
                             "-of", "default=nw=1:nk=1", str(source)], capture_output=True,
                            text=True, check=True, timeout=30, **medios.flags_subprocess())
    return 0.0 if result.stdout.strip() in ("", "N/A") else float(result.stdout)


def _encode(command, cancel, progress, duration):
    # stderr en disco evita deadlocks; lector de progreso separado permite cancelar
    # incluso cuando FFmpeg todavía no ha emitido ninguna línea.
    with tempfile.TemporaryFile(mode="w+b") as errors:
        process = medios.popen_gestionado(command, stdout=subprocess.PIPE, stderr=errors,
                                          text=True, encoding="utf-8", errors="replace")
        def read_progress():
            for line in process.stdout:
                if line.startswith("out_time_us="):
                    try:
                        progress(min(1.0, max(0.0, int(line.split("=", 1)[1]) / 1e6 / duration)))
                    except ValueError:
                        pass
        reader = threading.Thread(target=read_progress, daemon=True)
        reader.start()
        try:
            while process.poll() is None:
                if cancel.wait(0.1):
                    raise InterruptedError("exportación cancelada")
            if process.returncode:
                errors.seek(0, os.SEEK_END)
                errors.seek(max(0, errors.tell() - 2000))
                output = errors.read().decode("utf-8", errors="replace")
                medios.exige_espacio(output)
                raise RuntimeError("FFmpeg: " + output)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join(timeout=5)
            process.stdout.close()
