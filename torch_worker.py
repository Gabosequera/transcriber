"""Run GPU inference in a fresh process.

On Windows it keeps Torch away from Whisper's cuDNN DLLs. On the Mac it also runs Whisper: the memory Metal
takes is only given back when the process ends, and the interface stays responsive meanwhile.
"""
from __future__ import annotations

from contextlib import contextmanager
import functools
import importlib
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

OPERATIONS = {"core.run_whisper": "Whisper", "align.align_words": "Alineación MMS",
              "diarization._community": "Diarización", "prosodia.extract_arousal": "Emoción",
              "metadata.extract": "Emoción", "laughter.detect": "Risa"}
CPU_ON_MAC = {"diarization._community"}            # sin medir en Metal: sigue como estaba
ONLY_ON_MAC = {"metadata.extract"}                 # sin medir con NVIDIA: sigue como estaba
DEVICE_ENV = "TRANSCRIPTOR_TORCH_WORKER_DEVICE"
GPU = "mps" if sys.platform == "darwin" else "cuda"
_TURN = threading.Lock()                           # un solo trabajo de GPU a la vez


def child_environment(device):
    env = os.environ.copy()
    # core adds pip NVIDIA DLL directories for CTranslate2. Torch must use its own.
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                if "/nvidia/" not in p.replace("\\", "/").lower())
    env[DEVICE_ENV] = device
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def should_isolate(operation=None):
    import hardware
    if DEVICE_ENV in os.environ or not hardware.gpu_prefer():
        return False
    if sys.platform == "darwin":
        return operation not in CPU_ON_MAC and hardware.mps_available()
    return os.name == "nt" and operation not in ONLY_ON_MAC and bool(hardware._gpu_nvidia_smi().get("name"))


def isolated(function):
    operation = f"{function.__module__}.{function.__name__}"

    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        if not should_isolate(operation):
            return function(*args, **kwargs)
        bound = inspect.signature(function).bind(*args, **kwargs)
        params = dict(bound.arguments)
        callbacks = {key: params.pop(key, None) for key in ("log_cb", "progress_cb", "cancel")}
        return run(operation, params, **callbacks)
    return wrapped


@contextmanager
def _turn(cancel):
    while not _TURN.acquire(timeout=0.25):
        _check(cancel)
    try:
        yield
    finally:
        _TURN.release()


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("inferencia cancelada")


def run(operation, params, *, log_cb=None, progress_cb=None, cancel=None):
    """Hace el trabajo en la GPU y, si falla, lo repite entero en la CPU en otro proceso."""
    import hardware
    if operation not in OPERATIONS and operation != "probe":
        raise ValueError("Operación Torch no permitida")
    label = OPERATIONS.get(operation, operation)
    log = log_cb or (lambda *_: None)
    reached = base = 0.0

    def progress(fraction, *rest):
        # Al repetir en la CPU, la barra sigue desde donde estaba. No vuelve atrás.
        nonlocal reached
        reached = max(reached, base + (1 - base) * fraction)
        if progress_cb:
            progress_cb(reached, *rest)

    with _turn(cancel), tempfile.TemporaryDirectory(prefix="transcriptor-torch-") as directory:
        directory = Path(directory)
        request = directory / "request.json"
        request.write_text(json.dumps({"operation": operation, "params": params}, default=str), encoding="utf-8")
        for device in (GPU, "cpu"):
            _check(cancel)
            log(f"{label}: {hardware.device_name(device)}, en un proceso aparte.")
            output = _launch(directory, request, device, log, progress, cancel)
            if output.get("ok"):
                return output["value"]
            if output.get("message"):
                raise hardware.UserError(output["message"])
            # En el Mac cualquier fallo se repite en la CPU: Metal no distingue los suyos con un tipo de error.
            if device == "mps" or device == "cuda" and (output.get("cuda_error") or not output):
                base = reached
                log(f"⚠ {label}: falló en la GPU ({output.get('error_type', 'proceso terminado')}). "
                    "Se repite entero en la CPU, en un proceso nuevo.")
                continue
            # No exception text: model libraries may include credentials in download errors.
            raise RuntimeError(f"Falló {label} en {hardware.device_name(device)} "
                               f"({output.get('error_type', 'proceso terminado')}).")


def _launch(directory, request, device, log, progress, cancel):
    """Un intento. Devuelve lo que dejó escrito el proceso, o {} si murió antes de escribirlo."""
    result, events = directory / "result.json", directory / "events.jsonl"
    result.unlink(missing_ok=True)
    events.write_text("", encoding="utf-8")
    with (directory / "diagnostics.log").open("w", encoding="utf-8") as diagnostics:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(request), str(result), str(events)],
            env=child_environment(device), stdout=diagnostics, stderr=diagnostics,
            **({"creationflags": 0x08000000} if os.name == "nt" else {}))
        try:
            with events.open(encoding="utf-8") as stream:
                while True:
                    _check(cancel)
                    ended = process.poll() is not None     # antes de leer, para no perder los últimos avisos
                    offset = stream.tell()
                    line = stream.readline()
                    if line and line.endswith("\n"):
                        event = json.loads(line)
                        (log if event["kind"] == "log" else progress)(*event["args"])
                    elif ended:
                        break
                    else:
                        stream.seek(offset)
                        time.sleep(0.1)
            process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
    return json.loads(result.read_text(encoding="utf-8")) if result.exists() else {}


def _end_with_parent(directory):
    """Si la app se cierra de golpe, este proceso no se queda trabajando solo."""
    parent = os.getppid()

    def watch():
        while os.getppid() == parent:
            time.sleep(1)
        shutil.rmtree(directory, ignore_errors=True)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def main(request, result, events):
    import hardware  # loads app_paths and configures caches before importing Torch
    _end_with_parent(Path(result).parent)

    def emit(kind, *args):
        with Path(events).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": kind, "args": args}, ensure_ascii=False) + "\n")
    try:
        import torch  # first CUDA library loaded in this process
        device = os.environ[DEVICE_ENV]
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA driver unavailable")
        if device == "mps" and not torch.backends.mps.is_available():
            raise RuntimeError("Metal unavailable")
        payload = json.loads(Path(request).read_text(encoding="utf-8"))
        operation = payload["operation"]
        if operation == "probe":
            x = torch.randn(1, 1, 256, device=device)
            y = torch.nn.functional.conv1d(x, torch.ones(1, 1, 3, device=device))
            value = {"device": device, "finite": bool(torch.isfinite(y).all().item()),
                     "cudnn": torch.backends.cudnn.version()}
        elif operation in OPERATIONS:
            module, name = operation.split(".")
            params = payload["params"]
            # Conservative batches fit smaller laptop GPUs; CPU keeps existing defaults.
            if device == "cuda" and module in ("prosodia", "laughter"):
                params["batch_size"] = min(int(params.get("batch_size", 1)), 1)
            params.update(log_cb=lambda *a: emit("log", *a), progress_cb=lambda *a: emit("progress", *a))
            value = getattr(importlib.import_module(module), name)(**params)
        else:
            raise ValueError("Operación no permitida")
        output = {"ok": True, "value": value}
        code = 0
    except Exception as error:
        output = {"ok": False, "cuda_error": hardware.is_cuda_oom(error), "error_type": type(error).__name__}
        if isinstance(error, hardware.UserError):
            output["message"] = str(error)
        code = 1
    Path(result).write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
