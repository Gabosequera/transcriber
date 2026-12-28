"""Utilidades compartidas por el pipeline editorial.

Este módulo concentra escritura atómica, hashes y normalización temporal. No importa
Tk ni modelos de ML, por lo que también puede usarse desde tests y herramientas CLI.
"""
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable


SCHEMA_MASTER = "editorial-master/1"
SCHEMA_CHUNKS = "editorial-chunks/1"


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest_json(value: Any) -> str:
    hasher = hashlib.sha256()
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
    for chunk in encoder.iterencode(value):
        hasher.update(chunk.encode("utf-8"))
    return hasher.hexdigest()


def hash_file(path: str | Path, *, full_limit: int = 512 * 1024 * 1024) -> str:
    """Hash estable de un artefacto.

    Los JSON se hashean completos. Para medios mayores de 512 MiB se usa tamaño,
    mtime y tres bloques; evita releer varios GiB en cada reanudación sin confundir
    archivos pequeños modificados.
    """
    source = Path(path)
    stat = source.stat()
    hasher = hashlib.sha256()
    hasher.update(str(stat.st_size).encode("ascii"))
    if stat.st_size <= full_limit:
        with source.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(block)
        return hasher.hexdigest()

    hasher.update(str(stat.st_mtime_ns).encode("ascii"))
    block_size = 4 * 1024 * 1024
    with source.open("rb") as handle:
        for offset in (0, max(0, stat.st_size // 2 - block_size // 2),
                       max(0, stat.st_size - block_size)):
            handle.seek(offset)
            hasher.update(handle.read(block_size))
    return hasher.hexdigest()


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


_NO_ROOM = "No queda espacio en el disco."
_NO_DISK = "El disco no responde. Comprueba que esté conectado."
_REASONS = {
    errno.ENOSPC: _NO_ROOM,
    errno.EDQUOT: _NO_ROOM,
    errno.EROFS: "El disco es de solo lectura.",
    errno.EACCES: "No hay permiso para leer o guardar en la carpeta «{folder}».",
    errno.EPERM: "No hay permiso para leer o guardar en la carpeta «{folder}».",
    errno.ENOENT: "No se encuentra «{name}».",
    errno.EIO: _NO_DISK,
    errno.ENXIO: _NO_DISK,
    errno.ENODEV: _NO_DISK,
}


def explain(error: BaseException) -> str:
    """Un error del sistema de archivos, dicho en español. Los demás ya traen su mensaje."""
    reason = _REASONS.get(error.errno) if isinstance(error, OSError) else None
    if reason is None or "{" in reason and not error.filename:
        return str(error)
    path = Path(os.fsdecode(error.filename or ""))
    return reason.format(name=path.name, folder=(path if path.is_dir() else path.parent).name)


@contextmanager
def plain_errors():
    """En la línea de comandos, un archivo que falta o está dañado se dice en una frase, sin el rastro de Python."""
    try:
        yield
    except json.JSONDecodeError as error:
        sys.exit(f"✗ Ese JSON está dañado o incompleto (línea {error.lineno}).")
    except (OSError, RuntimeError) as error:
        sys.exit(f"✗ {explain(error)}")


_projects: dict[Path, tuple[int, str]] = {}  # Carpeta de cada proyecto abierto: su inodo y su manifiesto.


def watch_project(manifest: str | Path) -> None:
    """Desde aquí nada recrea a medias la carpeta de este proyecto si deja de estar en su sitio."""
    manifest = Path(manifest)
    _projects[manifest.parent] = manifest.parent.stat().st_ino, manifest.name


def forget_project(manifest: str | Path) -> None:
    _projects.pop(Path(manifest).parent, None)


def _in_place(root: Path, inode: int, manifest: str) -> bool:
    try:
        # Al reconectar un disco puede cambiar el inodo. Entonces la reconoce su manifiesto.
        return root.stat().st_ino == inode or (root / manifest).is_file()
    except OSError:
        return False


def make_folder(path: str | Path, mode: int = 0o777) -> Path:
    """Crea la carpeta que falte, salvo dentro de un proyecto abierto que ya no está en su sitio."""
    path = Path(path)
    for root, (inode, manifest) in tuple(_projects.items()):
        if path.is_relative_to(root) and not _in_place(root, inode, manifest):
            raise FileNotFoundError(f"No se encuentra la carpeta del proyecto «{root.name}».")
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    return path


def require_writable(folder: str | Path) -> None:
    """Crea la carpeta de destino y falla antes de trabajar, no al guardar, si en ella no se puede escribir."""
    try:
        make_folder(folder)
        tempfile.TemporaryFile(dir=folder).close()
    except OSError as error:
        raise RuntimeError(f"{explain(error)} Elige otra carpeta de destino.") from error


def atomic_write_text(path: str | Path, text: str) -> Path:
    destination = Path(path)
    make_folder(destination.parent)
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp",
                                     dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(6):
            try:
                os.replace(temporary, destination)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(.02 * 2 ** attempt)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return destination


def atomic_write_json(path: str | Path, value: Any, *, indent: int = 2) -> Path:
    return atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=indent) + "\n")


def keep_aside(path: str | Path) -> str:
    """Guarda al lado una copia de un archivo que no se pudo leer, antes de que otro ocupe su sitio, y devuelve
    su nombre. Puede ser de una versión más nueva de la app.

    Se copia y no se mueve: si el nuevo no se puede guardar, el archivo sigue donde estaba."""
    path = Path(path)
    if not path.is_file():
        return ""
    content = path.read_bytes()
    for kept in path.parent.glob(f"{path.stem}-dañado-*{path.suffix}"):
        if kept.read_bytes() == content:
            return kept.name
    kept = path.with_name(f"{path.stem}-dañado-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
    shutil.copyfile(path, kept)
    return kept.name


def finite_time(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} debe ser un número finito")
    return float(value)


def validate_range(start: Any, end: Any, duration: float, *, label: str) -> tuple[float, float]:
    start_f = finite_time(start, name=f"{label}.t_ini")
    end_f = finite_time(end, name=f"{label}.t_fin")
    if start_f < 0 or end_f <= start_f or end_f > duration + 0.01:
        raise ValueError(f"{label}: rango inválido {start_f:.3f}..{end_f:.3f} "
                         f"para duración {duration:.3f}")
    return start_f, min(end_f, duration)


def format_time(seconds: float) -> str:
    milliseconds = int(round(max(0.0, seconds) * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def parse_time(value: str | float | int) -> float:
    if isinstance(value, (float, int)):
        return float(value)
    text = value.strip()
    if not text:
        raise ValueError("timecode vacío")
    if ":" not in text:
        return float(text)
    parts = text.split(":")
    if len(parts) == 2:
        hours, minutes, seconds = 0, int(parts[0]), float(parts[1])
    elif len(parts) == 3:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), float(parts[2])
    else:
        raise ValueError(f"timecode inválido: {value}")
    if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise ValueError(f"timecode inválido: {value}")
    return hours * 3600 + minutes * 60 + seconds


def slug(value: str, *, fallback: str = "proyecto") -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_text).strip("-._").lower()
    return clean or fallback


def track_id(position: int) -> str:
    if position < 0:
        raise ValueError("position no puede ser negativo")
    result = ""
    number = position
    while True:
        number, remainder = divmod(number, 26)
        result = chr(65 + remainder) + result
        if number == 0:
            return result
        number -= 1


def normalized_tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", (text or "").lower())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.findall(r"[a-z0-9]{2,}", normalized)


def overlaps(start: float, end: float, event: dict) -> float:
    event_start = float(event.get("t_ini", event.get("start", 0.0)))
    event_end = float(event.get("t_fin", event.get("end", event_start)))
    return max(0.0, min(end, event_end) - max(start, event_start))


def slice_events(events: Iterable[dict], start: float, end: float) -> list[dict]:
    return [event for event in events if overlaps(start, end, event) > 0]
