"""Orquestador transaccional del perfil editorial multipista.

La API pública es :func:`run`. Cada etapa publica artefactos solo después de validarlos
y conserva un manifest por contenido para reanudar sin repetir inferencia.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import codex_chunker
import diarization
import editorial_chunks
import editorial_master
import editorial_trims
import media_sequence
import medios
import prosodia
import voice_review
from editorial_io import (atomic_write_json, atomic_write_text, digest_json, hash_file,
                          make_folder, read_json, slug, track_id)


PIPELINE_VERSION = "editorial-pipeline/1"


class PipelineCancelled(InterruptedError):
    pass


def _emit(callback, event_type: str, **payload) -> None:
    if callback:
        callback({"tipo": event_type, **payload})


def _validate_spec(spec: dict, info: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("spec debe ser un objeto")
    source = Path(spec.get("source") or spec.get("fuente") or "").expanduser()
    if not source.is_file():
        raise ValueError(f"medio inexistente: {source}")
    project_dir = Path(spec.get("project_dir") or spec.get("outdir") or source.parent / source.stem)
    selected = spec.get("tracks")
    if not isinstance(selected, list) or not selected:
        raise ValueError("selecciona al menos una pista de voz")
    available = {int(item["idx"]): item for item in info.get("pistas") or []}
    indexes = set()
    tracks = []
    for position, item in enumerate(selected):
        index = int(item.get("stream_index", item.get("idx", -1)))
        if index not in available:
            raise ValueError(f"la pista de audio {index} no existe")
        if index in indexes:
            raise ValueError(f"la pista de audio {index} está repetida")
        indexes.add(index)
        identifier = str(item.get("track_id") or track_id(position)).upper()
        if not identifier.replace("-", "").isalnum():
            raise ValueError(f"track_id inválido: {identifier}")
        label = str(item.get("label") or available[index].get("titulo")
                    or f"Voz {identifier}").strip()
        tracks.append({"track_id": identifier, "stream_index": index, "label": label,
                       "media_track": available[index],
                       "focus": bool(item.get("focus", False)), "sample": item.get("sample"),
                       "protected": item.get("protected", []) if item.get("focus") else []})
    if any(t["focus"] for t in tracks):
        if len(tracks) < 2:
            raise ValueError("Marca al menos dos pistas de voz para comparar los micros.")
        for t in tracks:
            for a, b in t["protected"]:
                if not (0 <= a < b <= info["duracion"] + 0.001):
                    raise ValueError("El intervalo que quieres conservar está fuera de la pista.")
            if t["focus"] and t["sample"] is not None:
                a, b = map(float, t["sample"])
                if not (0 <= a < b <= info["duracion"] + 0.001 and 1 <= b - a <= 30):
                    raise ValueError("La muestra debe durar entre 1 y 30 segundos.")
                t["sample"] = [a, b]
    identifiers = [item["track_id"] for item in tracks]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("los track_id deben ser únicos")
    import hardware
    transcription = spec.get("transcription") or {}
    diarization_options = spec.get("diarization") or {}
    if not isinstance(diarization_options, dict):
        raise ValueError("diarization debe ser un objeto")
    steps = spec.get("steps") or {}
    if not isinstance(steps, dict):
        raise ValueError("steps debe ser un objeto")
    chunking = spec.get("chunking") or {}
    if not isinstance(chunking, dict):
        raise ValueError("chunking debe ser un objeto")
    chunking_mode = str(chunking.get("mode", "external")).lower()
    if chunking_mode not in ("external", "codex", "local"):
        raise ValueError("chunking.mode debe ser external, codex o local")
    timeout_seconds = float(chunking.get("timeout_seconds", 1_800))
    if timeout_seconds <= 0:
        raise ValueError("chunking.timeout_seconds debe ser positivo")
    return {
        "source": source.resolve(),
        "project_dir": project_dir.expanduser().resolve(),
        "project_name": slug(str(spec.get("project_name") or source.stem)),
        "tracks": tracks,
        # OJO: mismo orden de claves que las corridas anteriores → los manifests viejos de
        # transcripción siguen siendo reutilizables (ver legacy_ids en el paso align).
        "transcription": {
            "model": str(transcription.get("model") or hardware.whisper_model()),
            "language": str(transcription.get("language", "es")),
            "device": str(transcription.get("device", "auto")),
            "align": bool(steps.get("align", transcription.get("align", True))),
        },
        # pasos opcionales del perfil (todos marcados por defecto)
        "steps": {
            "align": bool(steps.get("align", transcription.get("align", True))),
            "laughter": bool(steps.get("laughter", True)),
            "prosody": bool(steps.get("prosody", True)),
            "diarization": bool(steps.get("diarization", False)),
        },
        "diarization": {"model": diarization_options.get("model") or diarization.preferred_model(),
                        "num_speakers": diarization.speaker_count(diarization_options.get("num_speakers"))},
        "voice_embeddings": bool(spec.get("voice_embeddings", True)),
        "chunk_count": spec.get("chunk_count"),
        "chunking": {
            "mode": chunking_mode,
            "fallback_local": bool(chunking.get("fallback_local", True)),
            "binary": chunking.get("binary"),
            "model": chunking.get("model"),
            "timeout_seconds": timeout_seconds,
        },
        "rebuild": bool(spec.get("rebuild", False)),
    }


def _preflight(steps: dict | None = None, model=diarization.MODEL) -> None:
    import align
    import laughter

    steps = steps or {"align": True, "laughter": True, "prosody": True}
    missing = []
    if steps.get("align") and not align.available():
        missing.append("MMS/torchaudio")
    if steps.get("prosody") and not prosodia.available():
        missing.append("prosodia (torch + transformers + librosa)")
    if steps.get("laughter") and not laughter.available():
        missing.append("detector de risa LaughterSegmentation")
    if steps.get("diarization"):
        if not diarization.available(model):
            missing.append(f"diarización local ({model})")
        else:
            diarization.check_access(model)
    if missing:
        raise RuntimeError("Faltan dependencias del perfil editorial: " + ", ".join(missing))


class _RunLock(AbstractContextManager):
    _held = set()  # Los que tiene tomados este proceso.

    def __init__(self, work: Path):
        self.path = work / "run.lock"
        self.acquired = None

    @staticmethod
    def _alive(pid: int, taken: float) -> bool:
        """¿Sigue vivo quien lo tomó? Un proceso que arrancó después solo ha heredado su número."""
        try:
            import psutil
            try:
                return psutil.Process(pid).create_time() <= taken
            except psutil.NoSuchProcess:
                return False
        except Exception:
            if os.name == "nt":
                # os.kill(pid, 0) en Windows puede terminar el proceso.
                # Sin psutil, no se roba un lock cuya vida no podemos comprobar.
                return True
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

    def __enter__(self):
        make_folder(self.path.parent)
        key = os.path.realpath(self.path)
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                current = read_json(self.path)
                pid = int(current.get("pid", -1))
                taken = datetime.fromisoformat(current["started_at"]).timestamp()
            except Exception:
                pid = -1
            # El de esta app puede ser de un trabajo que no lo pudo borrar porque se había soltado el disco.
            if pid > 0 and (key in self._held if pid == os.getpid() else self._alive(pid, taken)):
                raise RuntimeError(f"ya hay un pipeline editorial activo (PID {pid})")
            self.path.unlink(missing_ok=True)
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        payload = json.dumps({"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()})
        os.write(descriptor, payload.encode("utf-8"))
        os.close(descriptor)
        self._held.add(key)
        self.acquired = key
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.acquired:
            self._held.discard(self.acquired)
            self.path.unlink(missing_ok=True)
        return False


class _StepStore:
    def __init__(self, root: Path, source_fingerprint: dict, *, rebuild: bool,
                 cancel, event_cb):
        self.root = root
        self.work = root / ".work"
        self.manifests = self.work / "manifests"
        self.staging = self.work / "staging"
        self.source_fingerprint = source_fingerprint
        self.rebuild = rebuild
        self.cancel = cancel
        self.event_cb = event_cb
        make_folder(self.manifests)
        shutil.rmtree(self.staging, ignore_errors=True)  # Lo dejó a medias una marcha que se cerró de golpe.
        make_folder(self.staging)

    def _manifest_path(self, step_id: str) -> Path:
        return self.manifests / f"{step_id}.json"

    def manifest(self, step_id: str) -> dict | None:
        try:
            return read_json(self._manifest_path(step_id))
        except Exception:
            return None

    def _key(self, params: dict, dependencies: list[str]) -> str:
        dep_data = {dependency: (self.manifest(dependency) or {}).get("result_digest")
                    for dependency in dependencies}
        return digest_json({"pipeline": PIPELINE_VERSION, "source": self.source_fingerprint,
                            "params": params, "dependencies": dep_data})

    def _reusable(self, manifest: dict | None, key: str, outputs: list[str]) -> bool:
        if self.rebuild or not manifest or manifest.get("key") != key:
            return False
        recorded = manifest.get("outputs") or {}
        for relative in outputs:
            path = self.root / relative
            data = recorded.get(relative)
            if not path.is_file() or not data or path.stat().st_size != data.get("size"):
                return False
            if hash_file(path) != data.get("sha256"):
                return False
        return True

    def peek(self, step_id: str, *, params: dict, dependencies: list[str], outputs: list[str],
             reusable_if: Callable[[dict], bool] | None = None,
             legacy_ids: tuple[str, ...] | list[str] = (),
             legacy_params: tuple[dict, ...] | list[dict] = ()) -> dict | None:
        """Manifest reutilizable del paso (sin ejecutar nada) o None. `legacy_ids` y `legacy_params`:
        nombres y parámetros que tuvo el mismo paso en versiones anteriores del pipeline; si uno sigue
        íntegro se adopta con los actuales para no repetir inferencia ya hecha."""
        key = self._key(params, dependencies)
        previous = self.manifest(step_id)
        if any(self._reusable(previous, self._key(former, dependencies), outputs) for former in legacy_params):
            previous = {**previous, "key": key}  # `result_digest` no cambia: lo que depende de él sigue valiendo.
            atomic_write_json(self._manifest_path(step_id), previous)
        candidates = [(step_id, previous)] + [(legacy, self.manifest(legacy)) for legacy in legacy_ids]
        for name, manifest in candidates:
            if self._reusable(manifest, key, outputs) and (reusable_if is None or reusable_if(manifest)):
                if name != step_id:
                    atomic_write_json(self._manifest_path(step_id), {**manifest, "step": step_id,
                                                                     "adopted_from": name})
                    _emit(self.event_cb, "log",
                          message=f"Reutilizando {name} de una corrida anterior (ya estaba completo).")
                return manifest
        return None

    def finish_whisper(self, identifier, aligned):
        """Retira solo el checkpoint propio después de publicar o verificar ambos JSON finales."""
        step = f"whisper_{identifier}"
        checkpoint = self.manifest(step)
        if not checkpoint or checkpoint.get("published_by"):
            return
        files = [f"tracks/{identifier}/{kind}.whisper.json" for kind in ("words", "utterances")]
        recorded = checkpoint.get("outputs", {})
        if set(recorded) != set(files):
            return
        for name in files:
            path = self.root / name
            if path.exists() and (path.is_symlink() or hash_file(path) != recorded[name]["sha256"]):
                _emit(self.event_cb, "log", message=f"Se conserva el archivo modificado {name}.")
                return
        for name in files:
            (self.root / name).unlink(missing_ok=True)
        atomic_write_json(self._manifest_path(step), {
            **checkpoint, "published_by": aligned["step"], "outputs": aligned["outputs"],
            "result_digest": aligned["result_digest"],
        })

    def skip(self, step_id: str, label: str) -> None:
        _emit(self.event_cb, "step", step=step_id, label=label, status="skipped")

    def run(self, step_id: str, label: str, *, params: dict, dependencies: list[str],
            outputs: list[str], action: Callable[[Path, Callable[[float], None]], dict | None],
            validate: Callable[[Path], None] | None = None,
            reusable_if: Callable[[dict], bool] | None = None,
            legacy_ids: tuple[str, ...] | list[str] = (),
            legacy_params: tuple[dict, ...] | list[dict] = ()) -> dict:
        if self.cancel is not None and self.cancel.is_set():
            raise PipelineCancelled("pipeline cancelado")
        key = self._key(params, dependencies)
        previous = self.peek(step_id, params=params, dependencies=dependencies, outputs=outputs,
                             reusable_if=reusable_if, legacy_ids=legacy_ids, legacy_params=legacy_params)
        if previous is not None:
            _emit(self.event_cb, "step", step=step_id, label=label, status="reused")
            return previous

        _emit(self.event_cb, "step", step=step_id, label=label, status="running")
        temporary = Path(tempfile.mkdtemp(prefix=f"{step_id}-", dir=self.staging))
        started = time.monotonic()

        def progress(fraction: float) -> None:
            _emit(self.event_cb, "progress", step=step_id,
                  fraction=max(0.0, min(1.0, float(fraction))))
            if self.cancel is not None and self.cancel.is_set():
                raise PipelineCancelled("pipeline cancelado")

        try:
            extra = action(temporary, progress) or {}
            for relative in outputs:
                staged = temporary / relative
                if not staged.is_file() or staged.stat().st_size == 0:
                    raise RuntimeError(f"{step_id} no produjo {relative}")
                if validate:
                    validate(staged)
            output_data = {}
            for relative in outputs:
                staged = temporary / relative
                destination = self.root / relative
                make_folder(destination.parent)
                os.replace(staged, destination)
                output_data[relative] = {"size": destination.stat().st_size,
                                         "sha256": hash_file(destination)}
            manifest = {
                "schema": "editorial-step/1", "step": step_id, "key": key,
                "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "outputs": output_data, "extra": extra,
            }
            manifest["result_digest"] = digest_json(manifest)
            atomic_write_json(self._manifest_path(step_id), manifest)
            _emit(self.event_cb, "step", step=step_id, label=label, status="ok",
                  elapsed=manifest["elapsed_seconds"])
            return manifest
        except InterruptedError as error:
            raise PipelineCancelled(str(error)) from error
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


def _validate_json(path: Path) -> None:
    read_json(path)


def _validate_audio(path: Path) -> None:
    if not medios.decodifica_ventanas(path):
        raise RuntimeError("FLAC inválido")


def _validate_words(path: Path) -> None:
    words = read_json(path)
    if not isinstance(words, list):
        raise ValueError(f"{path.name} no es una lista")
    previous = -1.0
    for word in words:
        start = float(word.get("start", word.get("t_ini", -1)))
        end = float(word.get("end", word.get("t_fin", -1)))
        if start < previous - 0.1 or end < start:
            raise ValueError(f"timestamps inválidos en {path.name}")
        previous = start


def _track_paths(root: Path, identifier: str) -> dict[str, Path]:
    folder = root / "tracks" / identifier
    return {
        "folder": folder, "audio": folder / "audio.flac",
        "whisper_words": folder / "words.whisper.json",
        "whisper_utterances": folder / "utterances.whisper.json",
        "aligned_words": folder / "words.aligned.json", "words": folder / "words.json",
        "utterances": folder / "utterances.json", "laughter": folder / "laughter.json",
        "diarized_words": folder / "words.diarized.json",
        "diarized_utterances": folder / "utterances.diarized.json",
        "diarization": folder / "diarization.json",
        "arousal": folder / "arousal.json", "intensity": folder / "intensity.json",
    }


STEP_LABELS = (("focus", "Comparar micros"), ("verify", "Verificar palabras"),
               ("extract_", "Preparar pistas"), ("whisper_", "Whisper"),
               ("diarize_", "Diarización"),
               ("transcribe_", "Whisper + MMS"), ("align_", "Alineación MMS"),
               ("prosody_", "Intensidad + emoción"), ("laughter_", "Risa"),
               ("master", "Metadata para AI externa"), ("chunk_plan", "Plan de chunks"),
               ("chunks", "Chunks"))


def completed_work(project_dir: str | Path) -> list[dict]:
    """Pasos ya completados en un proyecto (manifests íntegros en editorial/.work/manifests).
    Solo lectura; lo usa la UI para preguntar si retomar o empezar de cero."""
    manifests = Path(project_dir) / "editorial" / ".work" / "manifests"
    done = []
    if not manifests.is_dir():
        return done
    for path in sorted(manifests.glob("*.json")):
        try:
            manifest = read_json(path)
        except Exception:
            continue
        step = str(manifest.get("step") or path.stem)
        label = next((label for prefix, label in STEP_LABELS if step.startswith(prefix)), step)
        suffix = step.split("_", 1)[1] if "_" in step and not step.startswith("chunk") else ""
        done.append({"step": step, "label": f"{label} · {suffix}" if suffix else label,
                     "completed_at": manifest.get("completed_at")})
    return done


def run(spec: dict, *, event_cb=None, cancel: threading.Event | None = None) -> dict:
    try:
        return _run(spec, event_cb=event_cb, cancel=cancel)
    finally:
        # También liberar pesos/audio al cancelar o fallar; no cargar módulos nuevos.
        for name, method in (("align", "unload"), ("prosodia", "unload"),
                             ("laughter", "unload"), ("diarization", "unload"), ("audiocache", "clear")):
            module = sys.modules.get(name)
            if module is not None:
                getattr(module, method)()


def _run(spec: dict, *, event_cb=None, cancel: threading.Event | None = None) -> dict:
    """Ejecuta/reanuda la Fase 1 local y devuelve rutas de sus artefactos principales."""
    cancel = cancel or threading.Event()
    if not isinstance(spec, dict):
        raise ValueError("spec debe ser un objeto")
    source_hint = spec.get("source") or spec.get("fuente")
    source = Path(source_hint or "").expanduser()
    if not source.is_file():
        raise ValueError(f"medio inexistente: {source}")
    _emit(event_cb, "log", message="Inspeccionando medio y timeline canónica…")
    info = medios.inspeccionar(source)
    resolved = _validate_spec(spec, info)
    steps_enabled = resolved["steps"]
    focus = {t["track_id"]: t["sample"] for t in resolved["tracks"] if t["focus"]}
    protected = {t["track_id"]: t["protected"] for t in resolved["tracks"] if t["focus"]}
    if focus and resolved["voice_embeddings"] and not (diarization.SHERPA_DIR / "embedding.onnx").is_file():
        raise ValueError("Falta 3D-Speaker. Instala el modelo o desactiva la huella en Micrófonos.")
    diarized = {t["track_id"] for t in resolved["tracks"] if steps_enabled["diarization"] and not t["focus"]}
    _preflight({**steps_enabled, "diarization": bool(diarized)}, resolved["diarization"]["model"])
    fingerprint = medios.fingerprint(resolved["source"], info)
    root = resolved["project_dir"] / "editorial"
    make_folder(root)

    with _RunLock(root / ".work"):
        store = _StepStore(root, fingerprint, rebuild=resolved["rebuild"],
                           cancel=cancel, event_cb=event_cb)
        per_track = (3 + int(steps_enabled["prosody"]) + int(steps_enabled["laughter"]))
        total_steps = len(resolved["tracks"]) * per_track + 1 + len(diarized) + (2 if focus else 0)
        if resolved["chunking"]["mode"] != "external":
            total_steps += 2
        completed_steps = 0

        def completed() -> None:
            nonlocal completed_steps
            completed_steps += 1
            _emit(event_cb, "overall", fraction=completed_steps / total_steps)

        # 1. Extraer todas las pistas antes de cargar modelos.
        for track in resolved["tracks"]:
            identifier, media_track = track["track_id"], track["media_track"]
            relative = f"tracks/{identifier}/audio.flac"

            def extract_action(stage, progress, *, media_track=media_track, relative=relative):
                return medios.extraer_pista(resolved["source"], media_track, stage / relative,
                                             mono=True, sample_rate=16000, cancel=cancel,
                                             log_cb=lambda message: _emit(event_cb, "log", message=message),
                                             progress_cb=progress)

            # El nombre y la carpeta no cambian lo que se oye. Antes contaban: lo hecho entonces se reconoce
            # con el nombre de ahora o con el que trajo el archivo.
            sound = {key: value for key, value in media_track.items() if key not in ("titulo", "source_path")}
            original, _ = info.get("_sources", {}).get(media_track.get("source_path"), (None, None))
            names = [media_track.get("titulo"), *(row["label"] for row in media_sequence.tracks(original) if
                     (row["kind"], row["stream"]) == ("audio", media_track["source_index"]))]
            store.run(f"extract_{identifier}", f"Extraer voz {identifier}",
                      params={"track": sound, "mono": True, "sample_rate": 16000}, dependencies=[],
                      outputs=[relative], action=extract_action, validate=_validate_audio,
                      legacy_params=[{"track": {**media_track, "titulo": name}, "mono": True, "sample_rate": 16000}
                                     for name in names])
            completed()

        if focus:
            import voice_focus
            import numpy as np

            references = {
                t["track_id"]: root / "tracks" / t["track_id"] / "audio.flac" for t in resolved["tracks"]
            }
            model = diarization.SHERPA_DIR / "embedding.onnx"
            embeddings = resolved["voice_embeddings"]

            def focus_action(stage, progress):
                report, masks = voice_focus.analyze(
                    references,
                    focus,
                    model,
                    samples=focus,
                    embeddings=embeddings,
                    protected=protected,
                    progress=progress,
                )
                for key, m in masks.items():
                    folder = stage / "tracks" / key
                    make_folder(folder)
                    voice_focus.mask_audio(references[key], folder / "focus.flac", m["keep"])
                    np.savez(folder / "focus.npz", **m)
                    row = report["tracks"][key]
                    _emit(
                        event_cb,
                        "log",
                        message=f"Mic {key} · {row['enrollment']} · {row['active_s']:.1f} s de voz · "
                        f"{row['rejected_s']:.1f} s de posible filtración",
                    )
                atomic_write_json(stage / "voice-focus.json", report)

            store.run(
                "focus",
                "Comparar micrófonos",
                params={
                    "version": 5 if embeddings else 4,
                    "samples": focus,
                    "protected": protected,
                    "model": hash_file(model) if embeddings and model.is_file() else None,
                    "embeddings": embeddings,
                },
                dependencies=[f"extract_{i}" for i in references],
                outputs=["voice-focus.json"]
                + [f"tracks/{i}/focus.{ext}" for i in focus for ext in ("flac", "npz")],
                action=focus_action,
            )
            completed()

        # 2. Whisper por pista como paso PROPIO (queda publicado en cuanto termina) y la
        #    alineación MMS como paso aparte: si MMS falla o el proceso muere, al reanudar no se
        #    repite la transcripción. Las corridas viejas (paso único transcribe_X) se adoptan.
        for track in resolved["tracks"]:
            identifier = track["track_id"]
            paths = _track_paths(root, identifier)
            if identifier in focus:
                paths["audio"] = paths["folder"]/"focus.flac"
            audio_dependencies = ["focus"] if identifier in focus else [f"extract_{identifier}"]
            raw_words_rel = f"tracks/{identifier}/words.whisper.json"
            raw_utterances_rel = f"tracks/{identifier}/utterances.whisper.json"
            words_rel = f"tracks/{identifier}/words.aligned.json"
            utterances_rel = f"tracks/{identifier}/utterances.json"
            whisper_step = dict(step_id=f"whisper_{identifier}", dependencies=audio_dependencies,
                                outputs=[raw_words_rel, raw_utterances_rel])
            align_step = dict(step_id=f"align_{identifier}", dependencies=audio_dependencies,
                              outputs=[words_rel, utterances_rel],
                              legacy_ids=[f"transcribe_{identifier}"])

            def params_with(device):
                params = {**resolved["transcription"], "device": device}
                return params, {key: params[key] for key in ("model", "language", "device")}

            def saved(device):
                params, raw = params_with(device)
                return (store.peek(**align_step, params=params) or store.peek(**whisper_step, params=raw)
                        or steps_enabled["align"] and store.peek(**align_step, params={**raw, "align": False}))

            # El motor no decide si hay que repetir: lo transcrito en la CPU vale al abrir con la GPU, y al
            # revés. La huella conserva el `device` con el que se guardó. El motor que se usó de verdad
            # queda en `extra` del manifest de Whisper.
            requested = resolved["transcription"]["device"]
            align_step["params"], whisper_step["params"] = params_with(next(
                filter(saved, dict.fromkeys((requested, "auto", "cpu", "cuda"))), requested))
            align_label = (f"Alineación MMS · {identifier}" if steps_enabled["align"]
                           else f"Timestamps de Whisper · {identifier}")

            def whisper_action(stage, progress, *, paths=paths, identifier=identifier,
                               raw_words_rel=raw_words_rel, raw_utterances_rel=raw_utterances_rel):
                import core
                destination = stage / f"tracks/{identifier}"
                result = core.transcribe(
                    paths["audio"], destination, model_name=resolved["transcription"]["model"],
                    lang=resolved["transcription"]["language"],
                    device=resolved["transcription"]["device"], want_segments=True,
                    want_srt=False, want_cues=False, want_align=False,
                    output_stem="", allow_silence=True, cancel=cancel,
                    log_cb=lambda message: _emit(event_cb, "log", message=message),
                    progress_cb=lambda fraction, eta=None: progress(fraction),
                )
                if result is None:
                    raise PipelineCancelled("transcripción cancelada")
                os.replace(destination / "words.json", stage / raw_words_rel)
                os.replace(destination / "segments.json", stage / raw_utterances_rel)
                return {key: result.get(key) for key in (
                    "device", "duration", "language", "n_words", "n_segments")}

            def align_action(stage, progress, *, paths=paths, words_rel=words_rel,
                             utterances_rel=utterances_rel):
                import core
                words = read_json(paths["whisper_words"])
                segments = read_json(paths["whisper_utterances"])
                if steps_enabled["align"]:
                    aligned = core.align_transcription(
                        paths["audio"], words, segments, required=True, cancel=cancel,
                        log_cb=lambda message: _emit(event_cb, "log", message=message),
                        progress_cb=lambda fraction, eta=None: progress(fraction))
                else:
                    _emit(event_cb, "log", message="Alineación MMS desmarcada: se conservan los "
                                                   "timestamps de Whisper.")
                    for word in words:
                        word.setdefault("alignment_source", "whisper")
                    aligned = False
                atomic_write_json(stage / words_rel, words)
                atomic_write_json(stage / utterances_rel, segments)
                progress(1.0)
                return {"aligned": aligned, "n_words": len(words), "n_segments": len(segments)}

            ready = store.peek(**align_step)
            # Si se procesó sin MMS, la pareja final ya contiene los tiempos de Whisper.
            if not ready and steps_enabled["align"] and store.peek(
                    **{**align_step, "params": {**whisper_step["params"], "align": False}}):
                paths["whisper_words"] = paths["aligned_words"]
                paths["whisper_utterances"] = paths["utterances"]
            elif not ready:
                store.run(**whisper_step, label=f"Whisper · {identifier}", action=whisper_action,
                          validate=_validate_json)
            if ready or paths["whisper_words"] == paths["aligned_words"]:
                _emit(event_cb, "step", step=f"whisper_{identifier}", label=f"Whisper · {identifier}",
                      status="reused")
            completed()
            aligned = store.run(**align_step, label=align_label, action=align_action, validate=_validate_json)
            store.finish_whisper(identifier, aligned)
            completed()

        import align
        align.unload()

        # Un micro que nadie usó no detiene a los demás.
        silent = {track["track_id"]: track["label"] for track in resolved["tracks"]
                  if not read_json(_track_paths(root, track["track_id"])["aligned_words"])}
        if len(silent) == len(resolved["tracks"]):
            raise RuntimeError("No se detectó voz en ningún micro. Comprueba que son las grabaciones correctas.")
        for label in silent.values():
            _emit(event_cb, "log", message=f"{label} · No se detectó voz. Sigue en el episodio sin palabras.")
        total_steps -= len(diarized & silent.keys())
        diarized -= silent.keys()

        if focus:

            def verify_action(stage, progress):
                transcripts, masks = {}, {}
                for key in focus:
                    files = _track_paths(root, key)
                    transcripts[key] = (read_json(files["aligned_words"]), read_json(files["utterances"]))
                    with np.load(files["folder"] / "focus.npz", allow_pickle=False) as mask:
                        masks[key] = {name: mask[name] for name in ("risk", "active")}
                clean, audit = voice_focus.clean_words(transcripts, masks)
                for key, (words, segments) in clean.items():
                    atomic_write_json(stage / f"tracks/{key}/words.focus.json", words)
                    atomic_write_json(stage / f"tracks/{key}/utterances.focus.json", segments)
                atomic_write_json(stage / "voice-audit.json", audit)
                progress(1.0)
                return {"rejected_words": len(audit)}

            store.run(
                "verify",
                "Verificar palabras entre micros",
                params={"version": 1},
                dependencies=["focus"] + [f"align_{i}" for i in focus],
                outputs=["voice-audit.json"]
                + [f"tracks/{i}/{n}.focus.json" for i in focus for n in ("words", "utterances")],
                action=verify_action,
            )
            completed()

        # Identify speakers after alignment; cached Whisper/MMS outputs stay reusable.
        for track in resolved["tracks"]:
            identifier = track["track_id"]
            paths = _track_paths(root, identifier)
            if identifier not in diarized:
                store.skip(f"diarize_{identifier}", f"Diarización · {identifier}")
                continue
            outputs = [f"tracks/{identifier}/{name}" for name in
                       ("words.diarized.json", "utterances.diarized.json", "diarization.json")]

            def diarize_action(stage, progress, *, paths=paths, outputs=outputs):
                document = diarization.detect(
                    paths["audio"], model=resolved["diarization"]["model"],
                    num_speakers=resolved["diarization"]["num_speakers"],
                    cancel=cancel, progress_cb=progress,
                    log_cb=lambda message: _emit(event_cb, "log", message=message))
                words, utterances = diarization.assign_speakers(
                    read_json(paths["aligned_words"]), read_json(paths["utterances"]), document)
                for relative, value in zip(outputs, (words, utterances, document)):
                    atomic_write_json(stage / relative, value)
                return {"speakers": len({word["speaker_id"] for word in words if word["speaker_id"]}),
                        "unknown_words": sum(word["speaker_id"] is None for word in words)}

            store.run(f"diarize_{identifier}", f"Diarización · {identifier}",
                      params={**resolved["diarization"], "assignment": "word-overlap/1"},
                      dependencies=[f"extract_{identifier}", f"align_{identifier}"],
                      outputs=outputs, action=diarize_action, validate=_validate_json)
            completed()
        if diarized:
            diarization.unload()

        def speech_files(identifier):
            paths = _track_paths(root, identifier)
            if identifier in focus:
                return (
                    paths["folder"] / "words.focus.json",
                    paths["folder"] / "utterances.focus.json",
                    "verify",
                )
            if identifier in diarized:
                return paths["diarized_words"], paths["diarized_utterances"], f"diarize_{identifier}"
            return paths["aligned_words"],paths["utterances"],f"align_{identifier}"

        # 3. Arousal e intensidad (opcional). En la CPU, el modelo permanece cargado entre pistas.
        for track in resolved["tracks"]:
            identifier = track["track_id"]
            paths = _track_paths(root, identifier)
            outputs = [f"tracks/{identifier}/{name}" for name in
                       ("words.json", "arousal.json", "intensity.json", "emotions.json")]
            if not steps_enabled["prosody"]:
                store.skip(f"prosody_{identifier}", f"Arousal + intensidad · {identifier}")
                continue

            def prosody_action(stage, progress, *, identifier=identifier, paths=paths, outputs=outputs):
                aligned_words = read_json(speech_files(identifier)[0])
                regions = prosodia.speech_regions(aligned_words)
                arousal = prosodia.extract_arousal(
                    paths["audio"], speech_intervals=regions, cancel=cancel,
                    log_cb=lambda message: _emit(event_cb, "log", message=message),
                    progress_cb=lambda fraction, eta=None: progress(fraction * 0.85),
                )
                intensity = prosodia.extract_word_intensity(
                    paths["audio"], aligned_words, cancel=cancel,
                    progress_cb=lambda fraction, eta=None: progress(0.85 + fraction * 0.15),
                )
                enriched = prosodia.enrich_words(aligned_words, intensity, arousal)
                for relative, value in zip(outputs, (enriched, arousal, intensity,
                        {"schema": "editorial-emotions/1", "model": prosodia.AUDEERING,
                         "events": [{key: event.get(key) for key in
                                     ("t_ini", "t_fin", "arousal", "dominance", "valence")}
                                    for event in arousal["events"]]})):
                    atomic_write_json(stage / relative, value)
                return {"arousal_windows": len(arousal["events"]), "words": len(enriched)}

            store.run(f"prosody_{identifier}", f"Arousal + intensidad · {identifier}",
                      params={"arousal_window": 4.0, "arousal_hop": 2.0,
                              "arousal_scope": "speech-regions/2-emotions",
                              "intensity": "word-mms/1"},
                      dependencies=[f"extract_{identifier}",
                                    speech_files(identifier)[2]],
                      outputs=outputs, action=prosody_action,
                      validate=_validate_json)
            completed()
        if steps_enabled["prosody"]:
            prosodia.unload()

        # 4. Risa frame-level (opcional). En la CPU, el modelo también se reutiliza entre pistas.
        for track in resolved["tracks"]:
            identifier = track["track_id"]
            paths = _track_paths(root, identifier)
            relative = f"tracks/{identifier}/laughter.json"
            if not steps_enabled["laughter"]:
                store.skip(f"laughter_{identifier}", f"Risa · {identifier}")
                continue

            def laughter_action(stage, progress, *, paths=paths, relative=relative):
                import laughter
                events = laughter.detect(
                    paths["audio"], cancel=cancel,
                    log_cb=lambda message: _emit(event_cb, "log", message=message),
                    progress_cb=lambda fraction, eta=None: progress(fraction),
                )
                atomic_write_json(stage / relative, events)
                return {"events": len(events)}

            store.run(f"laughter_{identifier}", f"Risa · {identifier}",
                      params={"detector": "omine", "threshold": 0.5},
                      dependencies=[f"extract_{identifier}"], outputs=[relative],
                      action=laughter_action, validate=_validate_json)
            completed()
        try:
            import laughter
            laughter.unload()
        except Exception:
            pass

        # 5. Master y vistas. No reejecuta audio al cambiar el contrato de lectura.
        master_relative = f"{resolved['project_name']}.editorial.master.json"
        base_master_relative = f".work/{resolved['project_name']}.editorial.base.json"
        view_outputs = [base_master_relative, "views/conversation.md", "views/conversation.readable.json", "views/conversation-signals.md",
                        "views/map.json", "views/chunk-agent-request.md"]
        kinds = ["align"] + (["prosody"] if steps_enabled["prosody"] else []) + (
            ["laughter"] if steps_enabled["laughter"] else [])
        dependencies = [f"{kind}_{track['track_id']}" for track in resolved["tracks"] for kind in kinds]
        dependencies.extend(f"diarize_{i}" for i in sorted(diarized))
        if focus:
            dependencies.append("verify")

        def master_action(stage, progress):
            tracks = []
            for track in resolved["tracks"]:
                paths = _track_paths(root, track["track_id"])
                prosody_on, laughter_on = steps_enabled["prosody"], steps_enabled["laughter"]
                tracks.append({
                    "track_id": track["track_id"], "stream_index": track["stream_index"],
                    "label": track["label"], "offset": track["media_track"].get("delta", 0.0),
                    "words_path": paths["words"] if prosody_on else speech_files(track["track_id"])[0],
                    "utterances_path": speech_files(track["track_id"])[1],
                    "diarization_path": paths["diarization"] if track["track_id"] in diarized else None,
                    "focus": track["focus"], "sample": track["sample"] if track["focus"] else None,
                    "protected": track["protected"],
                    "laughter_path": paths["laughter"] if laughter_on else None,
                    "arousal_path": paths["arousal"] if prosody_on else None,
                    "intensity_path": paths["intensity"] if prosody_on else None,
                })
            master = editorial_master.build_master(
                media=info, tracks=tracks, project_name=resolved["project_name"],
                fingerprint=fingerprint, transcription={**resolved["transcription"],
                    "diarization": resolved["diarization"] if diarized else None,
                    "voice_embeddings": resolved["voice_embeddings"] if focus else None},
                provenance={"pipeline": PIPELINE_VERSION},
            )
            editorial_master.write_package(stage, master)
            generated = stage / master_relative
            base_destination = stage / base_master_relative
            base_destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(generated, base_destination)
            progress(1.0)
            return {"tracks": len(tracks), "utterances": len(master["conversation"]["utterances"])}

        store.run("master", "Master + conversación global",
                  params={"schema": "editorial-master/1", "podcast": 5, "steps": steps_enabled, "focus": focus,
                          "track_labels": {track["track_id"]: track["label"] for track in resolved["tracks"]}},
                  dependencies=dependencies, outputs=view_outputs, action=master_action)
        completed()

        if resolved["chunking"]["mode"] == "external":
            master_path = root / master_relative
            base_master = read_json(root / base_master_relative)
            selected = root / ".work" / "chunks.selected.json"
            plan = None
            if selected.is_file():
                try:
                    candidate = read_json(selected)
                    if candidate.get("source_master_digest") == editorial_chunks.source_master_digest(base_master):
                        plan = editorial_chunks.validate_plan(candidate, base_master)
                except (ValueError, OSError):
                    pass
            for message in (*voice_review.follow(root, master_path, base_master, info),
                            *editorial_trims.follow(root, master_path, base_master)):
                _emit(event_cb, "log", message=message)
            # Antes que el master: con él publicado y la corrida fallida, nadie lo abriría.
            state = {"schema": "editorial-run/1", "status": "ok",
                     "source": str(resolved["source"]), "root": str(root),
                     "master": str(master_path), "chunk_planner": "external",
                     "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            atomic_write_json(root / "run.json", state)
            atomic_write_json(master_path, base_master)
            if plan:
                editorial_chunks.apply_plan(root, master_path, plan)
            else:
                # Un plan viejo no debe aparecer sobre metadata de otra corrida.
                for name in ("chunks.json", "chunks.md"):
                    (root / "views" / name).unlink(missing_ok=True)
            _emit(event_cb, "overall", fraction=1.0)
            _emit(event_cb, "done", result=state)
            return state

        # 6. Codex lee la conversación completa y propone los chunks semánticos. Este
        # paso queda cacheado por separado: jamás repite audio al cambiar el plan.
        chunk_outputs = ["views/chunks.json", "views/chunks.md"]
        base_master_path = root / base_master_relative
        master_path = root / master_relative

        selected_plan_path = root / ".work" / "chunks.selected.json"
        base_master = read_json(base_master_path)
        selected_plan = None
        if selected_plan_path.is_file():
            try:
                stored_plan = read_json(selected_plan_path)
                expected_digest = editorial_chunks.source_master_digest(base_master)
                if stored_plan.get("source_master_digest") != expected_digest:
                    raise ValueError("fue creado para otra revisión del master")
                selected_plan = editorial_chunks.validate_plan(stored_plan, base_master)
                _emit(event_cb, "log", message="Reutilizando el plan de chunks revisado/importado.")
            except Exception as error:
                _emit(event_cb, "log", message=f"El plan guardado ya no corresponde al medio: {error}")
        if selected_plan is None:
            proposed_relative = ".work/chunks.proposed.json"
            trace_relative = ".work/chunks.plan.trace.json"
            count = editorial_chunks.desired_count(base_master, resolved["chunk_count"])

            def plan_action(stage, progress):
                trace = {"schema": "editorial-chunk-plan-trace/1"}
                try:
                    if resolved["chunking"]["mode"] == "local":
                        plan = editorial_chunks.propose_local(base_master, count=count)
                        plan = editorial_chunks.snap_plan_to_safe_boundaries(
                            plan, base_master)
                        trace.update({"planner": plan["planner"], "fallback": False})
                    else:
                        raw, codex_trace = codex_chunker.plan(
                            root, base_master, count=count, work_dir=stage / ".work" / "codex",
                            binary=resolved["chunking"]["binary"],
                            model=resolved["chunking"]["model"],
                            timeout_seconds=resolved["chunking"]["timeout_seconds"],
                            cancel=cancel,
                            log_cb=lambda message: _emit(event_cb, "log", message=message),
                        )
                        semantic = editorial_chunks.validate_plan(raw, base_master)
                        plan = editorial_chunks.snap_plan_to_safe_boundaries(
                            semantic, base_master)
                        trace.update({"planner": plan["planner"], "fallback": False,
                                      "codex": codex_trace})
                        _emit(event_cb, "log", message=(
                            f"Codex propuso {len(plan['chunks'])} chunks; "
                            "límites ajustados contra todas las pistas."))
                except InterruptedError:
                    raise
                except Exception as error:
                    if (resolved["chunking"]["mode"] != "codex"
                            or not resolved["chunking"]["fallback_local"]):
                        raise
                    _emit(event_cb, "log", message=(
                        f"Codex no estuvo disponible ({error}). Usando fallback local explícito."))
                    plan = editorial_chunks.propose_local(base_master, count=count)
                    plan = {**plan, "planner": "local-fallback/1"}
                    for chunk in plan["chunks"]:
                        chunk["warnings"] = [
                            *(chunk.get("warnings") or []),
                            "Codex no estuvo disponible; este límite no proviene de análisis global.",
                        ]
                    plan = editorial_chunks.snap_plan_to_safe_boundaries(plan, base_master)
                    trace.update({"planner": plan["planner"], "fallback": True,
                                  "fallback_reason": str(error)})
                atomic_write_json(stage / proposed_relative, plan)
                atomic_write_json(stage / trace_relative, trace)
                progress(1.0)
                return {"planner": plan["planner"], "chunks": len(plan["chunks"]),
                        "fallback": trace.get("fallback", False)}

            store.run("chunk_plan", "Codex · separación semántica global",
                      params={"planner": codex_chunker.PLANNER_VERSION,
                              "mode": resolved["chunking"]["mode"],
                              "model": resolved["chunking"]["model"],
                              "count": count,
                              "boundary_snap": editorial_chunks.BOUNDARY_SNAP_VERSION},
                      dependencies=["master"], outputs=[proposed_relative, trace_relative],
                      action=plan_action, validate=_validate_json,
                      reusable_if=lambda manifest: not bool(
                          (manifest.get("extra") or {}).get("fallback")))
            selected_plan = editorial_chunks.validate_plan(
                read_json(root / proposed_relative), base_master)
        else:
            _emit(event_cb, "step", step="chunk_plan",
                  label="Plan de chunks revisado/importado", status="reused")
        completed()

        def chunks_action(stage, progress):
            master = read_json(base_master_path)
            staged_master = stage / master_relative
            atomic_write_json(staged_master, master)
            editorial_chunks.apply_plan(stage, staged_master, selected_plan)
            progress(1.0)
            return {"chunks": len(selected_plan["chunks"]),
                    "planner": selected_plan.get("planner", "agent")}

        # El paso publica master actualizado, vistas y toda la carpeta chunks.
        materialized = []
        for chunk in selected_plan["chunks"]:
            materialized.extend(f"chunks/{chunk['chunk_id']}/{name}" for name in (
                "transcript.md", "signals-summary.json", "laughter.json", "arousal.json",
                "intensity.json", "analysis-request.md"))
        store.run("chunks", "Chunks macro + vistas por chunk",
                  params={"plan_digest": digest_json(selected_plan)},
                  dependencies=["master"], outputs=[master_relative, *chunk_outputs, *materialized],
                  action=chunks_action)
        # moments.md pertenece al agente/editor, no al cache de derivados. Se crea una
        # sola vez y nunca se pisa al reanudar o cambiar otros artefactos.
        for chunk in selected_plan["chunks"]:
            moments = root / "chunks" / chunk["chunk_id"] / "moments.md"
            if not moments.exists():
                atomic_write_text(moments, f"# Momentos — {chunk['title']}\n\n"
                                  "Pendiente de análisis profundo por el agente.\n")
        completed()

        state = {
            "schema": "editorial-run/1", "status": "ok",
            "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": str(resolved["source"]), "root": str(root),
            "master": str(master_path), "tracks": resolved["tracks"],
            "chunk_planner": selected_plan.get("planner"),
        }
        # Evitar serializar el inventario ffprobe duplicado dentro de media_track.
        state["tracks"] = [{key: value for key, value in item.items() if key != "media_track"}
                           for item in resolved["tracks"]]
        atomic_write_json(root / "run.json", state)
        _emit(event_cb, "done", result=state)
        return state


def apply_agent_chunks(master_path: str | Path, document_path: str | Path, *,
                       reuse_proposal: bool = False) -> dict:
    """Aplica una respuesta de Codex/agente y regenera únicamente derivados de chunks."""
    master_path = Path(master_path)
    root = master_path.parent
    with _RunLock(root / ".work"):
        master = read_json(master_path)
        document = read_json(document_path)
        if not isinstance(document, dict) or not document.get("source_master_digest"):
            raise ValueError("el plan externo debe incluir source_master_digest (ver chunk-agent-request.md)")
        proposal_digest = digest_json(document)
        selected = root / ".work/chunks.selected.json"
        if reuse_proposal and selected.is_file():
            saved = read_json(selected)
            if (saved.get("source_proposal_digest") == proposal_digest and
                    saved.get("source_master_digest") == editorial_chunks.source_master_digest(master)):
                return editorial_chunks.validate_plan(saved, master)
        document = editorial_chunks.snap_plan_to_safe_boundaries(document, master)
        document["source_proposal_digest"] = proposal_digest
        return editorial_chunks.apply_plan(root, master_path, document,
                                           persist_selection=True)


def _parse_track(value: str) -> dict:
    index_text, separator, label = value.partition("=")
    try:
        index = int(index_text)
    except ValueError as error:
        raise ValueError(f"pista inválida «{value}»; usa ÍNDICE=ETIQUETA") from error
    return {"stream_index": index, "label": label.strip() or f"Voz {index + 1}"}


def main(argv=None) -> int:
    """CLI headless para que Codex y scripts operen el pipeline sin automatizar Tk."""
    import argparse

    parser = argparse.ArgumentParser(description="Pipeline editorial multipista")
    subcommands = parser.add_subparsers(dest="command", required=True)
    run_parser = subcommands.add_parser("run", help="procesar un medio")
    run_parser.add_argument("source")
    run_parser.add_argument("--project-dir", required=True)
    run_parser.add_argument("--project-name")
    run_parser.add_argument("--track", action="append", required=True,
                            metavar="ÍNDICE=ETIQUETA",
                            help="pista de audio marcada como voz; se puede repetir")
    run_parser.add_argument("--model", default=None, help="Whisper (default: el de Ajustes)")
    run_parser.add_argument("--language", default="es")
    run_parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    run_parser.add_argument("--chunks", type=int, default=None)
    run_parser.add_argument("--chunker", choices=("external", "codex", "local"), default="external")
    run_parser.add_argument("--codex-model")
    run_parser.add_argument("--codex-timeout", type=float, default=1_800,
                            help="límite de la lectura semántica, en segundos")
    run_parser.add_argument("--no-chunk-fallback", action="store_true",
                            help="fallar si Codex no está disponible")
    run_parser.add_argument("--rebuild", action="store_true")
    run_parser.add_argument("--diarize", action="store_true", help="separar hablantes con el motor de Ajustes")
    run_parser.add_argument("--speakers", type=int, help="número de hablantes por pista (activa diarización)")
    run_parser.add_argument("--no-align", action="store_true", help="sin alineación MMS")
    run_parser.add_argument("--no-laughter", action="store_true", help="sin detección de risa")
    run_parser.add_argument("--no-prosody", action="store_true", help="sin intensidad + emoción")
    apply_parser = subcommands.add_parser("apply-chunks", help="validar y aplicar JSON del agente")
    apply_parser.add_argument("master")
    apply_parser.add_argument("document")
    arguments = parser.parse_args(argv)

    if arguments.command == "apply-chunks":
        result = apply_agent_chunks(arguments.master, arguments.document)
        print(json.dumps({"status": "ok", "chunks": len(result["chunks"])}, ensure_ascii=False))
        return 0

    try:
        tracks = [_parse_track(value) for value in arguments.track]
    except ValueError as error:
        parser.error(str(error))
    spec = {
        "source": arguments.source, "project_dir": arguments.project_dir,
        "project_name": arguments.project_name, "tracks": tracks,
        "transcription": {"model": arguments.model, "language": arguments.language,
                          "device": arguments.device},
        "chunk_count": arguments.chunks, "rebuild": arguments.rebuild,
        "diarization": {"num_speakers": arguments.speakers},
        "steps": {"diarization": arguments.diarize or arguments.speakers is not None,
                  "align": not arguments.no_align, "laughter": not arguments.no_laughter,
                  "prosody": not arguments.no_prosody},
        "chunking": {"mode": arguments.chunker, "model": arguments.codex_model,
                     "timeout_seconds": arguments.codex_timeout,
                     "fallback_local": not arguments.no_chunk_fallback},
    }

    def report(event: dict) -> None:
        if event["tipo"] == "log":
            print(event["message"], flush=True)
        elif event["tipo"] == "step":
            print(f"[{event['status']}] {event['label']}", flush=True)

    result = run(spec, event_cb=report)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
