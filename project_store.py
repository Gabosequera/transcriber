"""Small, atomic project manifests. Media are always references, never copied."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import time
import uuid
import weakref
from pathlib import Path

import media_sequence as seq
from editorial_io import atomic_write_json, atomic_write_text, read_json
from editorial_trims import IDENTITY_KEYS, same_identity

NAME = "Proyecto.transcriptor"
SCHEMA = "transcriptor-project/1"
HISTORY = 12
RECOVERY = "Actual.transcriptor"
NAVIGATION = {"position", "view", "loop", "scroll", "mode", "other_view", "selection", "clips", "program"}
EDIT_FILES = (
    "Secuencia.marcas.json",
    "editorial/views/trims.json",
    "editorial/views/voice-review.json",
    "editorial/views/chunks.json",
    "editorial/views/lanes.json",
    "editorial/views/montaje.json",
    "editorial/views/angles.json",
    "editorial/views/draft-edits.json",
    "editorial/views/shorts.json",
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


def _check_edit(name, text):
    try:
        document = json.loads(text)
    except ValueError as error:
        raise ValueError(f"Edición dañada en {name}.") from error
    if isinstance(document, (dict, list)):
        return
    raise ValueError(f"Edición inválida en {name}.")


def validate(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("Formato de proyecto desconocido.")
    if not {"active", "sequence", "fingerprint"}.issubset(data):
        raise ValueError("El manifiesto está incompleto.")
    active = data["active"]
    if active is not None:
        if not isinstance(active, str) or not re.fullmatch("[0-9a-f]{32}", active):
            raise ValueError("Identificador de secuencia inválido.")
        doc = seq.validate_document(data["sequence"])
        if any(not Path(row["path"]).is_absolute() for row in doc["tracks"]):
            raise ValueError("Referencia de medio inválida.")
        fp = data["fingerprint"]
        if not isinstance(fp, dict) or any(fp.get(key) is None for key in IDENTITY_KEYS):
            raise ValueError("Falta la identidad de la secuencia.")
    elif data["sequence"] is not None or data["fingerprint"] is not None:
        raise ValueError("Falta el identificador de secuencia.")
    ui = data.get("editor")
    if not isinstance(ui, dict) or ui.get("mode", "source") not in (
        "source",
        "montage",
    ):
        raise ValueError("Estado del editor inválido.")
    if type(ui.get("program", False)) is not bool:
        raise ValueError("Vista del programa inválida.")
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
    if ui.get("tool", "select") not in ("select", "cut", "hand"):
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
        for name, text in edits.items():
            _check_edit(name, text)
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


def sequence_owner(path):
    """Recognize internal sessions even through aliases or after manifest loss."""
    folder = Path(path).resolve().parent
    if folder.parent.name.casefold() != "sequences" or not re.fullmatch("[0-9a-f]{32}", folder.name):
        return None
    project = Project(folder.parent.parent)
    if project.file.is_file() or project.history.is_dir():
        return project
    return None


class Project:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.file = self.root / NAME
        self.history = self.root / "Autosave"
        self.recovery = self.history / RECOVERY
        self.last = None
        self._cache = {}
        self._edits = {}
        self._directory = None
        self._release = None

    def reserve(self, current=None):
        """Protect sidecars as well as the manifest, which is replaced on save."""
        if os.name != "posix" or self._directory is not None:
            return
        import fcntl

        if current and current.root == self.root and current._directory is not None:
            # Keep the old workspace protected until the reload succeeds.
            fd = os.dup(current._directory)
        else:
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                os.close(fd)
                raise ValueError(
                    "Este proyecto está abierto en otra ventana. Ciérralo allí antes de editarlo aquí."
                ) from error
            except OSError:
                os.close(fd)
                raise
        self._directory = fd
        self._release = weakref.finalize(self, os.close, fd)

    def release(self):
        if self._release is not None:
            self._release()
            self._directory = self._release = None

    @classmethod
    def from_file(cls, path):
        path = Path(path).resolve()
        if path.name == RECOVERY and path.parent.name == "Autosave":
            return cls(path.parent.parent)
        if path.name != NAME:
            raise ValueError(f"Selecciona {NAME} o Autosave/{RECOVERY}.")
        return cls(path.parent)

    def load_recovery(self):
        if self.history.resolve() != self.history:
            raise ValueError("La carpeta de versiones debe pertenecer al proyecto.")
        for candidate in [self.recovery, *self.versions()]:
            try:
                return self.load(candidate)
            except (OSError, ValueError):
                continue
        raise ValueError("No se encontró una copia válida del proyecto.")

    def open_state(self, path):
        """Return the requested session and a reason to confirm recovery, if any."""
        explicit = Path(path).resolve() == self.recovery
        try:
            current = self.load()
        except (ValueError, OSError):
            return self.load_recovery(), "No se pudo leer el proyecto o una de sus ediciones."
        if explicit:
            return self.load_recovery(), "Elegiste la copia de recuperación."
        if current["active"] and self.recovery.is_file():
            try:
                backup = self.load(self.recovery)
            except (OSError, ValueError):
                # A damaged fallback must not prevent a valid project opening.
                return current, None
            if (
                backup["active"] == current["active"]
                and backup.get("edits", {}).keys() - self._edits.keys()
            ):
                return backup, "Faltan archivos de edición presentes en la última copia."
        return current, None

    def _read_edits(self, data):
        # Cache unmodified text, including large clip lists. Exclude models,
        # machine transcripts and renders from the rolling edit history.
        cache, edits = {}, {}
        if data["active"]:
            folder = self.folder(data["active"])
            for path in _edit_paths(folder):
                stat = path.stat()
                key = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if key in self._cache:
                    cache[key] = self._cache[key]
                else:
                    text = path.read_text(encoding="utf-8-sig")
                    _check_edit(path.name, text)
                    cache[key] = text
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
        self.reserve()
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
        return sorted(
            (p for p in self.history.glob("revision-*.json")
             if re.fullmatch(r"revision-[0-9]{19}\.json", p.name)
             and not p.is_symlink() and p.is_file()),
            reverse=True,
        )

    def load(self, revision=None):
        data = validate(read_json(revision or self.file))
        if revision is None:
            if "edits" in data:
                raise ValueError("Usa Recuperar versión para abrir este archivo.")
            self._edits = self._read_edits(data)
            self.last = data
        return copy.deepcopy(data)

    def _navigation_only(self, data, edits):
        if edits != self._edits or self.last["active"] != data["active"]:
            return False
        if self.last["sequence"] != data["sequence"] or self.last["fingerprint"] != data["fingerprint"]:
            return False
        old, new = self.last["editor"], data["editor"]
        return all(old.get(key) == new.get(key) for key in (old.keys() | new.keys()) - NAVIGATION)

    def save(self, data, *, automatic=False):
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
            if not automatic or not self._navigation_only(data, edits):
                revision = (
                    dict(self.last, edits=self._edits) if self.last["active"] else self.last
                )
                atomic_write_json(
                    self.history / f"revision-{time.time_ns()}.json", revision
                )
        # A copy of the manifest alone cannot recover a lost montage or marks.
        # Never write a damaged sidecar over the last readable backup.
        atomic_write_json(self.recovery, dict(data, edits=edits) if edits else data)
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
