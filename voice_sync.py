"""Clock recovery from common sound. All times are in seconds, files stay immutable."""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.ndimage import maximum_filter1d, uniform_filter1d

from media_sequence import drift_filters

RATE = 16000
MOVED = 0.04  # s. A shorter lag between two microphones is the air between them, not another start.
CLOSED = 0.01  # s. One recorder closes all its files at once.
LEFTOVER = -20.0  # dB. What a mix keeps, at its worst moment, once its tracks are taken away. Close microphones, -12.
PROCESSED = -10.0  # dB. The same, nine of every ten times, if the recorder equalized or compressed it. Microphones, -7.
STEADY = 0.75  # Part of a mix that its tracks explain with the same gain all along. Even if compressed, 0.88.
CLOSE = 0.01  # The same part, between two recordings that are explained equally well.
APART = 10.0  # dB. From here, a track hears another person from afar. Two microphones of a camera differ in 6.
LEAK = 20.0  # dB. So faint, it leaked from another cable. A safety track is as faint, but all along.
SHARED = 0.25  # Correlation of a voice with a mix where a game is as loud. Two microphones of a camera, 0.17.
GONE = 60  # s. A microphone that stops this long before the others did not stop with the recording.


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


def _sure(clock, *lengths):
    """Moving a microphone moves what somebody says, so a few loose coincidences are not enough."""
    return clock.matches >= max(5, 0.4 * _windows(min(lengths)))


def _steady(offset, scale, middle):
    """A microphone keeps its speed, so a small drift is shared between the beginning and the end."""
    return offset + (scale - 1) * middle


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
    from medios import exige_espacio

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
            said = errors.read(1024).decode(errors="replace")
            exige_espacio(said)
            raise ValueError(said or "Falló FFmpeg.")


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


def own_voices(path, stream, cancel=None):
    """(tracks of a file that hear everybody between them, tracks that only repeat them).

    Some programs and cameras record each person in one track. `stream` stays alone if it already hears the
    rest, like a mix or one of the two microphones of a camera."""
    from medios import inspeccionar
    from voice_focus import HOP, Speech, db

    count = len(inspeccionar(path)["pistas"])
    if count < 2:
        return [stream], []
    with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:
        files = [Path(tmp, str(idx)) for idx in range(count)]
        try:
            _ffmpeg(["-i", path, *(x for idx, file in enumerate(files) for x in (
                "-map", f"0:a:{idx}", "-ac", 1, "-ar", RATE, "-f", "f32le", file))], cancel)
        except ValueError:  # A phone may add a spatial track that nobody else can read.
            return [stream], []
        sounds, detector = [AudioWindows(file, cancel) for file in files], Speech(count)
        size = max(map(len, sounds)) // HOP
        level, voice = np.zeros((2, count, size), np.float32)
        for start in range(0, size, 1024):
            block = np.zeros((count, min(1024, size - start), HOP), np.float32)
            for idx, sound in enumerate(sounds):
                part = sound[start * HOP : (start + block.shape[1]) * HOP]
                block[idx].flat[: len(part)] = part
            level[:, start : start + block.shape[1]] = db(block)
            for i in range(block.shape[1]):
                voice[:, start + i] = detector.step(block[:, i])
        level = 10 * np.log10(uniform_filter1d(10 ** (level / 10), 15, axis=1))  # Half a second.
        usual = level - np.percentile(level, 99, axis=1, keepdims=True)
        speaks, loud = maximum_filter1d(voice, 15, axis=1) > 0.5, (level > -55) & (usual > -12)
        low, high = np.percentile(np.maximum(level, -70), (10, 95), axis=1)

        def alone(idx, others):
            """Somebody speaks there while the others have no voice, or a distant one."""
            clear = speaks[idx] & loud[idx]
            for other in others:
                clear &= ~speaks[other] | (level[idx] - level[other] > APART) & (usual[idx] - usual[other] > APART)
            return np.count_nonzero(clear) > max(RATE / HOP, 0.05 * np.count_nonzero(speaks[idx]))

        def inside(idx, other):
            """How alike the samples of both are where the other track is weakest next to this one. A mix has them all."""
            places, alike, length, edge = [], [], RATE // 2, 8  # A codec may move a few samples.
            for at in np.argsort(np.where(loud[idx], level[other] - level[idx], np.inf))[: np.count_nonzero(loud[idx])]:
                if len(places) < 8 and all(abs(at - place) > 15 for place in places):
                    places.append(int(at))
            if places and min(level[idx, places[0]] - level[other, places[0]],
                              usual[idx, places[0]] - usual[other, places[0]]) > LEAK:
                return 0.0
            for start in (max(edge, place * HOP - length // 2) for place in places):
                one = np.diff(sounds[idx][start : start + length])
                two = np.diff(sounds[other][start - edge : start + length + edge])
                if len(two) == len(one) + 2 * edge:
                    power = np.convolve(two * two, np.ones(len(one)), "valid") * (one @ one)
                    alike.append(np.max(np.correlate(two, one, "valid") / np.sqrt(power + 1e-12)))
            return min(alike, default=0.0)

        def distant(idx):
            """The microphone of the camera itself, next to these: what they say, with the sound of the room, and nobody
            else. Its samples are not alike, but its syllables always come with the same delay."""
            clear, lags, room = np.flatnonzero(speaks[idx] & loud[idx]), [], RATE // 2
            near = maximum_filter1d(np.any([speaks[v] & loud[v] for v in voices], axis=0), 15)
            if (len(clear) < RATE / HOP or np.mean(near[clear]) < 0.98
                    or high[idx] - low[idx] > min(high[v] - low[v] for v in voices)):
                return False
            for at in clear[:: math.ceil(len(clear) / 16)]:
                start, voice = max(room, at * HOP - RATE), max(voices, key=lambda v: level[v, at])
                one = sounds[idx][start : start + 2 * RATE]
                two = sounds[voice][start - room : start + 2 * RATE + room]
                if len(two) == len(one) + 2 * room:
                    lags.append(_peak(two, one))
            sure = [lag for lag, clarity in lags if clarity > 7]
            return bool(sure) and np.count_nonzero(abs(np.array(sure) - np.median(sure)) < 0.014 * RATE) > len(lags) / 2

        voices = [stream]
        for idx in range(count):
            if idx not in voices and max(inside(idx, other) for other in voices) < SHARED and alone(idx, voices):
                voices = [other for other in voices if inside(other, idx) < SHARED] + [idx]
        return sorted(voices), [idx for idx in range(count) if idx not in voices and (
            max(inside(idx, other) for other in voices) > SHARED or min(inside(other, idx) for other in voices) > SHARED
            or distant(idx))]


def align_tracks(rows, camera=0, *, fixed=(), only=None, keep_origin=False, report=None,
                 cancel=None, log=lambda text: None):
    """Match original recorder clocks, even when only the picture is on the timeline.

    `fixed` are the files behind a transcription: one of them is the reference and none
    moves, so a camera that started earlier gets a negative start. `only` limits which files
    may move, and then the microphones among them keep their speed. `report`, if given, receives
    the measurement of each file."""
    import copy

    from media_sequence import cameras as angles
    from media_sequence import microphones, retime, timing
    from medios import inspeccionar

    aligned = copy.deepcopy(rows)
    report = [] if report is None else report
    cameras = [aligned[group[0]] for group in angles(aligned)]
    steady = microphones(aligned) if only is not None else set()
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
            name, length = group[0]["label"], None
            log(f"Comparando {name} con {anchor['label']}…")
            try:
                clip, delta = decode(path, "clip")
                length = len(clip) / RATE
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
                    # In the middle of the take, which is where a microphone with a drift is placed.
                    gap, drift = _steady(offset - start, 1 + scale - speed, delta + length / 2), abs(scale - speed) * length
                    if abs(gap) > MOVED:
                        skipped.append(name)
                        entry = dict(path=path, label=name, status="mismatch", offset=gap, at=start,
                                     beside=dict(path=reference, at=reference_start))
                        if drift > 2 * MOVED:
                            entry["drift"] = round(drift, 3)
                        report.append(entry)
                        log(f"{name} · No se mueve porque marca el tiempo del episodio · difiere {gap:+.3f} s")
                    elif drift > 2 * MOVED:
                        log(f"{name} · Su reloj se separa {drift:.2f} s a lo largo de la toma")
                    continue
                entry = dict(path=path, label=name, status="ok", matches=clock.matches, error_ms=clock.error_ms)
                if path in steady:
                    offset, drift = _steady(offset, scale, delta + length / 2), abs(scale - 1) * length
                    if not _sure(clock, length, len(ref) / RATE):
                        raise ValueError(f"Su desfase de {offset - reference_start:+.3f} s no es seguro.")
                    # Files that one recorder starts together stay together to the sample.
                    starts = [timing(group[0])[0], *(c.offset for p, c in clocks.items() if p in steady)]
                    offset = next((start for start in starts if abs(offset - start) < MOVED), offset)
                    if drift > 2 * MOVED:
                        entry["drift"] = round(drift, 3)
                    scale = 1.0
                clocks[path] = Clock(offset, scale, clock.matches, clock.error_ms)
                report.append(dict(entry, offset=offset, scale=scale))
                log(
                    f"{name} · {offset - reference_start:+.4f} s · {clock.matches} coincidencias · error {clock.error_ms:g} ms"
                )
            except ValueError as error:
                if path in fixed:
                    continue  # Two close microphones may share too little sound to compare.
                skipped.append(name)
                report.append(dict(path=path, label=name, status="failed", reason=str(error), silent=length is None))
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


def _end(sound):
    """Second where a microphone goes quieter than the room it was in and stays so: no battery, or a loose cable.

    The end of the file if that never happens. Somebody who only listens still has the noise of the room."""
    energy = sound.energy()
    level = energy[: len(energy) // 50 * 50].reshape(-1, 50).mean(axis=1)
    if len(level) >= GONE:
        top = np.maximum.accumulate(level[::-1])[::-1]  # The loudest second from each one to the end.
        for at in np.flatnonzero(np.diff(top) < 0) + 1:
            if at >= 10 and top[at] < np.percentile(energy[: at * 50], 1) - 6:  # Between two words there is only the room.
                return float(at)
    return len(sound) / RATE


def _place_microphones(files, voices, tmp, report, cancel, log, adrift=()):
    """Microphones of one recorder share its clock and stay together. Only a clear lag, repeated along
    the take, places another recorder. Returns the ones with sound, to compare the cameras with them.

    An entry with a `reason` could not be compared, and a camera may still say where it goes. Nobody chose the place
    of the `adrift` ones, so they start with the first voice, as when they arrived."""
    from media_sequence import retime, timing

    origin, base, heard = timing(files[voices[0]][0])[0], None, []
    assumed, other, split, ends = [], None, False, []
    for path in voices:
        check(cancel)
        group = files[path]
        for row in group:
            retime(row, 0.0 if path in adrift else timing(row)[0] - origin, 1.0)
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
        ends.append((entry, delta + _end(sound), delta + len(sound) / RATE))
        if base is None:
            base = sound, start + delta
            entry["status"] = "reference"
            log(f"Referencia · {label}")
            continue
        reference, zero = base
        length = len(sound) / RATE
        try:
            clock = estimate(reference, sound)
            offset = zero + _steady(clock.offset, clock.scale, length / 2) - delta
            if abs(offset - start) >= MOVED and not _sure(clock, length, len(reference) / RATE):
                raise ValueError(f"Su desfase de {offset:+.3f} s no es seguro.")
        except ValueError as error:
            entry["reason"] = str(error)
            if start:
                entry["status"] = "kept"  # Somebody already chose this place.
                log(f"{label} · Se queda donde estaba · {error}")
            elif abs(len(sound) - len(reference)) <= CLOSED * RATE:
                assumed.append(entry)
                if other is None:
                    other = AudioWindows(sound.path.rename(Path(tmp, "other")), cancel)
                    continue
                try:
                    split = bool(estimate(other, sound)) or split
                except ValueError:
                    pass
            else:
                entry["status"], split = "unplaced", True
                log(f"{label} · Se queda en su sitio · {error}")
            continue
        entry.update(matches=clock.matches, error_ms=clock.error_ms)
        drift = abs(clock.scale - 1) * length
        if drift > 2 * MOVED:
            entry["drift"] = round(drift, 3)
        if abs(offset - start) < MOVED:
            log(f"{label} · Mismo reloj que {files[heard[0]][0]['label']}")
            continue
        for row in group:
            retime(row, timing(row)[0] + offset - start, 1.0)
        entry.update(status="moved", offset=round(offset, 6))
        log(f"{label} · Otra grabadora · {offset:+.4f} s · {clock.matches} coincidencias")
    # Equal files that share no sound are usually microphones that do not hear each other. But a recorder
    # that splits a long take also closes equal files, one after another.
    for entry in assumed if split else ():
        entry["status"] = "unplaced"
        log(f"{entry['label']} · Se queda en su sitio · {entry['reason']}")
    last = max((entry["offset"] + end for entry, end, _ in ends), default=0.0)
    for entry, end, length in ends:
        if min(length - end, last - entry["offset"] - end) >= GONE:
            entry["stops"] = round(end, 1)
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


def _follow(files, references, pending, report, *, cancel=None, log=lambda text: None):
    """Place the pending files by the sound of the first one that hears them, and then they serve to place others.

    The second part of a split recording shares no sound with the first, but a camera that kept rolling hears
    both. `pending` keeps the files without a place. Returns why, by path."""
    from media_sequence import retime

    failed, references = {}, list(references)
    for reference in references:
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
            references.append(path)
    return failed


def recorder_mixes(files, candidates, *, cancel=None, log=lambda text: None):
    """Recordings that only add up others: the stereo mix that a recorder saves next to its microphones,
    or a safety copy at another level. ({path: reason}, {path: tracks})

    Its tracks are taken away from it with the best gains of every instant, so the faders do not matter.
    Two microphones that hear each other leave much more, because the air delays and colors what they
    share. The worst moment decides: a voice that only the mix has must never be lost. For the same reason,
    only tracks marked as a voice count.

    An equalizer, a limiter or a compressor also leave something. Those recordings only look like a mix, so
    the second result says of which tracks, and somebody has to decide."""
    from medios import inspeccionar

    rate, taken, alike = 8000, {}, {}
    rows = [row for group in files.values() for row in group]
    sizes = {id(r): inspeccionar(r["path"])["pistas"][r["stream"]] for r in rows}
    with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:
        sounds = {}

        def read(row):
            if id(row) not in sounds:
                out = Path(tmp, str(len(sounds)))
                _ffmpeg(["-i", row["path"], "-map", f"0:a:{row['stream']}", "-ac", 1, "-ar", rate, "-f", "f32le", out],
                        cancel)
                sounds[id(row)] = AudioWindows(out, cancel)
            return sounds[id(row)]

        def together(one, two):
            from media_sequence import timing

            return (abs(sizes[id(one)]["duracion"] - sizes[id(two)]["duracion"]) < 0.25
                    and abs(timing(one)[0] - timing(two)[0]) < MOVED)

        # A mix usually has two channels. Between two equal recordings, the first one stays.
        order = sorted(rows[::-1], key=lambda r: -sizes[id(r)]["canales"])
        while True:
            best = None
            for row in order:
                rest = [r for r in rows if r is not row and r.get("voice", True) and r["path"] not in taken
                        and r["path"] not in alike and together(r, row)]
                if (row["path"] not in candidates or row["path"] in taken or row["path"] in alike or not rest
                        or len(files[row["path"]]) > 1 or not row.get("voice", True)):
                    continue
                try:
                    found = _parts_of(read(row), [read(r) for r in rest], rate)
                except ValueError as error:
                    log(f"No se pudo mirar si {row['label']} es una mezcla · {error}")
                    return taken, {}
                # Next to a mix, a microphone may also look like one: the mix minus the others. The mix is explained better.
                if found and (best is None or found[2] > best[1][2] + CLOSE):
                    best = row, found, rest
                if found and found[2] > 1 - CLOSE:
                    break
            if best is None:
                return taken, alike
            row, (gains, whole, _), rest = best
            parts = [{k: r[k] for k in ("path", "label")} for r, gain in zip(rest, gains) if gain > 0.05 * max(gains)]
            if not whole:
                alike[row["path"]] = parts
                continue
            *names, last = [part["label"] for part in parts]
            taken[row["path"]] = (f"Es la mezcla de {', '.join(names)} y {last}, que ya están por separado."
                                  if names else f"Suena igual que {last}, que ya está.")
            alike.clear()  # They may have been compared with this one, which is not here any more.


def _parts_of(mix, tracks, rate):
    """(gain of each track in the mix, whether they explain all of it, the part they explain with those gains).
    None if they do not even explain most of it."""
    size, edge = min(map(len, (mix, *tracks))), rate // 10  # A codec may delay the whole file a little.
    block, window = rate // 2, rate // 20
    count = (size - 2 * rate) // block
    if count < 4:
        return None

    def cut(sound, start, stop):  # Without low frequencies, where a small delay goes unnoticed.
        return np.diff(sound[start:stop].astype(np.float64))

    # The lag is measured where the mix is loudest.
    level = np.array([np.mean(cut(mix, rate + n * block, rate + (n + 1) * block) ** 2) for n in range(count)])
    at = rate + max(0, min(int(level.argmax()), count - 8)) * block
    span = min(8 * block, size - at - edge - 1)
    loudest = cut(mix, at, at + span)

    def missed(lag):
        x = np.stack([cut(t, at + lag + k, at + lag + span + k) for t in tracks for k in (-1, 0, 1)], axis=1)
        return ((loudest - x @ np.linalg.lstsq(x, loudest, rcond=1e-9)[0]) ** 2).sum()

    # Each track has its own, and those that only hear the voice from afar are late. One explains the mix.
    lags = {int(abs(signal.correlate(cut(t, at - edge, at + span + edge), loudest, mode="valid", method="fft")).argmax())
            - edge for t in tracks}
    lag = min(sorted(lags), key=missed)
    limit = max(np.percentile(level, 90) * 10 ** (LEFTOVER / 10), 1e-12)

    width = 3 * len(tracks)  # Three samples of each one: half a sample of delay, or a gentle filter.
    normal, target = np.zeros((width, width)), np.zeros(width)
    whole, strange, power = True, 0, 0.0
    for first in range(0, count, 120):
        blocks = min(120, count - first)
        start = rate + first * block
        stop = start + blocks * block
        y = cut(mix, start, stop + 1).reshape(-1, window, 1)
        x = np.stack([cut(t, start + lag + k, stop + lag + k + 1) for t in tracks for k in (-1, 0, 1)], axis=1)
        x = x.reshape(-1, window, width)
        a, b = np.einsum("nwi,nwj->nij", x, x), np.einsum("nwi,nw->ni", x, y[..., 0])
        normal += a.sum(0)
        target += b.sum(0)
        power += float((y**2).sum())
        a += np.eye(width) * (np.trace(a, axis1=1, axis2=2)[:, None, None] * 1e-6 + 1e-12)
        left = ((y - x @ np.linalg.solve(a, b[..., None])) ** 2).sum((1, 2)).reshape(blocks, -1).sum(1) / block
        whole &= bool(left.max() <= limit)
        strange += np.count_nonzero(left > limit * 10 ** ((PROCESSED - LEFTOVER) / 10))
        if strange > count / 10:
            return None
    steady = np.linalg.lstsq(normal, target, rcond=1e-9)[0]
    # In a dry room a microphone also explains another one, but loud for its voice and faint for the rest.
    share = target @ steady / max(power, 1e-12)
    if share < STEADY:
        return None
    gains = steady.reshape(len(tracks), 3).sum(1)
    # Any microphone is also the mix minus the others. Only the mix adds.
    return (gains, whole, share) if gains.max() > 0 and gains.min() > -0.05 * gains.max() else None


def align_episode(rows, *, keep=(), adrift=(), report=None, cancel=None, log=lambda text: None):
    """Place a whole recording before it is transcribed. Microphones hold the clock, cameras follow them.

    The microphone that started first is at zero. Returns the rows of the episode and the files that do not
    belong to it, with the reason. Without microphones, the camera with the clearest sound takes their place.
    `report` receives each measurement. A microphone whose place is unknown is there as `unplaced`, and the
    one that looks like a processed mix has the path and label of its `parts`.
    The files of `keep` were chosen by hand, and none of them is discarded as a mix of the others. The `adrift`
    ones came out as `unplaced` before and are still there, so the others hold the clock."""
    import copy

    from media_sequence import microphones, retime, timing

    rows = copy.deepcopy(rows)
    report = [] if report is None else report
    files = {}
    for row in rows:
        files.setdefault(row["path"], []).append(row)
    mics = microphones(rows)
    voices, pending = [p for p in files if p in mics], [p for p in files if p not in mics]
    voices.sort(key=lambda p: p in adrift)
    with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:
        references = (_place_microphones(files, voices, Path(tmp), report, cancel, log, adrift) if voices else
                      _clearest_camera(files, pending, Path(tmp), report, cancel, log))
    pending = [p for p in pending if p not in references]
    # Equal files may be two microphones that do not hear each other or two parts of one. A camera can tell.
    lost = {e["path"]: e for e in report if "reason" in e and e["status"] in ("same", "unplaced")}
    starts, found, waiting = {p: timing(files[p][0])[0] for p in lost}, [], [*pending, *lost]
    failed = _follow(files, [p for p in references if p not in lost], waiting, found, cancel=cancel, log=log)
    pending = [p for p in waiting if p not in lost]
    # A camera that only hears a microphone without a place goes along with it.
    failed = {**_follow(files, [p for p in waiting if p in lost], pending, found, cancel=cancel, log=log), **failed}
    for entry in found:
        path = entry["path"]
        if path not in lost:
            report.append(entry)
            continue
        del lost[path]["reason"], entry["label"], entry["scale"]
        entry.update(status="same" if abs(entry["offset"] - starts[path]) < MOVED else "moved", camera=True)
        lost[path].update(entry, offset=round(entry["offset"], 6))
    report += [failed[p] for p in pending if p in failed]
    outsiders = [dict(path=p, label=files[p][0]["label"],
                      reason=failed[p]["reason"] if p in failed else "Los micros no tienen sonido con el que compararlo.")
                 for p in pending]
    if voices:
        mixes, alike = recorder_mixes({p: files[p] for p in voices if p in references}, set(voices) - set(keep),
                                      cancel=cancel, log=log)
        for entry in report:
            if entry["path"] in alike:
                entry["parts"] = alike[entry["path"]]
            if entry["path"] in mixes:
                entry.update(status="mix", reason=mixes[entry["path"]])
                outsiders.append(dict(path=entry["path"], label=entry["label"], reason=entry["reason"]))
        rows = [r for r in rows if r["path"] not in mixes]
        # Nothing that a microphone recorded before the others may be lost.
        lead = -min(timing(r)[0] for r in rows if r["path"] in mics)
        if lead > 0:
            for row in rows:
                retime(row, timing(row)[0] + lead, timing(row)[1])
            for entry in report:
                if "offset" in entry:
                    entry["offset"] = round(entry["offset"] + lead, 6)
    return [r for r in rows if r["path"] not in pending], outsiders


def align_added(rows, new, voices, camera=0, *, report=None, cancel=None, log=lambda text: None):
    """Place files next to the voices that hold the clock of an episode. Nothing else moves.

    Returns the rows and the files without a place. A new microphone among them is `unplaced` in the report."""
    import copy

    from media_sequence import microphones, retime, timing
    from medios import inspeccionar

    report = [] if report is None else report
    found, rows = [], copy.deepcopy(rows)
    try:
        rows, _ = align_tracks(rows, camera, fixed=voices, only=new, keep_origin=True, report=found,
                               cancel=cancel, log=log)
    except ValueError:
        if not any(entry["status"] == "failed" and entry["path"] in new for entry in found):
            raise
    files, mics = {}, microphones(rows)
    for row in rows:
        files.setdefault(row["path"], []).append(row)
    failed = {e["path"]: e for e in found if e["status"] == "failed"}
    report += [e for e in found if e["path"] not in failed]
    # The first voice with sound has already been compared. The others, and what is in its place, may hear more.
    others = [p for p in files if p in voices and p not in failed][1:]
    others += [p for p in files if p not in voices and p not in new or p in new and p not in failed]
    waiting = [p for p in failed if p in new]
    _follow(files, others, waiting, report, cancel=cancel, log=log)

    def sound(path):
        return inspeccionar(path)["pistas"][files[path][0]["stream"]]["duracion"]

    for entry in report:
        if entry["path"] in new and entry["path"] in mics:
            entry.update(role="mic", status="moved")
    for path in waiting[:]:
        entry = failed[path]
        if path in mics:  # Its voice is wanted, so it stays. One recorder closes all its files at once.
            twin = next((v for v in files if v in voices and abs(sound(v) - sound(path)) <= CLOSED), None)
            for row in files[path] if twin else ():
                retime(row, timing(files[twin][0])[0], 1.0)
            entry.update(role="mic", status="silent" if entry.pop("silent", False) else "same" if twin else "unplaced",
                         offset=timing(files[path][0])[0])
        report.append(entry)
    return rows, waiting
