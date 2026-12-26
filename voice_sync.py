"""Clock recovery from common sound. All times are in seconds, files stay immutable."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import signal

from media_sequence import drift_filters

RATE = 16000
MOVED = 0.04  # s. A shorter lag between two microphones is the air between them, not another start.


@dataclass(frozen=True)
class Clock:
    """reference_time = offset + source_time * scale"""

    offset: float = 0.0
    scale: float = 1.0
    matches: int = 0
    error_ms: float = 0.0

    def at(self, seconds):
        return self.offset + seconds * self.scale


def _energy(samples):
    frames = samples[: len(samples) // 320 * 320].reshape(-1, 320)
    return 10 * np.log10(np.einsum("ij,ij->i", frames, frames) / 320 + 1e-10)


def _normalize(energy):
    return (energy - energy.mean()) / max(float(energy.std()), 1.0)


class AudioWindows:
    """Bound working memory to a minute of mono samples and a 50 Hz envelope."""

    def __init__(self, path, cancel=None):
        self.path = Path(path)
        self.cancel = cancel
        self.size = self.path.stat().st_size // 4
        self.envelope = None

    def __len__(self):
        return self.size

    def __getitem__(self, window):
        check(self.cancel)
        start, end, step = window.indices(self.size)
        if step != 1:
            raise ValueError("Se necesita un intervalo de audio continuo.")
        return np.fromfile(self.path, dtype="<f4", count=max(0, end - start), offset=start * 4)

    def energy(self):
        block = RATE * 60
        energy = np.empty(len(self) // 320, dtype=np.float32)
        for start in range(0, len(self), block):
            chunk = _energy(self[start : start + block])
            i = start // 320
            energy[i : i + len(chunk)] = chunk
        return energy

    def levels(self):
        if self.envelope is None:
            self.envelope = _normalize(self.energy())
        return self.envelope


def _envelope(x):
    return x.levels() if isinstance(x, AudioWindows) else _normalize(_energy(x))


def _peak(ref, sample):
    # Phase whitening makes room reflections and different mic EQ less dominant.
    n = len(ref) + len(sample)
    from scipy.fft import irfft, next_fast_len, rfft

    n = next_fast_len(n)
    prod = rfft(ref, n) * rfft(sample, n).conj()
    corr = abs(irfft(prod / (abs(prod) + abs(prod).mean() * 0.05 + 1e-10), n)[: len(ref) - len(sample) + 1])
    j = int(np.argmax(corr))
    return j, float(corr[j] / max(1e-8, np.sqrt(np.mean(corr * corr))))


def _windows(size):
    """Places of the common sound where the delay is measured."""
    return min(31, max(7, int(size / 4)))


def estimate(reference, source):
    """Envelope offset, then independent sample-level delay estimates and robust drift fit."""
    size = min(len(reference), len(source)) / RATE
    if size < 2:
        raise ValueError("Se necesitan al menos dos segundos de sonido común.")
    a, b = _envelope(reference), _envelope(source)
    try:
        return _refine(reference, source, size, _coarse(a, b))
    except ValueError as error:
        # Two microphones are loud in turns, so their levels look opposed. Their syllables still agree.
        lag = _coarse(_syllables(a), _syllables(b))
        try:
            return _refine(reference, source, size, lag)
        except ValueError:
            raise error from None


def _coarse(a, b):
    curve = signal.correlate(a, b, mode="full", method="fft")
    return (int(curve.argmax()) - len(b) + 1) * 0.02


def _syllables(levels):
    """Quick changes of level, without who is the louder one."""
    window = min(50, len(levels))
    return levels - np.convolve(levels, np.ones(window) / window, mode="same")


def _refine(reference, source, size, coarse):
    start = max(0.0, -coarse)
    stop = min(len(source) / RATE, len(reference) / RATE - coarse)
    width = min(4.0, (stop - start) / 5)
    if width < 0.3:
        raise ValueError("Sin suficiente audio común para sincronizar.")
    radius = min(5.0, 0.45 + size * 0.0005)
    points = []
    for t in np.linspace(start, stop - width, _windows(size)):
        i = round(t * RATE)
        j = max(0, round((t + coarse - radius) * RATE))
        k = min(len(reference), round((t + coarse + width + radius) * RATE))
        clip = source[i : i + round(width * RATE)]
        if k - j < len(clip):
            continue
        pos, z = _peak(reference[j:k], clip)
        if z > 7:
            points.append((t + width / 2, (pos + j - i) / RATE))
    if len(points) < 3:
        raise ValueError("No comparte sonido con el resto de la grabación.")
    time, lag = np.array(points).T
    choices = [(0.0, np.median(lag))]
    for i in range(len(time)):
        for j in range(i):
            if time[i] - time[j] > (stop - start) * 0.25:
                slope = (lag[i] - lag[j]) / (time[i] - time[j])
                if abs(slope) < 0.001:
                    choices.append((slope, lag[i] - slope * time[i]))

    def residual(model):
        return abs(lag - model[0] * time - model[1])

    model = min(choices, key=lambda m: np.minimum(residual(m), 0.014).sum())
    good = residual(model) < 0.014
    if good.sum() < max(3, len(time) * 0.55) or np.ptp(time[good]) < (stop - start) * 0.28:
        raise ValueError("Su sonido no encaja de forma continua con el resto. Comprueba que sea la misma toma, sin cortes.")
    slope, offset = np.polyfit(time[good], lag[good], 1)
    if abs(slope) * (stop - start) < 0.008:
        slope, offset = 0.0, np.median(lag[good])
    if abs(offset) < 0.008 and not slope:
        offset = 0.0  # do not compensate for acoustic propagation between adjacent microphones
    err = np.median(abs(lag[good] - slope * time[good] - offset))
    return Clock(float(offset), 1.0 + float(slope), int(good.sum()), round(float(err * 1000), 3))


def check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Operación cancelada.")


def _ffmpeg(args, cancel):
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-n", *map(str, args)],
            stderr=errors,
            stdout=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as p,
    ):
        try:
            while p.poll() is None:
                check(cancel)
                try:
                    p.wait(0.15)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        if p.returncode:
            errors.seek(0)
            raise ValueError(errors.read(1024).decode(errors="replace") or "Falló FFmpeg.")


def assemble(inputs, destination, *, video=None, cancel=None, log=lambda text: None):
    """inputs: [(file, audio stream index, name)]. Reference video or first microphone."""
    dest = Path(destination).resolve()
    if dest.exists() or len(inputs) < 2:
        raise ValueError("Selecciona al menos dos pistas y un nombre de salida nuevo.")
    if len({(Path(p).resolve(), idx) for p, idx, label in inputs}) != len(inputs):
        raise ValueError("Hay pistas repetidas.")
    if video:
        probe = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,start_time",
                "-of",
                "json",
                str(video),
            ]
        )
        import json

        streams = json.loads(probe)["streams"]

        def origin(kind):
            stream = next((s for s in streams if s["codec_type"] == kind), None)
            if stream is None:
                raise ValueError("El video de referencia necesita sonido de cámara.")
            return float(stream.get("start_time", 0.0))

        cam_delta = origin("audio") - origin("video")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".sync-") as tmp:

        def read(path, idx, n):
            check(cancel)
            # Only the reference and, for a camera, the first microphone
            # are needed again. Reuse the working file for later recordings.
            slot = "current" if isinstance(n, int) and n else n
            out = Path(tmp, f"{slot}.f32")
            out.unlink(missing_ok=True)
            _ffmpeg(["-i", path, "-map", f"0:a:{idx}", "-ac", 1, "-ar", RATE, "-f", "f32le", out], cancel)
            return AudioWindows(out, cancel)

        log("Buscando sonido común…")
        ref = read(video, 0, "video") if video else read(*inputs[0][:2], 0)
        clocks = []
        anchor = None
        for i, (path, idx, label) in enumerate(inputs):
            if not video and i == 0:
                clock = Clock()
            else:
                current = read(path, idx, i)
                if video and i and len(current) == len(anchor):
                    try:
                        local = estimate(anchor, current)
                    except ValueError:
                        local = None
                    if local and local.offset == 0 and local.scale == 1:
                        # One recorder, one clock. Do not introduce synthetic inter-mic drift.
                        clocks.append(clocks[0])
                        log(f"{label} · reloj compartido con {inputs[0][2]}")
                        continue
                clock = estimate(ref, current)
                if video:
                    if not i:
                        anchor = current
                    clock = Clock(clock.offset + cam_delta, clock.scale, clock.matches, clock.error_ms)
            clocks.append(clock)
            log(
                f"{label} · {clock.offset:+.4f} s · {(clock.scale - 1) * 1e6:+.2f} ppm · {clock.matches} coincidencias"
            )
        # Keep pre-roll on audio-only projects. With video, zero belongs to its first frame.
        zero = 0.0 if video else min(c.offset for c in clocks)
        args = ["-i", video] if video else []
        for path, _, _ in inputs:
            args.extend(["-i", path])
        if video:
            args.extend(["-map", "0:v:0", "-c:v", "copy"])
        for i, ((path, idx, label), clock) in enumerate(zip(inputs, clocks)):
            filters = ["asetpts=PTS-STARTPTS"]
            filters.extend(drift_filters(clock.scale) or ["aresample=48000"])
            delay = round((clock.offset - zero) * 48000)
            if delay > 0:
                filters.append(f"adelay={delay}S:all=1")
            elif delay < 0:
                filters.extend([f"atrim=start_sample={-delay}", "asetpts=PTS-STARTPTS"])
            args.extend(
                [
                    "-map",
                    f"{i + int(bool(video))}:a:{idx}",
                    f"-filter:a:{i}",
                    ",".join(filters),
                    f"-metadata:s:a:{i}",
                    f"title={label}",
                ]
            )
        log("Creando copia multipista sincronizada…")
        out = Path(tmp, "sync.mkv")
        _ffmpeg([*args, "-c:a", "flac", "-sample_fmt", "s32", "-map_metadata", "-1", out], cancel)
        check(cancel)
        try:
            os.link(out, dest)
        except FileExistsError:
            raise
        except OSError:  # exFAT has no hard links
            with dest.open("xb") as target:
                try:
                    with out.open("rb") as src:
                        while chunk := src.read(4 * 1024 * 1024):
                            check(cancel)
                            target.write(chunk)
                except BaseException:
                    target.close()
                    dest.unlink(missing_ok=True)
                    raise
    return clocks


def audible(path, target, streams=None, cancel=None):
    """(sound, delay, stream) of the first track of a file that is not silent."""
    from medios import inspeccionar

    info = inspeccionar(path)
    if not info["pistas"]:
        raise ValueError("No grabó audio.")
    for idx in range(len(info["pistas"])) if streams is None else streams:
        target.unlink(missing_ok=True)
        _ffmpeg(["-i", path, "-map", f"0:a:{idx}", "-ac", 1, "-ar", RATE, "-f", "f32le", target], cancel)
        if target.stat().st_size >= 2 * RATE * 4:
            sound = AudioWindows(target, cancel)
            if np.max(_envelope(sound)) >= 0.01:
                return sound, info["pistas"][idx]["delta"], idx
    raise ValueError("No tiene sonido o dura menos de dos segundos.")


def align_tracks(rows, camera=0, *, fixed=(), only=None, keep_origin=False, report=None,
                 cancel=None, log=lambda text: None):
    """Match original recorder clocks, even when only the picture is on the timeline.

    `fixed` are the files behind a transcription: one of them is the reference and none
    moves, so a camera that started earlier gets a negative start. `only` limits which files
    may move. `report`, if given, receives the measurement of each file."""
    import copy

    from media_sequence import cameras as angles
    from media_sequence import retime, timing
    from medios import inspeccionar

    aligned = copy.deepcopy(rows)
    report = [] if report is None else report
    cameras = [aligned[group[0]] for group in angles(aligned)]
    files = {}
    for row in aligned:
        files.setdefault(row["path"], []).append(row)
    if len(aligned) < 2:
        raise ValueError("Añade otra cámara o un micrófono para sincronizar.")
    pinned = [group[0] for path, group in files.items() if path in fixed]
    candidates = pinned or (
        [cameras[camera]] + [r for i, r in enumerate(cameras) if i != camera]
        if cameras
        else [group[0] for group in files.values()]
    )
    skipped = []
    unavailable = set()
    with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:

        def decode(path, name):
            check(cancel)
            # A camera retains its guide track even after importing only its picture.
            picture = any(r["kind"] == "video" for r in files[path])
            return audible(path, Path(tmp, name), None if picture else [r["stream"] for r in files[path]], cancel)[:2]

        for anchor in candidates:
            reference = anchor["path"]
            try:
                ref, ref_delta = decode(reference, "anchor")
                break
            except ValueError as exc:
                log(f"{anchor['label']} · Sin cambios · {exc}")
                skipped.append(anchor["label"])
                report.append(dict(path=reference, label=anchor["label"], status="failed", reason=str(exc)))
                unavailable.add(reference)
        else:
            raise ValueError("Falta sonido de referencia. Revisa el audio de las cámaras o alinea a mano.")
        reference_start, reference_scale = timing(anchor)
        if not pinned:
            reference_scale = 1.0
        clocks = {reference: Clock(reference_start, reference_scale)}
        log(f"Referencia · {anchor['label']}")
        for path, group in files.items():
            if path == reference or path in unavailable or only is not None and path not in only and path not in fixed:
                continue
            check(cancel)
            name = group[0]["label"]
            log(f"Comparando {name} con {anchor['label']}…")
            try:
                clip, delta = decode(path, "clip")
                try:
                    clock = estimate(ref, clip)
                finally:
                    del clip
                # The acoustic lag compares first decoded samples, not container origins.
                scale = clock.scale * reference_scale
                offset = reference_start + (ref_delta + clock.offset) * reference_scale - scale * delta
                if path in fixed:
                    # Its words are already on the timeline. Report a disagreement, never move it.
                    start, speed = timing(group[0])
                    length = inspeccionar(path)["duracion"]
                    if max(abs(start - offset), abs(start - offset + length * (speed - scale))) > 0.04:
                        skipped.append(name)
                        report.append(dict(path=path, label=name, status="mismatch", offset=offset - start))
                        log(f"{name} · No se mueve porque marca el tiempo del episodio · difiere {offset - start:+.3f} s")
                    continue
                clocks[path] = Clock(offset, scale, clock.matches, clock.error_ms)
                report.append(dict(path=path, label=name, status="ok", offset=offset, scale=scale,
                                   matches=clock.matches, error_ms=clock.error_ms))
                log(
                    f"{name} · {offset - reference_start:+.4f} s · {clock.matches} coincidencias · error {clock.error_ms:g} ms"
                )
            except ValueError as error:
                if path in fixed:
                    continue  # Two close microphones may share too little sound to compare.
                skipped.append(name)
                report.append(dict(path=path, label=name, status="failed", reason=str(error)))
                log(f"{name} · Sin cambios · {error}")
            finally:
                Path(tmp, "clip").unlink(missing_ok=True)
        del ref
    check(cancel)
    if len(files) > 1 and len(clocks) == 1 and any(path not in fixed for path in only or files):
        raise ValueError(
            "Sin coincidencias fiables. Revisa la cámara del monitor o alinea las pistas a mano."
        )
    # Move the timeline origin back if a recorder started before the reference. Words, cuts
    # and marks already hold positions in a transcribed episode, so its origin stays.
    lead = 0.0 if pinned or keep_origin else max(0.0, -min(c.offset for c in clocks.values()))
    for r in aligned:
        c = clocks.get(r["path"])
        if c and r["path"] not in fixed:
            retime(r, c.offset + lead, c.scale)
    return aligned, skipped


def _place_microphones(files, voices, tmp, report, cancel, log):
    """Microphones of one recorder share its clock and stay together. Only a clear lag, repeated along
    the take, places another recorder. Returns the ones with sound, to compare the cameras with them."""
    from media_sequence import retime, timing

    origin, base, heard = timing(files[voices[0]][0])[0], None, []
    for path in voices:
        check(cancel)
        group = files[path]
        for row in group:
            retime(row, timing(row)[0] - origin, 1.0)
        start, label = timing(group[0])[0], group[0]["label"]
        entry = dict(path=path, label=label, role="mic", status="same", offset=start)
        report.append(entry)
        try:
            sound, delta, _ = audible(path, Path(tmp, "mic" if base else "reference"),
                                      [r["stream"] for r in group], cancel)
        except ValueError as error:
            entry.update(status="silent", reason=str(error))
            log(f"{label} · Se conserva sin comparar · {error}")
            continue
        heard.append(path)
        if base is None:
            base = sound, start + delta
            entry["status"] = "reference"
            log(f"Referencia · {label}")
            continue
        reference, zero = base
        length = len(sound) / RATE
        try:
            clock = estimate(reference, sound)
        except ValueError as error:
            if abs(len(sound) - len(reference)) > RATE // 100:  # One recorder closes all its files at once.
                entry.update(status="unplaced", reason=str(error))
                log(f"{label} · Se queda en su sitio · {error}")
            continue
        # Its speed stays, so a small drift is shared between the beginning and the end.
        offset = zero + clock.at(length / 2) - length / 2 - delta
        entry.update(matches=clock.matches, error_ms=clock.error_ms)
        drift = abs(clock.scale - 1) * length
        if drift > 2 * MOVED:
            entry["drift"] = round(drift, 3)
        if abs(offset - start) < MOVED:
            log(f"{label} · Mismo reloj que {files[heard[0]][0]['label']}")
        elif clock.matches >= max(5, 0.4 * _windows(min(length, len(reference) / RATE))):
            for row in group:
                retime(row, timing(row)[0] + offset - start, 1.0)
            entry.update(status="moved", offset=round(offset, 6))
            log(f"{label} · Otra grabadora · {offset:+.4f} s · {clock.matches} coincidencias")
        else:
            entry.update(status="unplaced", reason=f"Su desfase de {offset:+.3f} s no es seguro.")
            log(f"{label} · Se queda en su sitio · {entry['reason']}")
    return heard


def _clearest_camera(files, pictures, tmp, report, cancel, log):
    """The camera to follow when there are no microphones: as long as any other, with the widest dynamics."""
    from media_sequence import retime

    heard = []
    for path in pictures:
        check(cancel)
        try:
            sound, _, stream = audible(path, Path(tmp, "camera"), None, cancel)
        except ValueError:
            continue
        low, high = np.percentile(np.maximum(sound.energy(), -70), (10, 95))
        heard.append((len(sound), high - low, path, stream))
    if not heard:
        raise ValueError("Ningún archivo tiene sonido. Añade los micros o una cámara que grabara audio.")
    longest = max(heard)[0]
    _, _, path, stream = max((h for h in heard if h[0] >= 0.95 * longest), key=lambda h: h[1])
    for row in files[path]:
        retime(row, 0.0, 1.0)
    label = files[path][0]["label"]
    report.append(dict(path=path, label=label, status="reference", stream=stream, offset=0.0))
    log(f"Referencia · {label}")
    return [path]


def align_episode(rows, *, report=None, cancel=None, log=lambda text: None):
    """Place a whole recording before it is transcribed. Microphones hold the clock, cameras follow them.

    Returns the rows of the episode and the files that do not belong to it, with the reason. Without
    microphones, the camera with the clearest sound takes their place. `report` receives each measurement."""
    import copy

    from media_sequence import microphones, retime

    rows = copy.deepcopy(rows)
    report = [] if report is None else report
    files = {}
    for row in rows:
        files.setdefault(row["path"], []).append(row)
    mics = microphones(rows)
    voices, pending = [p for p in files if p in mics], [p for p in files if p not in mics]
    with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:
        place = _place_microphones if voices else _clearest_camera
        references = place(files, voices or pending, Path(tmp), report, cancel, log)
    pending = [p for p in pending if p not in references]
    failed = {}
    for reference in references:  # A camera that no microphone hears well may match another one.
        if not pending:
            break
        found = []
        try:
            align_tracks([row for path in (reference, *pending) for row in files[path]], fixed={reference},
                         only=set(pending), keep_origin=True, report=found, cancel=cancel, log=log)
        except ValueError:
            pass  # None of them matched, and `found` says why.
        for entry in found:
            path = entry["path"]
            if path == reference:
                continue
            if entry["status"] != "ok":
                failed.setdefault(path, entry)
                continue
            for row in files[path]:
                retime(row, entry["offset"], entry["scale"])
            pending.remove(path)
            report.append(entry)
            if not voices:
                references.append(path)  # Files of a split camera only overlap with the other cameras.
    report += [failed[p] for p in pending if p in failed]
    outsiders = [dict(path=p, label=files[p][0]["label"],
                      reason=failed[p]["reason"] if p in failed else "Los micros no tienen sonido con el que compararlo.")
                 for p in pending]
    return [r for r in rows if r["path"] not in pending], outsiders
