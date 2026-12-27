#!/usr/bin/env python3
"""
align.py — Corrige los timestamps de palabra de whisper con ALINEACIÓN FORZADA.

whisper transcribe bien las palabras pero sus tiempos son flojos (a veces pega
varias palabras + silencio + respiración en una sola "palabra" de varios
segundos). Eso rompe la detección de respiraciones (el respiro queda "dentro" de
una palabra en vez de en un hueco). Este módulo re-alinea el texto de whisper
contra el audio a nivel acústico usando el modelo MMS de torchaudio (multilingüe,
soporta español, corre en CPU) → bordes de palabra precisos (~20 ms).

El modelo dice qué letra suena en cada fotograma de 20 ms y `_path` busca el camino que
mejor las encaja, en orden. El silencio también es una respuesta suya, así que por sí solo
no impide que una palabra lo cruce, y las cifras y las risas no las oye. Por eso el camino
cuenta además con la energía del audio y con lo lejos que queda de los tiempos de whisper.

Beneficio doble: además de arreglar la detección de respiraciones, deja los
timestamps precisos para sincronizar motion-graphics.

No agrega dependencias: usa torchaudio (ya instalado). Descarga el modelo MMS
(~1.2 GB) la primera vez, a ~/.cache/torch.

API:  align_words(audio, words, log_cb=None) -> words con start/end corregidos.
"""
from __future__ import annotations

import re
import unicodedata

import numpy as np

from torch_worker import isolated

_MODEL = None


def unload():
    """Suelta el modelo MMS cacheado (liberar RAM/VRAM)."""
    global _MODEL
    _MODEL = None


def available() -> bool:
    # find_spec en vez de importar: torchaudio arrastra torch (~2 s) y la GUI llama
    # esto al construirse (arranque — 2026-07-20). MMS_FA existe en todo torchaudio >= 2.1
    # (pin del proyecto); si faltara, _load() falla con error claro al alinear.
    from importlib.util import find_spec
    try:
        return find_spec("torchaudio") is not None
    except Exception:
        return False


def _load():
    global _MODEL
    if _MODEL is None:
        import torchaudio

        import hardware
        if not hasattr(torchaudio.pipelines, "MMS_FA"):
            raise RuntimeError("MMS necesita torch/torchaudio 2.8.0; repara la instalación.")
        b = torchaudio.pipelines.MMS_FA
        if hardware.gpu_prefer() and hardware.mps_available():
            model = b.get_model()
            try:
                model.to("mps")
            except RuntimeError:
                model.to("cpu")
        else:
            model, _dev = hardware.load_model_safe(lambda d: b.get_model().to(d))
        _MODEL = model
    return _MODEL


RATE = 16000
WINDOW = 32                                         # segundos de audio que puede abarcar un lote
METAL = 8                                           # en la GPU del Mac, los lotes se completan a múltiplos de estos segundos
REPEAT = 5                                          # últimas palabras de un lote, que decide el siguiente
LETTERS = "-aienoutsrmkldghybpwcvjzf'qx*"           # lo que distingue el MMS. «-» es silencio y «*», lo que sea
# En logaritmos, como las probabilidades del modelo:
NEAR = 2.0                                          # pierde una letra a un segundo o más de donde la oyó Whisper
GAP = 0.2                                           # pierde una palabra por cada fotograma entre sus letras en que calla el audio
FLOOR = -8.0                                        # lo peor que puntúa una letra, por si whisper escribió otra


def _letters(word: str) -> str:
    """Lo que se busca en el audio: minúsculas sin acentos (ñ→n), y «*» por cada cifra o signo que se lee y el
    modelo no conoce. Los signos de puntuación no suenan."""
    w = "".join(c for c in unicodedata.normalize("NFKD", word).lower() if not unicodedata.combining(c))
    w = "".join(c if "a" <= c <= "z" or c == "'" else "*" for c in w
                if c == "'" or c.isalnum() or c in "%&" or unicodedata.category(c)[0] == "S")
    return re.sub(r"\*+", "*", w) if w.strip("'") else ""


def _pieces(words, i, floor, total, batch, margin):
    """Los trozos de audio del lote que empieza en `i`, y la palabra que lo sigue. Los silencios largos no entran:
    así un lote oye los dos lados, porque Whisper puede dejar una palabra en el que no es."""
    pieces = []
    for j in range(i, min(len(words), i + batch)):
        a = max(0.0, min(total, max(floor, words[j]["start"])) - margin)
        b = min(total, max(floor, words[j]["end"]) + margin)
        if pieces and a <= pieces[-1][1]:
            grown = [*pieces[:-1], (pieces[-1][0], max(b, pieces[-1][1]))]
        else:
            grown = [*pieces, (a, b)]
        if pieces and sum(b - a for a, b in grown) > WINDOW:
            return pieces, j
        pieces = grown
    return pieces, j + 1


def _path(silence, letters, inside, quiet):
    """La letra que suena en cada fotograma, o -1, por el camino más probable. `letters` es [fotogramas, letras] e
    `inside` dice qué letras siguen a otra de su palabra y `quiet`, en qué fotogramas calla el audio: en «Faaatal» el
    modelo también calla, pero la voz sigue. None si no caben."""
    frames, count = letters.shape
    if frames < count:
        return None
    states = 2 * count + 1                          # silencio, letra, silencio, letra… silencio
    gain = np.empty((frames, states))
    gain[:, ::2], gain[:, 1::2] = silence[:, None], letters
    gain[:, :-1:2] -= GAP * inside * quiet[:, None]
    score = np.where(np.arange(states) < 2, gain[0], -np.inf)
    came = np.zeros((frames, states), dtype=np.int8)
    options = np.full((3, states), -np.inf)         # sigue donde estaba, avanza uno o salta un silencio
    for t in range(1, frames):
        options[0], options[1, 1:], options[2, 3::2] = score, score[:-1], score[1:-2:2]
        came[t] = options.argmax(0)
        score = options.max(0) + gain[t]
    state = states - 1 - int(score[-2] > score[-1])
    path = np.empty(frames, dtype=int)
    for t in range(frames - 1, -1, -1):
        path[t] = state
        state -= int(came[t, state])
    return np.where(path % 2, path // 2, -1)


def _place(words, texts, emission, sound, cuts, floor):
    """{palabra: (inicio, final)} de un lote. Donde el modelo no oye nada, y con las cifras es siempre así, decide la
    voz más cercana a los tiempos de Whisper."""
    edges = np.linspace(0, len(sound), len(emission) + 1).astype(int)
    clock = np.concatenate([np.arange(a, b) for a, b in cuts])
    starts, ends = clock[edges[:-1]] / RATE, (clock[edges[1:] - 1] + 1) / RATE
    level = np.sqrt(np.add.reduceat(sound.astype(float) ** 2, edges[:-1]) / np.diff(edges))
    loud = np.where(level > 0.03 * np.percentile(level, 95), 1, -1)     # 30 dB por debajo de la voz, calla
    heard = starts >= floor - 0.001                                     # lo de antes es de otras palabras
    emission, starts, ends, loud = emission[heard], starts[heard], ends[heard], loud[heard]
    owner = np.array([k for k, text in texts.items() for _ in text], dtype=int)
    if not len(owner):
        return {}
    letters = [LETTERS.index(c) for text in texts.values() for c in text]
    t = np.arange(len(emission))[:, None]
    first = np.searchsorted(ends, [words[k]["start"] for k in owner])
    last = np.searchsorted(starts, [words[k]["end"] for k in owner])
    # Pasado un segundo da igual cuánto: Whisper se come silencios enteros.
    far = np.clip(np.maximum(first - t, t - last) * (edges[-1] / RATE / (len(edges) - 1)), 0, 1)
    score = np.maximum(emission[:, letters], FLOOR) + loud[:, None] - NEAR * far
    path = _path(emission[:, 0], score, np.append(False, owner[1:] == owner[:-1]), loud < 0)
    if path is None:
        return {}
    of = np.where(path < 0, -1, owner[path])
    return {k: (float(starts[at[0]]), float(ends[at[-1]])) for k in texts if len(at := np.flatnonzero(of == k))}


def _metal(model, sound):
    """Lo mismo que el modelo entero, con el audio completado con silencio y su largo aparte, para que no cuente. Metal
    guarda un programa y su memoria por cada largo distinto: con uno por lote, un episodio de una hora pasaba de 20 GB."""
    import torch

    seg = torch.from_numpy(sound)
    seg = torch.nn.functional.layer_norm(seg, seg.shape)
    seg = torch.nn.functional.pad(seg, (0, -len(seg) % (METAL * RATE)))
    found, frames = model.model(seg.unsqueeze(0).to("mps"), torch.tensor([len(sound)], device="mps"))
    found = torch.log_softmax(found[0, :int(frames[0])], -1)
    found = torch.nn.functional.pad(found, (0, 1)).cpu().numpy()    # «*», lo que sea
    torch.mps.empty_cache()
    return found


def _emission(model, sound, log_cb=None):
    """Probabilidades del modelo para un lote de audio: [fotogramas, letras], en logaritmos."""
    import torch

    seg = torch.from_numpy(sound).unsqueeze(0)
    dev = next(model.parameters()).device
    with torch.inference_mode():
        try:
            return _metal(model, sound) if dev.type == "mps" else model(seg.to(dev))[0][0].cpu().numpy()
        except RuntimeError:
            if dev.type != "mps":
                raise
            if log_cb:
                log_cb("MMS no pudo completar el lote en Metal. Reintentando en CPU.")
            model.cpu()                             # también para los lotes que quedan
            torch.mps.empty_cache()
            return model(seg)[0][0].numpy()


@isolated
def align_words(audio, words, *, batch=120, margin=1.0, log_cb=None,
                progress_cb=None, cancel=None) -> list[dict]:
    """Devuelve una copia de `words` con start/end re-alineados. Procesa por lotes
    de `batch` palabras (ventana de audio acotada → memoria y CPU controladas).
    Los números van a la voz más cercana a sus tiempos de whisper y un signo suelto no
    dura nada. Si un lote falla, conserva los tiempos originales de ese lote.
    Ninguna palabra empieza antes de que acabe la anterior.
    Límite conocido: la primera palabra tras una pausa larga puede quedarse antes de ella, donde la puso whisper.
    `progress_cb(frac 0..1, eta_seg|None)` se llama por lote."""
    import torch

    import hardware

    # Hilos de CPU y dispositivo salen de la config global (pestaña Ajustes): por defecto
    # TODOS los hilos lógicos (torch de fábrica usa un nº conservador). Este paso es
    # CPU/GPU-bound y pesado, saturar la CPU acelera mucho. (set_num_interop NO se toca:
    # puede tirar si torch ya hizo trabajo paralelo en el proceso.)
    hardware.apply_torch_threads()

    model = _load()
    dev = next(model.parameters()).device
    if log_cb:
        log_cb(f"Alineador MMS en {dev.type.upper()} · usando {torch.get_num_threads()} hilos.")
    from speech_windows import samples
    with samples(audio) as wav:
        return _align(wav, words, model, dev, batch, margin, log_cb, progress_cb, cancel)


def _align(wav, words, model, dev, batch, margin, log_cb, progress_cb, cancel):
    import time

    import hardware

    total = len(wav) / RATE
    out = [dict(w) for w in words]
    texts = [_letters(w["word"]) for w in words]
    t_start = time.time()

    i, floor = 0, 0.0                               # la siguiente palabra y dónde acaba la anterior
    while i < len(words):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("alineación MMS cancelada")
        pieces, j = _pieces(words, i, floor, total, batch, margin)
        if sum(b - a for a, b in pieces) > WINDOW:
            raise RuntimeError(f"Palabra con duración anómala en {words[i]['start']:.3f}s; revisa la transcripción.")
        cuts = [(int(a * RATE), int(b * RATE)) for a, b in pieces]
        sound = np.concatenate([wav[a:b] for a, b in cuts])
        # Las últimas palabras se repiten en el lote siguiente, donde se oye lo que viene detrás.
        done = j if j == len(words) else max(i + 1, j - REPEAT)
        found, source = {}, "whisper_unalignable"
        try:
            found = _place(words, {k: texts[k] for k in range(i, j) if texts[k]},
                           _emission(model, sound, log_cb), sound, cuts, floor)
        except Exception as e:
            if dev.type == "cuda" and hardware.is_cuda_oom(e):
                raise
            source = "whisper_fallback"
            if log_cb:
                log_cb(f"(lote {i}: alineación falló, conservo tiempos de whisper — {e})")
        for k in range(i, done):
            w = out[k]
            if k in found:
                start, end = found[k]
                w["alignment_source"] = "mms_interpolated" if texts[k] == "*" else "mms"
            elif not texts[k]:                      # un signo suelto no dura nada
                start = end = floor or w["start"]
                w["alignment_source"] = "mms_interpolated"
            else:
                start, end = w["start"], w["end"]
                w["alignment_source"] = source
            w["start"] = round(max(floor, start), 3)
            w["end"] = floor = round(max(floor, start, end), 3)

        i = done
        if progress_cb:
            frac = done / len(words)
            el = time.time() - t_start
            eta = (el / frac - el) if frac > 0.05 else None
            progress_cb(frac, eta)
        if log_cb:
            log_cb(f"Alineando timestamps… {done}/{len(words)} palabras")
    return out
