"""Sample-exact random access to the project's normalized mono 16 kHz tracks."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np

import hardware

RATE = 16000
MIN_LONG = 600 * RATE
FRAME = 512
VAD_WINDOW = 10_000 * FRAME
SPEECH_LIMIT = 180 * RATE


class SpeechWindows:
    """Bounded, sample-exact views for VAD and random-access speaker enrollment."""

    def __init__(self, key, reader):
        self.key = key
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
        with hardware.reading_audio(self.key):
            if self.reader.tell() != start:
                self.reader.seek(start)
            return self.reader.read(end - start, dtype="float32")


def large_mono(path):
    import soundfile as sf

    try:
        info = sf.info(str(path))
    except (RuntimeError, OSError):
        return None
    if (
        info.format in ("WAV", "WAVEX", "FLAC")
        and info.frames >= MIN_LONG
        and info.channels == 1
        and info.samplerate == RATE
    ):
        return info
    return None


@contextmanager
def samples(path):
    if large_mono(path):
        import soundfile as sf

        with sf.SoundFile(path) as reader:
            yield SpeechWindows(path, reader)
    else:
        import audiocache

        yield audiocache.load(path, sr=RATE)


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Transcripción cancelada.")


def probabilities(data, session, cancel, progress):
    """Stream the Silero v6 ONNX inputs used by faster-whisper 1.2.1.

    Keep the recurrent state and 64 samples across reads. A fresh detector at
    every boundary changes speech decisions even with several seconds of overlap.
    """
    h = np.zeros((1, 1, 128), dtype=np.float32)
    c = np.zeros_like(h)
    previous = np.zeros(64, dtype=np.float32)
    for start in range(0, len(data), VAD_WINDOW):
        check_cancel(cancel)
        end = min(len(data), start + VAD_WINDOW)
        block = data[start:end]
        if end == len(data):
            # The reference always feeds a padded final frame, even at an exact boundary.
            block = np.pad(block, (0, FRAME - len(block) % FRAME))
            # Silero v6 zeroes this context in-place before rolling it to frame 0.
            block[-64:] = 0
        frames = block.reshape(-1, FRAME)
        inputs = np.empty((len(frames), FRAME + 64), dtype=np.float32)
        inputs[:, 64:] = frames
        inputs[0, :64] = previous
        inputs[1:, :64] = frames[:-1, -64:]
        previous = frames[-1, -64:].copy()
        # Match the encoder batch limit, including the extra padding frame.
        for pos in range(0, len(inputs), 10_000):
            check_cancel(cancel)
            scores, h, c = session.run(
                None, {"input": inputs[pos : pos + 10_000], "h": h, "c": c}
            )
            yield from scores.reshape(-1)
        if progress:
            progress(0.05 * end / len(data), None)


def regions(scores, length):
    """Default VAD hysteresis, two seconds of silence, 400 ms padding per side."""
    spans = []
    onset = quiet = None
    pad = int(0.4 * RATE)
    for i, score in enumerate(scores):
        t = i * FRAME
        if score >= 0.5:
            if onset is None:
                onset = t
            quiet = None
        elif score < 0.35 and onset is not None:
            if quiet is None:
                quiet = t
            elif t - quiet >= 2 * RATE:
                spans.append((max(0, onset - pad), quiet + pad))
                onset = quiet = None
    if onset is not None and onset < length:
        spans.append((max(0, onset - pad), length))
    return spans


def batches(data, spans):
    """Split between speech regions. In a continuous monologue prefer a low-energy pause."""
    group = []
    size = 0
    for a, end in spans:
        while a < end:
            if size and size + end - a > SPEECH_LIMIT:
                yield group
                group = []
                size = 0
            b = end
            if b - a > SPEECH_LIMIT:
                # Search 100 ms bins in the preceding 15 seconds. Preserve every sample.
                start = a + SPEECH_LIMIT - 15 * RATE
                block = data[start : a + SPEECH_LIMIT].reshape(-1, RATE // 10)
                energy = np.sum(block * block, axis=1)
                b = start + int(np.argmin(energy)) * (RATE // 10) + RATE // 20
            group.append({"start": a, "end": b})
            size += b - a
            a = b
    if group:
        yield group


def transcribe_long(model, path, lang, cancel, progress):
    """Match faster-whisper's VAD time map without materializing hours of PCM or features."""
    meta = large_mono(path)
    if not meta:
        return None
    info = SimpleNamespace(
        duration=meta.frames / RATE, language=lang or None, language_probability=1.0
    )

    def generate():
        import soundfile as sf
        from faster_whisper.transcribe import restore_speech_timestamps
        from faster_whisper.vad import get_vad_model

        with sf.SoundFile(path) as reader:
            data = SpeechWindows(path, reader)
            scores = probabilities(data, get_vad_model().session, cancel, progress)
            chunks = regions(scores, len(data))
            seq = 0
            for group in batches(data, chunks):
                check_cancel(cancel)
                wav = np.concatenate([data[p["start"] : p["end"]] for p in group])
                segments, result = model.transcribe(
                    wav,
                    language=info.language,
                    word_timestamps=True,
                    vad_filter=False,
                    beam_size=5,
                )
                if not seq:
                    info.language = result.language
                    info.language_probability = result.language_probability
                for segment in restore_speech_timestamps(segments, group, RATE):
                    check_cancel(cancel)
                    seq += 1
                    segment.id = seq
                    yield segment
            check_cancel(cancel)

    return generate(), info
