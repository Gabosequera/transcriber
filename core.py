"""
core.py — Transcripción word-level con faster-whisper. Sin GUI: solo la lógica.

La app (app.py) importa esto y llama a `transcribe(...)`. También se puede usar suelto
desde la consola. Genera:
  <nombre>.words.json     → cada palabra con start/end (la fuente de verdad para sync)
  <nombre>.segments.json  → frases con timestamps
  <nombre>.srt            → subtítulos
  <nombre>.cues.md        → guion legible para anotar dónde entra cada gráfica
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import site
import string
import subprocess
import time
from pathlib import Path

import align
import hardware
import torch_worker
from editorial_io import require_writable

WEIGHTS = {"tiny": "75 MB", "base": "145 MB", "small": "0,5 GB", "medium": "1,5 GB", "large-v3": "3,1 GB",
           "large-v3-turbo": "1,6 GB"}
MODELS = list(WEIGHTS)
AUDIO_EXTS = [".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".wma", ".mp4", ".mov"]


# ------------------------------------------------------------------ CUDA libs --
def _preload_cuda_libs() -> None:
    """
    Deja las libs CUDA de los paquetes pip (nvidia-cublas / nvidia-cudnn) accesibles
    para CTranslate2, aunque no se haya preparado el entorno. MULTIPLATAFORMA:
      · Linux:   libs `.so` en `nvidia/*/lib`  → LD_LIBRARY_PATH + preload con ctypes.
      · Windows: DLLs `.dll` en `nvidia/*/bin` → PATH + os.add_dll_directory().
    Silencioso si no hay GPU / no están las libs.
    """
    is_win = os.name == "nt"
    subdir = "bin" if is_win else "lib"       # layout de las wheels según SO
    pattern = "*.dll" if is_win else "*.so*"

    dirs: list[str] = []
    bases = list(site.getsitepackages())
    try:
        bases.append(site.getusersitepackages())
    except Exception:
        pass
    for base in bases:
        nv = Path(base) / "nvidia"
        if not nv.is_dir():
            continue
        # descubrir TODOS los paquetes nvidia/* (cublas, cudnn, cuda_runtime, cufft…), no solo
        # cublas/cudnn: más robusto si CTranslate2 necesita otra lib o cambia el layout de las wheels.
        # Ordenado alfabético → cublas antes que cudnn (orden de dependencias en el preload de Linux).
        for pkgdir in sorted(nv.iterdir()):
            d = pkgdir / subdir
            if d.is_dir():
                dirs.append(str(d))
    if not dirs:
        return

    if is_win:
        # Windows: basta con dejar las carpetas en la ruta de búsqueda de DLLs. No se
        # hace el preload con ctypes/RTLD_GLOBAL (es de Linux) ni existe el problema de
        # NVBLAS que había allá.
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
        for d in dirs:
            try:
                os.add_dll_directory(d)   # py3.8+: necesario para que CTranslate2 las encuentre
            except (OSError, AttributeError):
                pass
        return

    # Linux: LD_LIBRARY_PATH + preload con ctypes (cublas primero, luego cudnn)
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(dirs + [os.environ.get("LD_LIBRARY_PATH", "")])
    for d in dirs:
        for so in sorted(glob.glob(os.path.join(d, pattern))):
            # NUNCA precargar NVBLAS con RTLD_GLOBAL: es un shim que intercepta el BLAS
            # de CPU (sgemm…) para reenviarlo a la GPU. Con sus símbolos en el namespace
            # global, torch-CPU (el VAD Silero) resuelve su BLAS a NVBLAS, que sin un
            # "CPU Blas library" configurado segfaultea el proceso entero (SIGSEGV, exit
            # 139) sin traceback → la app se cerraba sola. CTranslate2 no usa NVBLAS.
            if "nvblas" in os.path.basename(so).lower():
                continue
            try:
                ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass


_preload_cuda_libs()


# -------------------------------------------------------------- device probing --
def cuda_device_count() -> int:
    """Nº de GPUs que CTranslate2 puede usar (0 = solo CPU)."""
    return hardware.ct2_cuda_count()


def gpu_name() -> str | None:
    """Nombre de la GPU vía nvidia-smi, o None. Es también la detección BARATA de GPU
    para la GUI (arranque): importar ctranslate2 solo para contar GPUs arrastra torch
    (~3 s medidos 2026-07-20). Si nvidia-smi ve una GPU se OFRECE el modo GPU; el
    chequeo real (cuda_device_count) corre recién al transcribir en resolve_device,
    que cae a CPU si CTranslate2 no puede usarla."""
    flags = {"creationflags": 0x08000000} if os.name == "nt" else {}   # sin flash de consola
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, **flags,
        )
        name = out.stdout.strip().splitlines()[0].strip() if out.stdout.strip() else ""
        return name or None
    except Exception:
        return None


def resolve_device(device: str) -> str:
    """'auto' → según la config global (preferir GPU) y disponibilidad. Devuelve el
    device efectivo ('cuda', 'mps' en el Mac, o 'cpu')."""
    if device == "auto":
        return hardware.whisper_auto_device()
    if device == "cuda" and cuda_device_count() == 0:
        return "cpu"
    return device


# ------------------------------------------------------------------ formatting --
def fmt_srt(t: float) -> str:
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_cue(t: float) -> str:
    t = round(t, 1)
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


# ------------------------------------------------------------------ alignment --
def align_transcription(audio, words: list[dict], segments: list[dict], *, required: bool = False,
                        log_cb=None, progress_cb=None, cancel=None) -> bool:
    """Corrige IN PLACE los start/end de `words` (y de los words/bordes de `segments`) con la
    alineación forzada MMS. Sirve tanto recién transcrito como sobre un words.json/segments.json
    cargados de disco (reanudar sin repetir Whisper). Devuelve True si se aplicó.
    `required=True` → cualquier fallo es error (perfil editorial); si no, se conservan los
    tiempos de Whisper y se avisa por log."""
    def log(msg):
        if log_cb:
            log_cb(msg)

    if not align.available():
        if required:
            raise RuntimeError("MMS es obligatorio para el perfil editorial, pero torchaudio no está disponible.")
        log("⚠ MMS no está disponible; se conservan los timestamps de Whisper.")
        return False
    log("Corrigiendo timestamps con alineación forzada (MMS)…")
    if progress_cb:
        progress_cb(0.0, None)
    try:
        aligned = align.align_words(audio, words, log_cb=log, progress_cb=progress_cb, cancel=cancel)
        fallback = sum(word.get("alignment_source") == "whisper_fallback" for word in aligned)
        covered = sum(str(word.get("alignment_source", "")).startswith("mms") for word in aligned)
        coverage = covered / max(1, len(aligned))
        if required and fallback:
            raise RuntimeError(f"MMS dejó {fallback} palabra(s) en fallback de Whisper")
        for orig, new in zip(words, aligned):
            orig["start"], orig["end"] = new["start"], new["end"]
            orig["alignment_source"] = new.get("alignment_source")
        # Recién transcrito, los dicts de cada segmento SON los de `words` (ya corregidos). Cargados
        # de JSON son copias → se propagan por orden (misma secuencia de palabras en ambas salidas).
        seg_words = [w for seg in segments for w in (seg.get("words") or [])]
        if seg_words and words and seg_words[0] is not words[0] and len(seg_words) == len(words):
            for copy, src in zip(seg_words, words):
                copy["start"], copy["end"] = src["start"], src["end"]
                copy["alignment_source"] = src.get("alignment_source")
        for seg in segments:
            sw = seg.get("words") or []
            if sw:
                seg["start"] = sw[0]["start"]
                seg["end"] = sw[-1]["end"]
        log(f"Timestamps corregidos (MMS {coverage:.1%}; aplicados a todas las salidas).")
        return True
    except Exception as e:
        if isinstance(e, InterruptedError):
            raise
        if required:
            raise RuntimeError(f"MMS es obligatorio para el perfil editorial y falló: {e}") from e
        log(f"⚠ La alineación falló, se usan los timestamps de whisper: {e}")
        return False


# ------------------------------------------------------------------ transcribe --
# Los de faster_whisper.tokenizer, sin cargar CTranslate2 en la app.
LANGUAGES = set("""af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw he hi hr
ht hu hy id is it ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt my ne nl nn no oc pa pl ps pt ro ru sa
sd si sk sl sn so sq sr su sv sw ta te tg th tk tl tr tt uk ur uz vi yi yo yue zh""".split())


def _is_gpu_oom(err) -> bool:
    m = str(err).lower()
    return any(k in m for k in ("out of memory", "cuda", "cudnn", "cublas", "cufft", "oom"))


def run_whisper(audio, *, model_name, lang, device=None, log_cb=None, progress_cb=None,
                cancel=None) -> dict | None:
    """Carga el modelo y transcribe la pista entera con un solo motor. Devuelve las frases con sus
    palabras, la duración, el idioma y el device, o None si se canceló. Sin `device` usa el del
    proceso de torch_worker."""
    log = log_cb or (lambda _msg: None)
    device = device or hardware.torch_device()
    audio = Path(audio)
    threads = hardware.cpu_threads()       # en GPU se ignora; en CPU usa todos los hilos
    compute = {"cuda": "int8_float16", "mps": "float16"}.get(device, "int8")
    extra = f", {threads} hilos" if device == "cpu" else ""
    log(f"Cargando modelo «{model_name}» en {hardware.device_name(device)} ({compute}{extra})…")
    if model_name in WEIGHTS:
        owner = "mobiuslabsgmbh" if model_name == "large-v3-turbo" else "Systran"
        hardware.tell_download(log, f"«{model_name}» de Whisper", WEIGHTS[model_name],
                               f"{owner}/faster-whisper-{model_name}", "config.json", "tokenizer.json", "model.bin")
    if device == "mps":
        from whisper_metal import MetalModel
        model = MetalModel(model_name)
    else:
        from faster_whisper import WhisperModel
        try:
            model = WhisperModel(model_name, device=device, compute_type=compute, cpu_threads=threads)
        except Exception as e:
            if hardware.download_failed(e):
                raise hardware.UserError(
                    f"No se pudo descargar el modelo «{model_name}» (la 1ª vez se baja de internet). "
                    f"Revisá tu conexión y reintentá. Detalle: {e}") from e
            raise

    log(f"Transcribiendo {audio.name}…")
    from speech_windows import transcribe_long
    streamed = transcribe_long(model, audio, lang, cancel, progress_cb)
    if streamed is None:
        seg_iter, info = model.transcribe(
            str(audio), language=lang or None, word_timestamps=True,
            vad_filter=True, beam_size=5)
    else:
        seg_iter, info = streamed

    total = float(getattr(info, "duration", 0.0) or 0.0)
    t0 = time.time()
    segments: list[dict] = []
    for seg in seg_iter:
        if cancel is not None and cancel.is_set():
            return None
        seg_words = [{"word": w.word.strip(), "start": round(w.start, 3),
                      "end": round(w.end, 3), "prob": round(w.probability, 3),
                      # «2.400», «www.mi-web.com» o «Coca-Cola» llegan en varios trozos. El que sigue a otro
                      # empieza por su signo y sin espacio.
                      **({"glued": True} if i and w.word.startswith(tuple(string.punctuation)) else {})}
                     for i, w in enumerate(seg.words or [])]
        segments.append({"id": seg.id, "start": round(seg.start, 3),
                         "end": round(seg.end, 3), "text": seg.text.strip(),
                         "words": seg_words})
        log(f"[{fmt_cue(seg.start)}] {seg.text.strip()}")
        if progress_cb and total > 0:
            frac = min(seg.end / total, 1.0)
            if streamed:
                frac = 0.05 + 0.95 * frac
            el = time.time() - t0
            eta = (el / frac - el) if frac > 0.02 else None
            progress_cb(frac, eta)
    return {"segments": segments, "duration": total, "language": info.language,
            "language_probability": info.language_probability, "device": device}


def transcribe(
    audio, outdir, *,
    model_name: str = "medium",
    lang: str = "es",
    device: str = "auto",
    want_segments: bool = True,
    want_srt: bool = True,
    want_cues: bool = True,
    want_align: bool = False,   # corregir timestamps con alineación forzada (MMS)
    align_required: bool = False,
    want_diarization: bool = False,
    num_speakers: int | None = None,
    diarization_model: str | None = None,
    output_stem: str | None = None,
    allow_silence: bool = False,   # una pista sin voz deja las salidas vacías en vez de ser un error
    progress_cb=None,   # progress_cb(fraccion: float 0..1, eta_seg: float|None)
    log_cb=None,        # log_cb(texto: str)
    cancel=None,        # threading.Event: si .is_set() → aborta limpio
) -> dict | None:
    """Transcribe `audio` y escribe las salidas en `outdir`. Devuelve un dict con
    los archivos escritos y metadatos, o None si se canceló."""
    audio = Path(audio)
    outdir = Path(outdir)
    lang = (lang or "").strip().lower() or None   # sin idioma, lo detecta Whisper
    if lang and lang not in LANGUAGES:
        raise RuntimeError(f"No reconozco el idioma «{lang}». Escribe su código: es, en, fr, pt…")
    require_writable(outdir)
    stem = audio.stem if output_stem is None else output_stem.strip()
    if want_diarization:
        import diarization
        diarization_model = diarization_model or diarization.preferred_model()
        diarization.check_access(diarization_model)

    def log(msg):
        if log_cb:
            log_cb(msg)

    dev = resolve_device(device)

    params = dict(model_name=model_name, lang=lang)
    callbacks = dict(log_cb=log, progress_cb=progress_cb, cancel=cancel)
    try:
        if dev == "mps":
            # En el Mac, un proceso aparte: si la GPU falla, repite la pista entera en la CPU.
            out = torch_worker.run("core.run_whisper", dict(audio=str(audio), **params), **callbacks)
        else:
            try:
                out = run_whisper(audio, device=dev, **params, **callbacks)
            except Exception as e:
                # si la GPU se queda sin memoria, cae a CPU solo
                if dev != "cuda" or isinstance(e, hardware.UserError) or not _is_gpu_oom(e):
                    raise
                log("⚠ La GPU se quedó sin memoria — reintentando en CPU (más lento pero seguro)…")
                if progress_cb:
                    progress_cb(0.0, None)
                out = run_whisper(audio, device="cpu", **params, **callbacks)
    except InterruptedError:
        if cancel is None or not cancel.is_set():
            raise
        out = None
    if out is None:
        log("Cancelado.")
        return None
    segments, total, dev = out["segments"], out["duration"], out["device"]
    words = [word for segment in segments for word in segment["words"]]

    if not segments and not allow_silence:
        raise RuntimeError("No se detectó voz en el audio.")

    # Salidas: se definen UNA vez y se escriben DOS veces — antes de alinear (transcripción cruda,
    # crash-safe: si la alineación muere de forma nativa, al menos queda esto en disco) y después de
    # alinear (con los tiempos corregidos).
    written: dict[str, str] = {}

    def emit(name: str, data: str):
        p = outdir / (f"{stem}.{name}" if stem else name)
        p.write_text(data, encoding="utf-8")
        written[name] = str(p)

    def emit_all():
        emit("words.json", json.dumps(words, ensure_ascii=False, indent=2))
        if want_segments:
            emit("segments.json", json.dumps(segments, ensure_ascii=False, indent=2))
        if want_srt:
            srt = []
            for i, s in enumerate(segments, 1):
                label = f"[{s['speaker_id']}] " if s.get("speaker_id") else ""
                srt += [str(i), f"{fmt_srt(s['start'])} --> {fmt_srt(s['end'])}", label + s["text"], ""]
            emit("srt", "\n".join(srt))
        if want_cues:
            dm, ds = int(total // 60), int(total % 60)
            lines = [f"# Cues — {audio.name}",
                     f"Duración: {dm}:{ds:02d} · Idioma: {out['language']} "
                     f"(p={out['language_probability']:.2f}) · Modelo: {model_name} · "
                     f"{hardware.device_name(dev)}",
                     "", "Anotá al lado de cada frase qué gráfica/escena entra y usá el",
                     "timestamp como `data-start` de la composición.", ""]
            for s in segments:
                label = f"[{s['speaker_id']}] " if s.get("speaker_id") else ""
                lines.append(f"- **[{fmt_cue(s['start'])}]** {label}{s['text']}")
            emit("cues.md", "\n".join(lines))

    emit_all()   # transcripción CRUDA primero → nunca te quedás sin nada si la alineación crashea

    # Alineación forzada: whisper transcribe bien pero sus tiempos de palabra son flojos (pega
    # palabras+silencio+respiración en una sola). MMS re-alinea el texto al audio → bordes precisos.
    aligned_ok = False
    if want_align:
        aligned_ok = align_transcription(audio, words, segments, required=align_required,
                                         log_cb=log, progress_cb=progress_cb, cancel=cancel)
        if aligned_ok:
            emit_all()   # re-escribir todas las salidas con los tiempos corregidos

    if want_diarization:
        import diarization
        try:
            document = diarization.detect(audio, model=diarization_model, num_speakers=num_speakers, cancel=cancel,
                                          log_cb=log,
                                          progress_cb=lambda fraction: progress_cb(fraction, None)
                                          if progress_cb else None)
            words, segments = diarization.assign_speakers(words, segments, document)
            emit_all()
            emit("diarization.json", json.dumps(document, ensure_ascii=False, indent=2))
        except InterruptedError:
            log("Diarización cancelada; se conserva la transcripción previa.")
            return None
        finally:
            diarization.unload()

    if progress_cb:
        progress_cb(1.0, 0.0)

    low_conf = [w for w in words if w["prob"] < 0.5]
    return {
        "written": written,
        "device": dev,
        "duration": total,
        "language": out["language"],
        "n_words": len(words),
        "n_segments": len(segments),
        "aligned": aligned_ok,
        "low_conf": low_conf,
    }
