"""Correcciones editoriales por palabra, independientes de Whisper, MMS y del audio."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from pathlib import Path

from editorial_io import atomic_write_json, digest_json, read_json
from editorial_master import _overlap_groups, excluded_words

REJECT = "!false-positive"
UNKNOWN = "?unknown"
SCHEMA = "voice-review/1"


def editable(track):
    return (
        track.get("focus")
        or track.get("diarization")
        or any(w.get("speaker_id") for w in track.get("words", []))
    )


def voice_name(name):
    name = " ".join(name.split())
    if not 1 <= len(name) <= 60:
        raise ValueError("Escribe un nombre de 1 a 60 caracteres.")
    return "@" + name


def risk(word):
    if word.get("speaker_assignment") == "manual":
        return False
    return (
        word.get("speaker_assignment") in {"nearest", "unknown"} or (word.get("bleed_risk") or 0) >= 0.55
    )


class Lane:
    """Índice de tramos por pista física. El color sigue a la persona asignada."""

    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda r: r["t_ini"])
        self.starts = [r["t_ini"] for r in self.rows]
        self.ends = []
        end = 0
        for row in self.rows:
            end = max(end, row["t_fin"])
            self.ends.append(end)

    def visible(self, a, b):
        return self.rows[bisect_right(self.ends, a) : bisect_left(self.starts, b)]

    def at(self, time):
        return next(
            (r for r in reversed(self.visible(time, time + 1e-6)) if r["t_ini"] <= time < r["t_fin"]),
            None,
        )


class Review:
    def __init__(self, root, master):
        self.base = master
        self.path = Path(root) / "views" / "voice-review.json"
        self.tids = [tid for tid, track in master["tracks"].items() if editable(track)]
        excluded = excluded_words(master) if self.tids else set()
        self.words = {
            w["word_id"]: w
            for tid in self.tids
            for w in master["tracks"][tid]["words"]
            if w["word_id"] not in excluded and w["text"].strip()
        }
        # No depende de la ruta, del plan de bloques ni de las señales opcionales.
        self.key = digest_json(
            [
                master["media"].get("fingerprint"),
                master["media"]["duration"],
                [
                    (wid, w.get("speaker_id"), w["text"], w["t_ini"], w["t_fin"])
                    for wid, w in sorted(self.words.items())
                ],
            ]
        )
        self.names = {sid: v["label"] for sid, v in master.get("speakers", {}).items()}
        for tid in self.tids:
            track = master["tracks"][tid]
            if track.get("focus"):
                self.names.setdefault(tid + "-MIC", track["label"])
            for word in track["words"]:
                if word.get("speaker_id"):
                    self.names.setdefault(word["speaker_id"], word["speaker_id"])
        self.error = None
        try:
            edits = self._read().get(self.key, {})
            self._validate(edits)
        except (OSError, ValueError, TypeError) as error:
            self.error = f"No se pudieron cargar las correcciones de voz. {error}"
            edits = {}
        self._apply(edits)

    def _read(self):
        if not self.path.exists():
            return {}
        doc = read_json(self.path)
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != SCHEMA
            or not isinstance(doc.get("sources"), dict)
        ):
            raise ValueError("El archivo de correcciones de voz no es válido.")
        return doc["sources"]

    def _validate(self, edits):
        if not isinstance(edits, dict):
            raise TypeError("Se esperaba un mapa de correcciones.")
        for wid, target in edits.items():
            if wid not in self.words or not isinstance(target, str):
                raise ValueError("La corrección no pertenece a esta transcripción.")
            if (
                target not in self.names
                and target not in (UNKNOWN, REJECT)
                and not (target.startswith("@") and voice_name(target[1:]) == target)
            ):
                raise ValueError("Identificador de voz desconocido.")

    def save(self, edits):
        self._validate(edits)
        sources = self._read()
        if sources.get(self.key, {}) != self.edits:
            raise ValueError("Otra ventana modificó las voces. Vuelve a abrir el proyecto.")
        if edits:
            sources[self.key] = edits
        else:
            sources.pop(self.key, None)
        atomic_write_json(self.path, {"schema": SCHEMA, "sources": sources})
        self._apply(edits.copy())

    def change_name(self, speaker, name):
        if speaker not in self.names:
            raise ValueError("Selecciona una voz identificada.")
        return self.changed(
            [
                wid
                for wid, w in self.words.items()
                if wid not in self.edits and w.get("speaker_id") == speaker
            ],
            voice_name(name),
        )

    def changed(self, ids, target):
        edits = self.edits.copy()
        for wid in ids:
            if target is None:
                edits.pop(wid, None)
            else:
                edits[wid] = target
        self._validate(edits)
        return edits

    def _apply(self, edits):
        self.edits = edits
        self.labels = {**self.names, UNKNOWN: "Sin identificar", REJECT: "Falso positivo"}
        self.labels.update({v: v[1:] for v in edits.values() if v.startswith("@")})
        rows = {tid: [] for tid in self.tids}
        self.lanes = {}
        self.master = self.base
        if not self.tids:
            return
        turns = []
        for u in self.base["conversation"]["utterances"]:
            tid = u["track_id"]
            if tid not in rows or u.get("duplicate_secondary"):
                turns.append(u)
                continue
            groups = []
            for wid in u.get("word_ids", []):
                w = self.words.get(wid)
                if not w:
                    continue
                who = edits.get(wid, w.get("speaker_id") or UNKNOWN)
                changed = wid in edits
                if (
                    not groups
                    or groups[-1]["voice"] != who
                    or groups[-1]["edited"] != changed
                    or w["t_ini"] - groups[-1]["t_fin"] > 0.75
                ):
                    groups.append(
                        {
                            "voice": who,
                            "edited": changed,
                            "word_ids": [],
                            "t_ini": w["t_ini"],
                            "t_fin": w["t_fin"],
                            "risk": False,
                        }
                    )
                part = groups[-1]
                part["word_ids"].append(wid)
                part["t_fin"] = max(part["t_fin"], w["t_fin"])
                part["risk"] |= not changed and risk(w)
            altered = any(part["edited"] for part in groups)
            if not altered:
                turns.append(u)
            for i, part in enumerate(groups):
                who = part["voice"]
                part["text"] = " ".join(self.words[wid]["text"].strip() for wid in part["word_ids"])
                rows[tid].append(part)
                if altered and who != REJECT:
                    uid = u["utterance_id"] if not i else f"{u['utterance_id']}-r{i}"
                    turns.append(
                        {
                            **u,
                            "utterance_id": uid,
                            "speaker_id": self.speaker_id(who),
                            "unidentified": who == UNKNOWN,
                            "t_ini": part["t_ini"],
                            "t_fin": part["t_fin"],
                            "word_ids": part["word_ids"],
                            "text": part["text"],
                        }
                    )
        self.lanes = {tid: Lane(items) for tid, items in rows.items() if items}
        if edits:
            self.master = self._projection(turns)

    @staticmethod
    def speaker_id(target):
        if target == UNKNOWN:
            return None
        return "manual-" + digest_json(target)[:16] if target.startswith("@") else target

    def _projection(self, turns):
        # El master original mantiene su identidad para las capas, los planes y Reanudar.
        speakers = self.base.get("speakers", {}).copy()
        turns = sorted((u.copy() for u in turns), key=lambda u: (u["t_ini"], u["track_id"], u["t_fin"]))
        by_track = {tid: [] for tid in self.base["tracks"]}
        for u in turns:
            u.pop("overlap_group", None)
            by_track[u["track_id"]].append(u)
        tracks = {}
        for tid, track in self.base["tracks"].items():
            words = []
            for w in track["words"]:
                choice = self.edits.get(w["word_id"])
                if choice == REJECT:
                    continue
                if choice:
                    sid = self.speaker_id(choice)
                    w = {**w, "speaker_id": sid, "speaker_assignment": "manual"}
                    if sid:
                        speakers.setdefault(
                            sid, {"speaker_id": sid, "label": self.labels[choice], "track_id": tid}
                        )
                words.append(w)
            tracks[tid] = {**track, "words": words, "utterances": by_track[tid]}
        conversation = {
            **self.base["conversation"],
            "utterances": turns,
            "clean_utterance_ids": [
                u["utterance_id"] for u in turns if not u.get("duplicate_secondary")
            ],
            "overlap_groups": _overlap_groups(turns),
        }
        return {**self.base, "speakers": speakers, "tracks": tracks, "conversation": conversation}


def reviewed_master(root, master):
    if (Path(root) / "views" / "voice-review.json").exists():
        review = Review(root, master)
        if review.error:
            raise ValueError(review.error)
        return review.master
    return master
