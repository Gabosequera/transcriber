"""Correcciones editoriales por palabra, independientes de Whisper, MMS y del audio."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from itertools import groupby
from pathlib import Path

from editorial_io import atomic_write_json, digest_json, explain, make_folder, read_json
from editorial_master import _overlap_groups, excluded_words

REJECT = "!false-positive"
UNKNOWN = "?unknown"
SCHEMA = "voice-review/1"
FILE = "voice-review.json"
NEAR = 0.5  # s. Lo que puede moverse una palabra entre dos transcripciones del mismo audio.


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
        self.path = Path(root) / "views" / FILE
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
        self.error, self.lost = None, []
        try:
            edits = self._read().get(self.key, {})
            self._validate(edits)
        except (OSError, ValueError, TypeError) as error:
            known = type(error) is ValueError or isinstance(error, OSError)
            why = explain(error) if known else "El archivo está dañado."
            self.error = f"No se pudieron cargar las correcciones de voz. {why}"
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
        lost = doc.get("lost")
        self.lost = lost.get(self.key, []) if isinstance(lost, dict) else []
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
        make_folder(self.path.parent)  # Sin la carpeta del proyecto, el motivo es ese y no otra ventana.
        sources = self._read()
        if sources.get(self.key, {}) != self.edits:
            raise ValueError("Otra ventana modificó las voces. Vuelve a abrir el proyecto.")
        if edits:
            sources[self.key] = edits
        else:
            sources.pop(self.key, None)
        lost = {"lost": {self.key: self.lost}} if self.lost else {}
        atomic_write_json(self.path, {"schema": SCHEMA, "sources": sources, **lost})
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

    def row_at(self, tid, t, end=None):
        """Lo que falta por corregir de `t` a `end` o, si no queda nada, el tramo que hay ahí. None si ya no hay texto."""
        def away(row):
            return max(row["t_ini"] - t, t - row["t_fin"], 0)

        rows = self.lanes[tid].rows if tid in self.lanes else []
        here = next((r for r in rows if not r["edited"] and r["t_fin"] > t and r["t_ini"] < (end or t)), None)
        return here or min((r for r in rows if away(r) <= NEAR), key=away, default=None)

    def unsolved(self):
        """(corrección, pista, tramo) de las que no pasaron a esta transcripción y nadie ha vuelto a poner."""
        tracks = {track["label"]: tid for tid, track in self.base["tracks"].items()}
        found = [(row, tracks.get(row["track"])) for row in self.lost]
        found = [(row, tid, self.row_at(tid, row["t"], row.get("t_fin"))) for row, tid in found]
        return [(row, tid, here) for row, tid, here in found if not here or not here["edited"]]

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


def _plain(text):
    return "".join(c for c in text.casefold() if c.isalnum())


def _clocks(rows):
    """(archivo, pista, inicio, velocidad) de cada pista de audio de una secuencia."""
    return [(r["path"], r["stream"], r.get("offset", 0.0), r.get("scale", 1.0)) for r in rows if r["kind"] == "audio"]


def _spoken(review, clocks):
    """{(archivo, pista): [(inicio, fin, texto, palabra)]} en segundos del archivo, que no cambian al mover la pista."""
    found = {}
    for tid in review.tids:
        track = review.base["tracks"][tid]
        path, stream, offset, scale = clocks[track["stream_index"]]
        found[path, stream] = sorted(
            (((w["t_ini"] - offset) / scale, (w["t_fin"] - offset) / scale, _plain(w["text"]), w)
             for w in track["words"] if w["word_id"] in review.words), key=lambda r: r[:2])
    return found


def carry(old, new, before, after):
    """Lleva las correcciones de `old` a las mismas palabras de la misma pista en otra transcripción.

    Una frase corregida entera sigue siéndolo si se repite más de la mitad, y una voz renombrada
    entera conserva su nombre. Devuelve las correcciones y las frases que ya no se reconocen."""
    spoken, votes, tracks = _spoken(new, after), {}, []
    for source, rows in _spoken(old, before).items():
        others = spoken.get(source, [])
        starts, used, twins = [r[0] for r in others], set(), []
        for start, _, text, word in rows:
            near = range(bisect_left(starts, start - NEAR), bisect_right(starts, start + NEAR))
            twin = min((i for i in near if others[i][2] == text and i not in used),
                       key=lambda i: abs(starts[i] - start), default=None)
            twins.append(twin)
            if twin is not None:
                used.add(twin)
                votes.setdefault(word.get("speaker_id"), Counter())[others[twin][3].get("speaker_id")] += 1
        tracks.append((source, rows, others, starts, used, twins))

    def voice(target):
        """La diarización puede numerar de otra forma las mismas voces."""
        if target in (UNKNOWN, REJECT) or target.startswith("@"):
            return target
        found = votes.get(target)
        name, count = found.most_common(1)[0] if found else (None, 0)
        return name if name in new.names and count >= 0.8 * found.total() else None

    edits, runs, whole = {}, {}, {}
    chosen = {}
    for wid, word in old.words.items():
        chosen.setdefault(word.get("speaker_id"), Counter())[old.edits.get(wid)] += 1
    for sid, targets in chosen.items():
        target, count = targets.most_common(1)[0]
        if sid and None not in targets and target.startswith("@") and count > 0.5 * targets.total() and voice(sid):
            whole[sid] = target
            edits.update({wid: target for wid, w in new.words.items() if w.get("speaker_id") == voice(sid)})

    transcribed = {after[t["stream_index"]][:2] for t in new.base["tracks"].values()}
    lost = []
    for source, rows, others, starts, used, twins in tracks:
        if source not in transcribed:
            continue  # Se quitó esa pista, y con ella sus correcciones.
        label = next(t["label"] for t in old.base["tracks"].values() if before[t["stream_index"]][:2] == source)
        for given, run in groupby(range(len(rows)), key=lambda i: old.edits.get(rows[i][3]["word_id"])):
            if given is None:
                continue
            run = list(run)
            same = {twins[i] for i in run} - {None}
            span = range(bisect_left(starts, rows[run[0]][0]), bisect_left(starts, rows[run[-1]][1]))
            free = {i for i in span if i not in used}
            target, repeated = voice(given), 2 * len(same) > len(run)
            if target:
                runs.update({others[i][3]["word_id"]: target for i in same | (free if repeated else set())})
            if (target and repeated or given == REJECT and not free
                    or all(whole.get(rows[i][3].get("speaker_id")) == given for i in run)):
                continue
            missing = [rows[i][3] for i in run if not target or twins[i] is None]
            lost.append({"track": label, "t": missing[0]["t_ini"], "t_fin": missing[-1]["t_fin"],
                         "voice": old.labels[given], "text": " ".join(w["text"].strip() for w in missing)})
    return {**edits, **runs}, sorted(lost, key=lambda r: r["t"])


def _relocated(lost, old, new, before, after):
    """Las correcciones pendientes, con el nombre y el sitio que tiene ahora su pista. Sin su pista no hay qué corregir."""
    sources = {track["label"]: before[track["stream_index"]] for track in old.base["tracks"].values()}
    places = {after[track["stream_index"]][:2]: (track["label"], *after[track["stream_index"]][2:])
              for track in new.base["tracks"].values()}
    moved = []
    for row in lost:
        path, stream, offset, scale = sources.get(row["track"], (None,) * 4)
        if (path, stream) in places:
            label, start, rate = places[path, stream]
            moved.append({**row, "track": label, **{
                k: round(start + (row[k] - offset) / scale * rate, 3) for k in ("t", "t_fin") if k in row}})
    return sorted(moved, key=lambda r: r["t"])


def follow(root, master_path, master, info):
    """Antes de publicar otra transcripción, le pasa las correcciones de la anterior. Devuelve qué contar."""
    root, master_path = Path(root), Path(master_path)
    path = root / "views" / FILE
    if not path.is_file():
        return []
    try:
        after = before = [(p.get("source_path", info["path"]), p.get("source_index", p["idx"]), p.get("offset", 0.0),
                           p.get("scale", 1.0)) for p in info["pistas"]]
        session = read_json(path).get("from")
        if session and not master_path.is_file():  # Al quitar una voz, la transcripción se queda en la versión anterior.
            folder = root.parent.parent / Path(session).name
            before = _clocks(read_json(folder / "Secuencia.tseq")["tracks"])
            root, master_path = folder / "editorial", next((folder / "editorial").glob("*.editorial.master.json"))
        if not master_path.is_file():
            return []
        old, new = Review(root, read_json(master_path)), Review(path.parent.parent, master)
        if old.error or new.error:
            raise ValueError(old.error or new.error)
        waiting = [row for row, _, _ in old.unsolved()]  # Las que ya se habían pedido y nadie ha repetido.
        if old.key == new.key or not (old.edits or waiting):
            return []
        edits, lost = carry(old, new, before, after)
        lost = _relocated([*waiting, *lost], old, new, before, after)
        edits = {**new.edits, **edits}
        new._validate(edits)
        doc = read_json(path)
        atomic_write_json(path, {"schema": SCHEMA, "sources": {**doc["sources"], new.key: edits},
                                 "lost": {new.key: lost}})
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration) as error:
        return [f"⚠ Las correcciones de voz no pasan a esta transcripción. {explain(error)}"]
    messages = [f"Correcciones de voz conservadas · {len(edits)} palabra{'s' if len(edits) != 1 else ''}"] if edits else []
    if lost:
        messages.append(f"⚠ {lost_text(lost)}")
    return messages


def lost_text(lost):
    """Qué correcciones hay que volver a poner."""
    from editorial_layers import clock

    rows = [f"{r['track']} {clock(r['t'])} «{r['text'][:40]}» → {r['voice']}" for r in lost[:5]]
    more = f" y {len(lost) - 5} más" if len(lost) > 5 else ""
    return ("Hay correcciones de voz que ya no coinciden con la transcripción nueva. Revísalas: "
            + "; ".join(rows) + more + ".")


def reviewed_master(root, master):
    if (Path(root) / "views" / FILE).exists():
        review = Review(root, master)
        if review.error:
            raise ValueError(review.error)
        return review.master
    return master
