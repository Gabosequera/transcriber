"""Borradores locales de Podcast. No forman parte del historial de conversación."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock

from editorial_io import atomic_write_text, json_bytes, make_folder

_ID = re.compile(r"[0-9]{20}-[0-9a-f]{32}")
_CLOSED = {"accepted", "dismissed", "stale"}
_STATES = _CLOSED | {"checking", "pending", "warning", "approved", "invalid", "failed"}
_RESERVED = {"id", "created", "_revision", "_digest"}
_WRITE_LOCK = Lock()
_HEADER_LIMIT = 1024
_SUMMARY_KEYS = ("id", "created", "status")


def _digest(data):
    return hashlib.sha256(json_bytes(data)).hexdigest()


def _encode(draft):
    """Un solo JSON atómico. La primera línea permite listar sin leer la propuesta."""
    if not isinstance(draft.get("status"), str) or draft["status"] not in _STATES:
        raise ValueError("Estado de borrador desconocido.")
    payload = json.dumps(
        draft, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    summary = {key: draft[key] for key in _SUMMARY_KEYS}
    body = '"draft":' + payload + "}\n"
    summary["size"] = len(body.encode("utf-8"))
    header = {"summary": summary, "checksum": _digest(summary)}
    return json.dumps(header)[:-1] + ",\n" + body


def _summary(line, size, draft_id):
    if not line.endswith(b",\n"):
        raise ValueError("Cabecera de borrador dañada.")
    header = json.loads(line[:-2] + b"}")
    summary = header.get("summary") if isinstance(header, dict) else None
    if (
        not isinstance(summary, dict)
        or summary.get("id") != draft_id
        or summary.get("size") != size - len(line)
        or not isinstance(summary.get("created"), str)
        or not isinstance(summary.get("status"), str)
        or summary["status"] not in _STATES
        or header.get("checksum") != _digest(summary)
    ):
        raise ValueError("El borrador se modificó o está incompleto.")
    return {key: summary[key] for key in _SUMMARY_KEYS}


@contextmanager
def _writer(directory):
    # Serializar la comprobación de revisión y el reemplazo, también entre ventanas
    # de macOS. Bloquear el archivo sería insuficiente porque cambia su inodo.
    with _WRITE_LOCK:
        if os.name != "posix":
            yield
            return
        import fcntl

        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


class DraftStore:
    def __init__(self, directory: Path):
        path = Path(directory).absolute()
        # En macOS los temporales de usuario suelen empezar por /var o /tmp.
        if sys.platform == "darwin" and path.parts[1:2] in (("var",), ("tmp",)):
            path = Path("/private", *path.parts[1:])
        self.directory = path

    def _check_directory(self, create=False):
        for path in (*reversed(self.directory.parents), self.directory):
            if path.name == ".." or path.is_symlink() or path.is_junction():
                raise ValueError(
                    "La ruta de borradores contiene un enlace o un tramo no válido."
                )
            if create and not path.exists():
                make_folder(path, 0o700)

    def _ids(self):
        self._check_directory()
        if not self.directory.exists():
            return []
        return sorted(
            (p.stem for p in self.directory.glob("*.json") if _ID.fullmatch(p.stem)),
            reverse=True,
        )

    def prepare(self):
        """Check the actual project volume before consuming a model call."""
        self._check_directory(create=True)
        with _writer(self.directory), tempfile.TemporaryFile(dir=self.directory):
            pass

    def _path(self, draft_id):
        if not isinstance(draft_id, str) or not _ID.fullmatch(draft_id):
            raise ValueError("Identificador de borrador no válido.")
        return self.directory / (draft_id + ".json")

    def _read(self, draft_id, *, summary_only=False):
        path = self._path(draft_id)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("El borrador debe ser un archivo local sin enlaces.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            line = stream.readline(_HEADER_LIMIT)
            summary = _summary(line, info.st_size, draft_id)
            if summary_only and info.st_size > _HEADER_LIMIT:
                return summary
            draft = json.loads(line + stream.read()).get("draft")
        if (
            not isinstance(draft, dict)
            or any(draft.get(key) != value for key, value in summary.items())
            or type(draft.get("_revision")) is not int
            or draft.get("_digest")
            != _digest({k: v for k, v in draft.items() if k != "_digest"})
        ):
            raise ValueError("El borrador se modificó fuera de Transcriptor.")
        return summary if summary_only else draft

    def load(self, draft_id: str) -> dict:
        self._check_directory()
        return self._read(draft_id)

    def _save(self, data):
        # Normalizar también las tuplas de rangos antes de calcular la revisión.
        data = json.loads(json.dumps(data, allow_nan=False, ensure_ascii=False))
        data["_digest"] = _digest(data)
        atomic_write_text(self._path(data["id"]), _encode(data))
        return data

    def create(self, data: dict, *, expected_parent=None) -> dict:
        if _RESERVED.intersection(data):
            raise ValueError("La propuesta contiene campos reservados.")
        self._check_directory(create=True)
        with _writer(self.directory):
            if expected_parent is not None and self._read(data["parent"]) != expected_parent:
                raise ValueError("El borrador cambió durante la consulta. Vuelve a abrirlo.")
            ids = self._ids()
            sequence = max(time.time_ns(), int(ids[0][:20]) + 1 if ids else 0)
            draft_id = f"{sequence:020d}-{uuid.uuid4().hex}"
            created = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return self._save(
                {
                    "status": "checking",
                    **data,
                    "id": draft_id,
                    "created": created,
                    "_revision": 1,
                }
            )

    def update(self, draft: dict, **changes) -> dict:
        if _RESERVED.intersection(changes):
            raise ValueError(
                "No se puede cambiar la identidad o revisión del borrador."
            )
        self._check_directory()
        with _writer(self.directory):
            current = self._read(draft.get("id"))
            if current != draft:
                raise ValueError(
                    "El borrador cambió. Vuelve a abrirlo antes de editarlo."
                )
            del current["_digest"]
            return self._save(
                {**current, **changes, "_revision": current["_revision"] + 1}
            )

    def list_recent(self) -> list[dict]:
        result = []
        for draft_id in self._ids():
            try:
                result.append(self._read(draft_id, summary_only=True))
            except (OSError, ValueError, RecursionError):
                continue
        return result

    def newest(self) -> str | None:
        """El identificador del último borrador guardado, esté como esté."""
        return next(iter(self._ids()), None)

    def active(self) -> dict | None:
        # El cierre de un reintento no debe reactivar su propuesta anterior.
        ids = self._ids()
        if not ids:
            return None
        try:
            draft = self._read(ids[0])
        except (FileNotFoundError, ValueError, RecursionError):
            return None
        return None if draft["status"] in _CLOSED else draft
