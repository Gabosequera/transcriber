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
from editorial_io import atomic_write_json, atomic_write_text, read_json
from editorial_trims import same_identity

NAME = "Proyecto.transcriptor"
SCHEMA = "transcriptor-project/1"
HISTORY = 12
EDIT_FILES = (
    "Secuencia.marcas.json",
    "editorial/views/trims.json",
    "editorial/views/chunks.json",
    "editorial/views/lanes.json",
    "editorial/views/montaje.json",
)


def _edit_paths(folder):
    paths = [folder / name for name in EDIT_FILES]
    paths.extend((folder / "editorial/layers").glob("*.json"))
    for path in paths:
        if path.resolve() != path:
            raise ValueError("Enlace inesperado en las ediciones del proyecto.")
        if path.is_file():
            yield path


def _copy_work(source, target):
    if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("No se pueden duplicar enlaces dentro del proyecto.")
    shutil.copytree(source, target, dirs_exist_ok=True)


def _rebase_copy(folder):
    # Only touch an unpublished copy. A path change affects the master digest
    # but must not resurrect stale proposals or disconnect the existing chat.
    from editorial_chunks import source_master_digest

    root = folder / "editorial"
    for path in root.glob("*.editorial.master.json"):
        master = read_json(path)
        previous = source_master_digest(master)
        master.setdefault("chat_origin", previous)
        master["media"]["path"] = str(folder / "Secuencia.tseq")
        current = source_master_digest(master)
        atomic_write_json(path, master)
        for target in [root / "views/chunks.json", *(root / "layers").glob("*.json")]:
            if target.is_file():
                doc = read_json(target)
                if doc.get("source_master_digest") == previous:
                    doc["source_master_digest"] = current
                    atomic_write_json(target, doc)


def _validate_view(ui):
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
    if ui.get("view") and ui["view"][1] <= 0:
        raise ValueError("Zoom inválido.")
    if ui.get("loop") and ui["loop"][1] <= ui["loop"][0]:
        raise ValueError("Rango de repetición inválido.")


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
    _validate_view(ui)
    if "other_view" in ui:
        other = ui["other_view"]
        if not isinstance(other, dict) or not other.get("view"):
            raise ValueError("Falta la vista del modo alternativo.")
        _validate_view(other)
    options = ui.get("options", {})
    if (
        not isinstance(options, dict)
        or options
        and (
            not isinstance(options.get("model"), str)
            or not isinstance(options.get("num_speakers"), str)
            or not isinstance(options.get("steps"), dict)
        )
    ):
        raise ValueError("Opciones de transcripción inválidas.")
    selection = ui.get("selection", [])
    if (
        not isinstance(selection, list)
        or any(
            not isinstance(key, list)
            or len(key) != 3
            or not isinstance(key[0], str)
            or not isinstance(key[1], str)
            or type(key[2]) is not int
            for key in selection
        )
        or len({key[0] for key in selection}) > 1
    ):
        raise ValueError("Selección de capa inválida.")
    for name in ("clips", "empty"):
        items = ui.get(name, [])
        if not isinstance(items, list) or not all(isinstance(s, str) for s in items):
            raise ValueError("Selección de pistas inválida.")
    if ui.get("tool", "select") not in ("select", "cut"):
        raise ValueError("Herramienta inválida.")
    if "edits" in data:
        edits = data["edits"]
        if not isinstance(edits, dict) or any(
            (
                key not in EDIT_FILES
                and not re.fullmatch(r"editorial/layers/[a-zA-Z0-9_-]+\.json", key)
            )
            or not isinstance(value, str)
            for key, value in edits.items()
        ):
            raise ValueError("Archivos de recuperación inválidos.")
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
        self._cache = {}
        self._edits = {}

    def _read_edits(self, data):
        # Cache unmodified text, including large clip lists. Exclude models,
        # machine transcripts and renders from the rolling edit history.
        cache, edits = {}, {}
        if data["active"]:
            folder = self.folder(data["active"])
            for path in _edit_paths(folder):
                stat = path.stat()
                key = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                cache[key] = (
                    self._cache[key]
                    if key in self._cache
                    else path.read_text(encoding="utf-8-sig")
                )
                edits[path.relative_to(folder).as_posix()] = cache[key]
        self._cache = cache
        return edits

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
            if "edits" in data:
                raise ValueError("Usa Recuperar versión para abrir este archivo.")
            self._edits = self._read_edits(data)
            self.last = data
        return copy.deepcopy(data)

    def save(self, data):
        validate(data)
        if "edits" in data:
            raise ValueError(
                "Primero restaura la versión en una secuencia independiente."
            )
        edits = self._read_edits(data)
        if data == self.last and edits == self._edits:
            return False
        if self.history.resolve() != self.history:
            raise ValueError("La carpeta de versiones debe pertenecer al proyecto.")
        if self.last is not None:
            if read_json(self.file) != self.last:
                raise ValueError(
                    "El proyecto cambió en otra ventana. Abre la versión actual antes de guardar."
                )
            revision = (
                dict(self.last, edits=self._edits) if self.last["active"] else self.last
            )
            atomic_write_json(
                self.history / f"revision-{time.time_ns()}.json", revision
            )
        atomic_write_json(self.file, data)
        self.last = copy.deepcopy(data)
        self._edits = edits
        for previous in self.versions()[HISTORY:]:
            previous.unlink(missing_ok=True)
        return True

    def prepare(self, data, replacements=None):
        """Rebuild a missing or stale .tseq only after validating all originals."""
        validate(data)
        source = self.folder(data["active"])
        folder = self.new_folder() if "edits" in data else source
        path = folder / "Secuencia.tseq"
        doc = copy.deepcopy(data["sequence"])
        for row in doc["tracks"]:
            row["path"] = str((replacements or {}).get(row["path"], row["path"]))
        info = seq.compose(path, doc)
        if not same_identity(data["fingerprint"], info["sequence_fp"]):
            raise ValueError(
                "Los originales no coinciden con la huella guardada. Revisa las rutas."
            )
        if "edits" in data:
            if source.exists():
                _copy_work(source, folder)
            # Only remove files inside the new UUID. The live session remains intact.
            for target in _edit_paths(folder):
                target.unlink()
            for name, text in data["edits"].items():
                atomic_write_text(folder / name, text)
            _rebase_copy(folder)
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
                _copy_work(source, target)
        if data["active"]:
            _rebase_copy(other.folder(data["active"]))
        other.save(data)
        return other
