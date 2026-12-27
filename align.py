#!/usr/bin/env python3
"""
align.py — Corrige los timestamps de palabra de whisper con ALINEACIÓN FORZADA.

whisper transcribe bien las palabras pero sus tiempos son flojos (a veces pega
varias palabras + silencio + respiración en una sola "palabra" de varios
segundos). Eso rompe la detección de respiraciones (el respiro queda "dentro" de
una palabra en vez de en un hueco). Este módulo re-alinea el texto de whisper
contra el audio a nivel acústico usando el modelo MMS de torchaudio (multilingüe,
soporta español, corre en CPU o en la GPU) → bordes de palabra precisos (~20 ms).

Beneficio doble: además de arreglar la detección de respiraciones, deja los
timestamps precisos para sincronizar motion-graphics.

No agrega dependencias: usa torchaudio (ya instalado). Descarga el modelo MMS
(~1.2 GB) la primera vez, a ~/.cache/torch.

API:  align_words(audio, words, log_cb=None) -> words con start/end corregidos.
"""
from __future__ import annotations

import unicodedata
from pathlib import Path

from torch_worker import isolated

_MODEL = _TOK = _ALN = None


def unload():
    """Suelta el modelo MMS cacheado (liberar RAM/VRAM)."""
    global _MODEL, _TOK, _ALN
    _MODEL = _TOK = _ALN = None


def available() -> bool:
    # find_spec en vez de importar: torchaudio arrastra torch (~2 s) y la GUI llama
    # esto al construirse (arranque — 2026-07-20). Los atributos forced_align/MMS_FA
    # existen en todo torchaudio >= 2.1 (pin del proyecto); si faltaran, _load()
    # falla con error claro al alinear.
    from importlib.util import find_spec
    try:
        return find_spec("torchaudio") is not None
    except Exception:
        return False


def _load():
    global _MODEL, _TOK, _ALN
    if _MODEL is None:
        import torch
        import torchaudio

        import hardware
        if not hasattr(torchaudio.pipelines, "MMS_FA") or not hasattr(torchaudio.functional, "forced_align"):
            raise hardware.UserError("MMS necesita torch/torchaudio 2.8.0; repara la instalación.")
        b = torchaudio.pipelines.MMS_FA

        def read():
            with hardware.reading_model("de alineación (MMS)", Path(torch.hub.get_dir()) / "checkpoints/model.pt"):
                return b.get_model()

        model, _dev = hardware.load_model_safe(lambda d: read().to(d))
        _MODEL, _TOK, _ALN = model, b.get_tokenizer(), b.get_aligner()
    return _MODEL, _TOK, _ALN


def _norm(word: str) -> str:
    """Normaliza a la tabla del MMS: minúsculas, sin acentos (ñ→n), solo [a-z']."""
    w = unicodedata.normalize("NFKD", word)
    w = "".join(c for c in w if not unicodedata.combining(c))
    return "".join(c for c in w.lower() if ("a" <= c <= "z") or c == "'")


WINDOW = 32                                         # segundos que puede abarcar un lote


def _emission(model, seg, dev):
    """Probabilidades del modelo para un lote de audio [1, muestras]."""
    import torch
    import torch.nn.functional as F

    if dev.type != "mps":
        return model(seg.to(dev))[0].cpu()
    # Metal guarda memoria por cada longitud distinta y no la suelta: con una hora de audio eran 13 GB. Todos los
    # lotes miden lo mismo y el modelo ignora el relleno. La normalización se hace antes, solo con el audio.
    padded = F.pad(F.layer_norm(seg, seg.shape), (0, WINDOW * 16000 - seg.shape[1]))
    logits, frames = model.model(padded.to(dev), torch.tensor([seg.shape[1]], device=dev))
    emission = logits.cpu()[:, :int(frames[0])].log_softmax(-1)
    if not torch.isfinite(emission).all():
        raise FloatingPointError("Metal devolvió valores no válidos")
    return F.pad(emission, (0, 1))                  # la columna «cualquier cosa» que añade torchaudio


@isolated
def align_words(audio, words, *, batch=120, margin=0.5, log_cb=None,
                progress_cb=None, cancel=None) -> list[dict]:
    """Devuelve una copia de `words` con start/end re-alineados. Procesa por lotes
    de `batch` palabras (ventana de audio acotada → memoria y CPU controladas).
    Las palabras que no se pueden alinear (números, puntuación) se interpolan entre
    vecinas. Si un lote falla, conserva los tiempos originales de ese lote.
    `progress_cb(frac 0..1, eta_seg|None)` se llama por lote."""
    import torch

    import hardware

    # Hilos de CPU y dispositivo salen de la config global (pestaña Ajustes): por defecto
    # TODOS los hilos lógicos (torch de fábrica usa un nº conservador). Este paso es
    # CPU/GPU-bound y pesado, saturar la CPU acelera mucho. (set_num_interop NO se toca:
    # puede tirar si torch ya hizo trabajo paralelo en el proceso.)
    hardware.apply_torch_threads()

    model, tok, aln = _load()
    dev = next(model.parameters()).device
    if log_cb:
        extra = f" · usando {torch.get_num_threads()} hilos" if dev.type == "cpu" else ""
        log_cb(f"Alineador MMS en {hardware.device_name(dev.type)}{extra}.")
    from speech_windows import samples
    with samples(audio) as wav:
        return _align(wav, words, model, tok, aln, dev, batch, margin, log_cb, progress_cb, cancel)


def _align(wav, words, model, tok, aln, dev, batch, margin, log_cb, progress_cb, cancel):
    import time

    import torch

    import hardware

    total = len(wav) / 16000.0
    out: list[dict] = []
    n_words = len(words)
    t_start = time.time()

    i = 0
    while i < len(words):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("alineación MMS cancelada")
        grp = words[i:i + batch]
        # Un lote contado por palabras podía abarcar minutos de silencio.
        while len(grp) > 1 and grp[-1]["end"] - grp[0]["start"] > 30.0:
            grp = grp[:-1]
        consumed = len(grp)
        norms = [_norm(w["word"]) for w in grp]
        idxs = [k for k, n in enumerate(norms) if n]        # posiciones alineables
        if not idxs:
            out.extend({**w, "alignment_source": "whisper_unalignable"} for w in grp)
            i += consumed
            continue

        t0 = max(0.0, grp[0]["start"] - margin)
        t1 = min(total, grp[-1]["end"] + margin)
        if t1 - t0 > WINDOW:
            raise hardware.UserError(f"Palabra con duración anómala en {t0:.3f}s; revisa la transcripción.")
        seg = torch.tensor(wav[int(t0 * 16000):int(t1 * 16000)]).unsqueeze(0)
        trans = [norms[k] for k in idxs]

        newtimes: dict[int, tuple] = {}
        heard = False                               # ¿dio el modelo un resultado válido?
        try:
            with torch.inference_mode():
                emission = _emission(model, seg, dev)
            heard = True
            spans = aln(emission[0], tok(trans))
            ratio = seg.size(1) / emission.size(1) / 16000.0
            for j, k in enumerate(idxs):
                s = spans[j]
                newtimes[k] = (round(s[0].start * ratio + t0, 3),
                               round(s[-1].end * ratio + t0, 3))
        except Exception as e:
            if dev.type == "cuda" and hardware.is_cuda_oom(e):
                raise
            if dev.type == "mps" and not heard:
                raise                           # falló la GPU: torch_worker repite la pista en la CPU
            if log_cb:
                log_cb(f"(lote {i}: alineación falló, conservo tiempos de whisper — {e})")

        for k, w in enumerate(grp):
            nw = dict(w)
            if k in newtimes:
                nw["start"], nw["end"] = newtimes[k]
                nw["alignment_source"] = "mms"
            elif newtimes:                                  # interpolar no-alineable
                prev = max([x for x in newtimes if x < k], default=None)
                nxt = min([x for x in newtimes if x > k], default=None)
                if prev is not None:
                    nw["start"] = newtimes[prev][1]
                    nw["end"] = round((newtimes[prev][1] + (newtimes[nxt][0] if nxt is not None
                                       else newtimes[prev][1] + 0.1)) / 2, 3)
                    nw["alignment_source"] = "mms_interpolated"
                else:
                    nw["alignment_source"] = "whisper_unalignable"
            else:
                nw["alignment_source"] = "whisper_fallback"
            out.append(nw)

        i += consumed
        done = min(i, n_words)
        if progress_cb:
            frac = done / n_words
            el = time.time() - t_start
            eta = (el / frac - el) if frac > 0.05 else None
            progress_cb(frac, eta)
        if log_cb:
            log_cb(f"Alineando timestamps… {done}/{n_words} palabras")
    return out
