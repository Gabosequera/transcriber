"""Independent multi-mic speech detection. No UI, transcription or network dependencies.

Inputs are synchronous mono float32 streams at 16 kHz. Each microphone has one owner.
A mask marks *independent* speech per microphone. Multiple masks may be active.
"""

from __future__ import annotations

import importlib.util
import math
import unicodedata
from contextlib import ExitStack
from itertools import combinations
from pathlib import Path

import numpy as np
from scipy.fft import irfft, rfft
from scipy.ndimage import (
    maximum_filter1d,
    median_filter,
    minimum_filter1d,
    uniform_filter1d,
)

RATE = 16000
HOP = 512
DT = HOP / RATE


def intervals(mask):
    edges = np.diff(np.r_[0, np.asarray(mask, dtype=np.int8), 0])
    return [(int(a), int(b)) for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))]


def db(x):
    return 10 * np.log10(np.mean(x * x, axis=-1) + 1e-10)


class Speech:
    """One Silero recurrent state per mic. A batch is simultaneous, never sequential."""

    def __init__(self, n):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        model = Path(importlib.util.find_spec("silero_vad").origin).parent / "data/silero_vad.onnx"
        self.session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        self.state = np.zeros((2, n, 128), dtype=np.float32)
        self.tail = np.zeros((n, 64), dtype=np.float32)

    def step(self, frame):
        samples = np.concatenate((self.tail, frame), axis=1)
        self.tail = frame[:, -64:].copy()
        out, self.state = self.session.run(
            None, {"input": samples, "state": self.state, "sr": np.array(RATE, np.int64)}
        )
        return out[:, 0]


class VoicePrint:
    """Reusable local 3D-Speaker encoder. Enrollment never leaves memory."""

    def __init__(self, model):
        import sherpa_onnx as so

        if not Path(model).is_file():
            raise ValueError("Falta el modelo local 3D-Speaker. Ejecuta setup-macos.command.")
        self.model = so.SpeakerEmbeddingExtractor(
            so.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2, provider="cpu")
        )

    def __call__(self, wav):
        if len(wav) < RATE * 0.45 or np.max(np.abs(wav)) < 1e-6:
            raise ValueError("La muestra necesita voz audible.")
        stream = self.model.create_stream()
        stream.accept_waveform(RATE, np.ascontiguousarray(wav, dtype=np.float32))
        stream.input_finished()
        if not self.model.is_ready(stream):
            raise ValueError("Usa una muestra de voz más larga.")
        return unit(np.asarray(self.model.compute(stream), dtype=np.float32))


def unit(vector):
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm < 1e-8:
        raise ValueError("No se obtuvo una huella de voz válida.")
    return vector / norm


def correlation(frames):
    """Normalized cross-correlation over ±8 ms. Pre-emphasis reduces common room rumble."""
    x = np.diff(frames, axis=-1)
    x = x / np.sqrt(np.sum(x * x, axis=-1, keepdims=True) + 1e-10)
    spectra = rfft(x, n=1024, axis=-1)
    for a, b in combinations(range(len(frames)), 2):
        corr = irfft(spectra[a] * spectra[b].conj(), axis=-1)
        yield a, b, np.maximum(np.max(abs(corr[..., :129]), axis=-1), np.max(abs(corr[..., -128:]), axis=-1))


def calibrate(level, vad, *, online=False):
    n = len(level)
    floor = np.percentile(level, 8, axis=1)
    typical = np.array(
        [
            np.percentile(row[p > 0.55], 94) if (p > 0.55).sum() > 10 else np.percentile(row, 93)
            for row, p in zip(level, vad)
        ]
    )
    # Cap gain correction. A silent/ambient channel must not be normalized up to a voice.
    typical = np.maximum(typical, np.median(typical) - 7)
    typical = np.maximum(typical, floor + 10)
    if online:
        floor = np.minimum(floor, -48.0)
        typical = np.clip(typical, -36.0, -12.0)
    # A monologue must not train a gain boost on channels carrying only leakage.
    dominant = (level >= np.max(level, axis=0) - 2) & (vad > 0.5) & (level > typical.max() - 12)
    valid = dominant.sum(axis=1) >= min(15, max(4, level.shape[1] // 10))
    typical[~valid] = typical.max()
    typical = np.maximum(typical, typical.max() - 6)
    relative = level - typical[:, None]
    leak = np.full((n, n), -15.0, np.float32)
    for i in range(n):
        solo = (vad[i] > 0.55) & (relative[i] > -9)
        for j in range(n):
            if i == j:
                continue
            diff = relative[j] - relative[i]
            good = solo & (diff < -5)
            if good.sum() > 10:
                leak[i, j] = np.clip(np.percentile(diff[good], 52), -36, -7)
    return floor, typical, leak


def evidence(level, prob, calibration, correlations):
    """Continuous evidence shared by the file and live engines. Positive = likely leakage."""
    floor, typical, leak = calibration
    rel = level - typical[:, None]
    risk = np.zeros_like(level)
    strongest = np.zeros_like(level)
    for i, j, corr in correlations:
        for src, dst in ((i, j), (j, i)):
            gap = rel[src] - rel[dst]
            # Similar volume with independent waveforms is overlap, even if one mic is louder.
            similarity = np.clip((corr - 0.19) / 0.33, 0, 1)
            expected = -leak[src, dst]
            ratio = np.clip((gap - expected + 9) / 8, 0, 1)
            weight = np.clip((gap + 1) / 6, 0, 1)
            score = weight * (0.54 * ratio + 0.38 * similarity + 0.14 * np.clip((gap - 6) / 10, 0, 1))
            active = (prob[src] > 0.25) & (level[src] > floor[src] + 5)
            risk[dst] = np.maximum(risk[dst], np.where(active, score, 0))
            strongest[dst] = np.maximum(strongest[dst], np.where(active, similarity * weight, 0))
    return risk, strongest


def enroll(x, level, prob, risk, encode, sample=None):
    """Pick a coherent cluster from sustained, above-average *speech*, not isolated peaks."""
    if sample is not None:
        start, end = sample
        if not 0 <= start < end <= len(x) / RATE + 0.001 or not 1 <= end - start <= 30:
            raise ValueError("Selecciona de 1 a 30 s dentro de la pista.")
        if (prob[int(start / DT) : math.ceil(end / DT)] > 0.4).sum() * DT < 0.45:
            raise ValueError("No se detecta suficiente voz en la muestra seleccionada.")
        return encode(x[round(start * RATE) : round(end * RATE)]), [[start, end]]
    speech = (prob > 0.55) & (risk < 0.36)
    if speech.sum() < 17:
        return None, []
    baseline = float(np.mean(level[speech]))
    window = min(70, max(18, len(prob) // 3))
    candidates = []
    for start in range(0, len(prob) - window + 1, max(4, window // 5)):
        part = slice(start, start + window)
        usable = speech[part]
        if usable.mean() < 0.63:
            continue
        strength = float(np.mean(level[part][usable]))
        if strength >= baseline:
            candidates.append((strength - risk[part].mean() * 18, start))
    vectors, ranges = [], []
    for score, start in sorted(candidates, reverse=True):
        if any(abs(start * DT - r[0]) < window * DT for r in ranges):
            continue
        vectors.append(encode(x[start * HOP : (start + window) * HOP]))
        ranges.append([round(start * DT, 3), round((start + window) * DT, 3)])
        if len(vectors) >= 12:
            break
    if not vectors:
        return None, []
    matrix = np.stack(vectors)
    sims = matrix @ matrix.T
    weights = np.linspace(1.0, 0.6, len(matrix))
    anchor = np.argmax((sims > 0.38) @ weights)
    selected = np.flatnonzero(sims[anchor] > 0.38)
    return unit(weights[selected] @ matrix[selected]), [ranges[i] for i in selected]


def _verify(wav, prob, profiles, i, encode, progress):
    cosine = np.zeros_like(prob)
    rival = np.zeros_like(prob)
    known = [p for j, p in enumerate(profiles) if j != i and p is not None]
    if profiles[i] is None:
        return cosine, rival
    for a in range(0, len(prob), 48):
        b = min(len(prob), a + 48)
        if a % 480 == 0:
            progress(a / len(prob))
        if (prob[a:b] > 0.3).sum() < 4:
            continue
        clip = wav[max(0, a - 9) * HOP : (b + 9) * HOP]
        if len(clip) < RATE * 0.45 or np.max(abs(clip)) < 1e-6:
            continue
        vector = encode(clip)
        cosine[a:b] = vector @ profiles[i]
        rival[a:b] = max((vector @ v for v in known), default=0.0)
    return cosine, rival


def decide(level, prob, risk, similarity, own, other, calibration, manual=False):
    # Identity can rescue a quiet intervener. Never rely on cosine alone during double-talk.
    floor, typical = calibration
    rival = (other > 0.38) & (other - own > 0.15)
    match = (own > 0.42) & (own - other > 0.14)
    adjusted = np.clip(risk + 0.60 * rival - 0.42 * match, 0, 1)
    suppressed = (adjusted > 0.48) | ((similarity > 0.65) & (adjusted > 0.31))
    if manual:
        suppressed |= (own != 0) & (own < 0.14) & (prob > 0.4) & (level > floor + 7)
    voiced = (prob > 0.26) & (level > floor + 4)
    active = voiced & ~suppressed
    # Keep short reactions whose probability ramps up slowly.
    active |= (level > typical - 7) & (prob > 0.09) & (adjusted < 0.22) & ~suppressed
    return active, adjusted


def independent_reply(level, prob, risk, similarity, typical, competing):
    """Short direct speech inside a longer window dominated by another voice.

    A speaker embedding describes 48 frames at once. Only override it for at
    least three consecutive frames of strong, independent speech next to
    measurable leakage. Keep the identity decision in quiet, solo passages.
    """
    candidate = (
        competing & (prob > 0.55) & (level > typical - 6)
        & (risk < 0.2) & (similarity < 0.25)
    )
    sustained = minimum_filter1d(candidate, 3, mode="constant")
    near_leak = maximum_filter1d(risk, 31) > 0.55
    return candidate & maximum_filter1d(sustained, 3) & near_leak


class SpeechWindows:
    """Bounded, sample-exact views for VAD and random-access speaker enrollment."""

    def __init__(self, key, reader):
        self.reader = reader
        if reader.samplerate != RATE or reader.channels != 1 or not len(reader):
            raise ValueError(f"{key} debe ser audio mono a 16 kHz.")

    def __len__(self):
        return len(self.reader)

    def __getitem__(self, window):
        start, end, step = window.indices(len(self))
        if step != 1:
            raise ValueError("La muestra debe ser continua.")
        if end <= start:
            return np.empty(0, dtype=np.float32)
        if self.reader.tell() != start:
            self.reader.seek(start)
        return self.reader.read(end - start, dtype="float32")


def analyze(paths, targets, model, *, samples=None, embeddings=True, protected=None, progress=lambda f: None):
    """paths = {track_id: path}; all are references, only targets receive masks.

    Returns a JSON-safe calibration report and per-track frame decisions. No vectors on disk.
    """
    import soundfile as sf

    samples = samples or {}
    keys = list(paths)
    selected = [keys.index(k) for k in targets]
    if not selected or len(keys) < 2:
        raise ValueError("Para comparar micros marca al menos dos pistas de VOZ.")
    with ExitStack() as stack:
        data = [SpeechWindows(key, stack.enter_context(sf.SoundFile(path))) for key, path in paths.items()]
        return _analyze_windows(data, keys, selected, model, samples, embeddings, protected, progress)


def _analyze_windows(data, keys, selected, model, samples, embeddings, protected, progress):
    n = len(keys)
    frames = math.ceil(max(map(len, data)) / HOP)
    levels = np.empty((n, frames), np.float32)
    probs = np.empty_like(levels)
    correlations = {(a, b): np.empty(frames, np.float32) for a, b in combinations(range(n), 2)}
    vad = Speech(n)
    for a in range(0, frames, 256):
        b = min(frames, a + 256)
        chunk = np.zeros((n, (b - a) * HOP), np.float32)
        for i, x in enumerate(data):
            part = x[a * HOP : b * HOP]
            chunk[i, : len(part)] = part
        batch = chunk.reshape(n, b - a, HOP)
        levels[:, a:b] = db(batch)
        for k in range(b - a):
            probs[:, a + k] = vad.step(batch[:, k, :])
        for i, j, c in correlation(batch):
            correlations[i, j][a:b] = c
        progress(0.42 * b / frames)
    levels = 10 * np.log10(np.maximum(1e-10, uniform_filter1d(10.0 ** (levels / 10), 5, axis=1)))
    cal = calibrate(levels, probs)
    risk, sim = evidence(
        levels,
        maximum_filter1d(probs, 5, axis=1),
        cal,
        ((i, j, median_filter(c, 3)) for (i, j), c in correlations.items()),
    )
    risk = uniform_filter1d(risk, 5, axis=1)
    report = {"schema": "voice-focus/1", "frame_seconds": DT, "references": keys, "tracks": {}}
    profiles = [None] * n
    if embeddings:
        encode = VoicePrint(model)
        strong = (levels > cal[1][:, None] - 8) & (probs > 0.55)
        simultaneous = strong.sum(axis=0) > 1
    for i, key in enumerate(keys):
        manual = samples.get(key)
        ranges = []
        if embeddings:
            profiles[i], ranges = enroll(data[i], levels[i], probs[i], risk[i], encode, manual)
        report["tracks"][key] = dict(
            enabled=i in selected,
            noise_db=float(cal[0][i]),
            speech_db=float(cal[1][i]),
            leakage_db={
                keys[j]: round(float(cal[2][i, j] + cal[1][j] - cal[1][i]), 2) for j in range(n) if i != j
            },
            enrollment="manual" if manual and embeddings else "auto" if ranges else "acoustic",
            samples=ranges,
        )
        progress(0.42 + 0.08 * (i + 1) / n)
    masks = {}
    for pos, i in enumerate(selected):
        j = keys[i]
        own = other = np.zeros(frames, np.float32)
        if embeddings:
            own, other = _verify(
                data[i],
                probs[i],
                profiles,
                i,
                encode,
                lambda f, pos=pos: progress(0.5 + 0.49 * (pos + f) / len(selected)),
            )
        active, score = decide(
            levels[i],
            maximum_filter1d(probs[i], 5),
            risk[i],
            sim[i],
            own,
            other,
            (cal[0][i], cal[1][i]),
            bool(samples.get(j) and embeddings),
        )
        if embeddings and profiles[i] is not None:
            reply = independent_reply(levels[i], probs[i], risk[i], sim[i], cal[1][i], simultaneous)
            report["tracks"][j]["rescued_s"] = round(float((reply & ~active).sum()) * DT, 3)
            active |= reply
            score[reply] = risk[i][reply]
        active = median_filter(active, 3)
        for a, b in (protected or {}).get(j, []):
            region = slice(max(0, int(a / DT)), math.ceil(b / DT))
            active[region] = True
            score[region] = 0
        # Bridge short within-phrase gaps, then add ASR context. Never delete source samples.
        keep = maximum_filter1d(active, 9)
        masks[j] = dict(active=active, keep=keep, risk=score, prob=probs[i], own=own, other=other)
        report["tracks"][j].update(
            active_s=round(float(active.sum()) * DT, 3),
            rejected_s=round(float(((probs[i] > 0.45) & ~keep).sum()) * DT, 3),
            rejected=[
                [round(a * DT, 3), round(b * DT, 3)]
                for a, b in intervals((score > 0.48) & ~keep)
                if b - a >= 3
            ],
        )
        progress(0.5 + 0.49 * (pos + 1) / len(selected))
    return report, masks


def mask_audio(source, dest, keep):
    """Stream the analysis copy with short fades, preserving exact sample count."""
    import soundfile as sf

    with (
        sf.SoundFile(source) as src,
        sf.SoundFile(dest, "w", samplerate=RATE, channels=1, format="FLAC") as dst,
    ):
        for block_no, block in enumerate(src.blocks(blocksize=1024 * HOP, dtype="float32")):
            index = block_no * 1024
            mask = np.repeat(keep[max(0, index - 1) : index + 1025].astype(np.float32), HOP)
            offset = HOP if index else 0
            dst.write(block * uniform_filter1d(mask, 160)[offset : offset + len(block)])


def clean_words(tracks, masks):
    """Audit aligned words across N tracks and rebuild utterances, including partial repeats."""
    from bisect import bisect_left, bisect_right

    evidence_by_word = {}
    by_token = {}
    for key, (words, _) in tracks.items():
        mask = masks[key]
        for idx, w in enumerate(words):
            a, b = w["start"], w["end"]
            region = slice(int(max(a, 0) / DT), max(int(a / DT) + 1, math.ceil(b / DT)))
            power = mask["risk"][region]
            risk = float(np.mean(power)) if power.size else 0.0
            active = bool(np.any(mask["active"][region]))
            evidence_by_word[key, idx] = (risk, active)
            token = "".join(c for c in unicodedata.normalize("NFKD", w["word"].casefold()) if c.isalnum())
            if token:
                by_token.setdefault(token, []).append(((a + b) / 2, key, idx))
    drops = {}
    for group in by_token.values():
        group.sort()
        times = [r[0] for r in group]
        for mid, key, idx in group:
            risk, active = evidence_by_word[key, idx]
            if risk < 0.32 or (active and risk < 0.57):
                continue
            for _, other, pos in group[bisect_left(times, mid - 0.24) : bisect_right(times, mid + 0.24)]:
                if other == key:
                    continue
                alt, detected = evidence_by_word[other, pos]
                if detected and risk - alt > 0.24:
                    drops[key, idx] = dict(reason="cross_mic", primary_track=other, primary_index=pos)
                    break
    clean, audit = {}, []
    for key, (words, segments) in tracks.items():
        remaining, utterances = [], []
        previous = -1
        boundaries = [s["end"] for s in segments]
        for idx, w in enumerate(words):
            risk, active = evidence_by_word[key, idx]
            lost = drops.get((key, idx))
            if not lost and not active and risk >= 0.55:
                lost = dict(reason="leakage")
            if lost:
                audit.append(
                    dict(track=key, index=idx, start=w["start"], end=w["end"], risk=round(risk, 3), **lost)
                )
                continue
            seg = bisect_left(boundaries, (w["start"] + w["end"]) / 2)
            if not utterances or seg != previous or w["start"] - utterances[-1]["end"] > 0.75:
                utterances.append(
                    dict(id=len(utterances), speaker_id="MIC", start=w["start"], text="", word_indices=[])
                )
            row = utterances[-1]
            row.update(end=w["end"], text=(row["text"] + " " + w["word"]).strip())
            row["word_indices"].append(len(remaining))
            remaining.append(
                dict(w, speaker_id="MIC", speaker_assignment="microphone", bleed_risk=round(risk, 3))
            )
            previous = seg
        clean[key] = (remaining, utterances)
    return clean, audit


class LiveDetector:
    """Online form of the same detector. Input [n_mics,512], output one bool per mic."""

    def __init__(self, count, model=None, examples=None):
        from collections import deque

        self.speech = Speech(count)
        self.count = count
        self.energy = deque(maxlen=938)
        self.vad = deque(maxlen=938)
        self.audio = deque(maxlen=54)
        self.evidence = deque(maxlen=5)
        self.frames = 0
        self.encoder = VoicePrint(model) if model else None
        self.profiles = [None] * count
        self.fixed = set()
        self.strength = np.full(count, -100.0)
        self.identity = np.zeros((count, 2))
        for i, wav in (examples or {}).items():
            if self.encoder:
                self.profiles[i] = self.encoder(wav)
                self.fixed.add(i)
        self.cal = (np.full(count, -66.0), np.full(count, -24.0), np.full((count, count), -15.0))

    def step(self, frame):
        frame = np.asarray(frame, dtype=np.float32)
        if frame.shape != (self.count, HOP):
            raise ValueError("Se requiere un cuadro de 512 muestras a 16 kHz por canal.")
        self.frames += 1
        self.audio.append(frame.copy())
        self.vad.append(self.speech.step(frame))
        self.energy.append(db(frame))
        if self.frames % 48 == 0:
            self.cal = calibrate(np.array(self.energy).T, np.array(self.vad).T, online=True)
        p = np.maximum.reduce(list(self.vad)[-4:])
        level = np.median(list(self.energy)[-3:], axis=0)
        risk, sim = evidence(level[:, None], p[:, None], self.cal, correlation(frame[:, None, :]))
        self.evidence.append(risk[:, 0])
        risk = np.mean(self.evidence, axis=0)
        # One short embedding at a time, staggered across microphones.
        if self.encoder and len(self.audio) >= 48 and self.frames % max(3, 24 // self.count) == 0:
            i = (self.frames // max(3, 24 // self.count)) % self.count
            self.identity[i] = 0
            recent = np.array(list(self.vad)[-48:])[:, i]
            if (recent > 0.45).sum() >= 19 and p[i] > 0.2:
                wave = np.concatenate([block[i] for block in list(self.audio)[-48:]])
                if np.max(abs(wave)) > 1e-6:
                    vec = self.encoder(wave)
                    strength = float(np.mean(np.array(list(self.energy)[-48:])[:, i]))
                    if self.profiles[i] is not None:
                        self.identity[i, 0] = float(vec @ self.profiles[i])
                    self.identity[i, 1] = max(
                        (float(vec @ v) for j, v in enumerate(self.profiles) if i != j and v is not None),
                        default=0.0,
                    )
                    if (
                        i not in self.fixed
                        and strength > self.strength[i]
                        and risk[i] < 0.25
                        and strength > self.cal[1][i] - 9
                        and (recent > 0.45).mean() > 0.72
                        and strength >= max(np.mean(np.array(list(self.energy)[-48:]), axis=0)) - 2
                    ):
                        self.profiles[i] = vec
                        self.strength[i] = strength
        own, other = self.identity.T
        # A voiceprint spans 1.5 s. Do not veto a new, much stronger local voice
        # with the embedding of the previous turn.
        other = np.where(level >= max(level) - 2, 0, other)
        active, _ = decide(level, p, risk, sim[:, 0], own, other, self.cal[:2])
        for i in self.fixed:
            if other[i] > 0.42 and own[i] < 0.18:
                active[i] = False
        return active, level
