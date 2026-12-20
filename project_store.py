"""Small, atomic project manifests. Media are always references, never copied."""

from __future__ import annotations

import copy
import math
import re
import shutil
import time
import uuid
from pathlib import Path

import media_sequence as seq
from editorial_io import atomic_write_json, read_json
from editorial_trims import same_identity

NAME = "Proyecto.transcriptor"
SCHEMA = "transcriptor-project/1"
HISTORY = 12


def validate(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("Formato de proyecto desconocido.")
    active = data.get("active")
    if active is not None:
        if not isinstance(active, str) or not re.fullmatch("[0-9a-f]{32}", active):
            raise ValueError("Identificador de secuencia inválido.")
        doc = data.get("sequence")
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != seq.SCHEMA
            or not doc.get("tracks")
        ):
            raise ValueError("Falta la secuencia del proyecto.")
        for row in doc["tracks"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("path"), str)
                or not Path(row["path"]).is_absolute()
            ):
                raise ValueError("Referencia de medio inválida.")
        if not isinstance(data.get("fingerprint"), dict):
            raise ValueError("Falta la identidad de la secuencia.")
    ui = data.get("editor")
    if not isinstance(ui, dict) or ui.get("mode", "source") not in (
        "source",
        "montage",
    ):
        raise ValueError("Estado del editor inválido.")
    for name in ("view", "loop"):
        pair = ui.get(name)
        if pair is not None and (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(
                type(x) not in (float, int) or not math.isfinite(x) or x < 0
                for x in pair
            )
        ):
            raise ValueError("Rango de edición inválido.")
    for name in ("position", "scroll"):
        n = ui.get(name, 0)
        if type(n) not in (float, int) or not math.isfinite(n) or n < 0:
            raise ValueError("Posición del editor inválida.")
    return data


def snapshot(active=None, sequence=None, fingerprint=None, editor=None):
    return validate(
        {
            "schema": SCHEMA,
            "active": active,
            "sequence": copy.deepcopy(sequence),
            "fingerprint": fingerprint,
            "editor": editor or {},
        }
    )


class Project:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.file = self.root / NAME
        self.history = self.root / "Autosave"
        self.last = None

    def folder(self, active):
        if not re.fullmatch("[0-9a-f]{32}", active):
            raise ValueError("Secuencia desconocida.")
        folder = self.root / "Sequences" / active
        if folder.resolve() != folder:
            raise ValueError("La secuencia debe estar dentro del proyecto.")
        return folder

    def new_folder(self):
        return self.folder(uuid.uuid4().hex)

    def create(self):
        self.root.mkdir(exist_ok=True, parents=True)
        if any(p.name != ".DS_Store" for p in self.root.iterdir()):
            raise ValueError(
                "Elige una carpeta vacía o crea una nueva con el selector."
            )
        for sub in (
            "Sequences",
            "AI/chats",
            "Cache/waveforms",
            "Autosave",
            "Exports/Premiere",
            "Exports/XML",
            "Exports/Render",
        ):
            (self.root / sub).mkdir(parents=True)
        self.save(snapshot())

    def versions(self):
        return sorted(self.history.glob("revision-*.json"), reverse=True)

    def load(self, revision=None):
        data = validate(read_json(revision or self.file))
        if revision is None:
            self.last = data
        return copy.deepcopy(data)

    def save(self, data):
        validate(data)
        if data == self.last:
            return False
        if self.last is not None:
            if read_json(self.file) != self.last:
                raise ValueError(
                    "El proyecto cambió en otra ventana. Abre la versión actual antes de guardar."
                )
            atomic_write_json(
                self.history / f"revision-{time.time_ns()}.json", self.last
            )
        atomic_write_json(self.file, data)
        self.last = copy.deepcopy(data)
        for previous in self.versions()[HISTORY:]:
            previous.unlink(missing_ok=True)
        return True

    def prepare(self, data, replacements=None):
        """Rebuild a missing or stale .tseq only after validating all originals."""
        validate(data)
        path = self.folder(data["active"]) / "Secuencia.tseq"
        doc = copy.deepcopy(data["sequence"])
        for row in doc["tracks"]:
            row["path"] = str((replacements or {}).get(row["path"], row["path"]))
        info = seq.compose(path, doc)
        if not same_identity(data["fingerprint"], info["sequence_fp"]):
            raise ValueError(
                "Los originales no coinciden con la huella guardada. Revisa las rutas."
            )
        try:
            current = read_json(path)
        except (OSError, ValueError):
            current = None
        if current != info["sequence"]:
            atomic_write_json(path, info["sequence"])
        return info

    def duplicate(self, destination, data):
        """Only copy working data. Never descend into exports, caches or original media."""
        other = Project(destination)
        if other.root.is_relative_to(self.root):
            raise ValueError("Elige una carpeta fuera del proyecto actual.")
        other.create()
        pairs = [(self.root / "AI", other.root / "AI")]
        if data["active"]:
            pairs.append((self.folder(data["active"]), other.folder(data["active"])))
        for source, target in pairs:
            if source.exists():
                if source.is_symlink() or any(
                    p.is_symlink() for p in source.rglob("*")
                ):
                    raise ValueError(
                        "No se pueden duplicar enlaces dentro del proyecto."
                    )
                shutil.copytree(source, target, dirs_exist_ok=True)
        other.save(data)
        return other
