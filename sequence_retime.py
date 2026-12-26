"""Reproject local speech events while keeping human edits on the sequence clock."""

from __future__ import annotations

import copy
from pathlib import Path

import codex_podcast
import draft_edits
import editorial_angles
import editorial_chunks
import editorial_layers
import editorial_master
import editorial_montaje
import editorial_shorts
import editorial_trims
import marcas
import media_sequence as seq
from editorial_io import atomic_write_json
from editorial_trims import identity, same_identity


def _audio_key(track):
    return track.get("source_path"), track["source_index"]


def carries_speech(master, old, new):
    available = {_audio_key(track) for track in new["pistas"]}
    return all(
        _audio_key(old["pistas"][t["stream_index"]]) in available
        for t in master["tracks"].values()
    )


def transcribed(master, info):
    """Files that hold the transcribed voices."""
    return {info["pistas"][t["stream_index"]].get("source_path") for t in master["tracks"].values()} - {None}


def speech_moved(master, old, new):
    clocks = {_audio_key(track): seq.timing(track) for track in new["pistas"]}
    rows = [old["pistas"][t["stream_index"]] for t in master["tracks"].values()]
    return any(clocks[_audio_key(row)] != seq.timing(row) for row in rows)


def _files(camera):
    return [part["path"] for part in camera.get("parts", [camera])]


def remap_angles(montage, old, new):
    """An explicit angle follows its file, even after reordering the camera list."""
    document = copy.deepcopy(montage)
    cameras = {path: index for index, row in enumerate(new.get("videos", [])) for path in _files(row)}
    for clip in document["clips"]:
        index = clip.get("camera")
        if index is None:
            continue
        path = next((p for p in _files(old["videos"][index]) if p in cameras), None)
        if path is None:
            raise ValueError(
                "Hay clips que usan esta cámara. Elige otra cámara para ellos antes de quitarla."
            )
        clip["camera"] = cameras[path]
    return document


def remap_shorts(document, old, new):
    """The shorts keep their times. Only the cameras chosen by hand may have another number."""
    document = copy.deepcopy(document)
    cameras = {path: index for index, row in enumerate(new.get("videos", [])) for path in _files(row)}
    for segment in (s for short in document["shorts"] for s in short["segments"] if s.get("camera") is not None):
        before = old["videos"][segment["camera"]] if segment["camera"] < len(old.get("videos", [])) else {"path": None}
        camera = next((cameras[p] for p in _files(before) if p in cameras), None)
        if camera is None:
            del segment["camera"]  # That camera is gone, so the director chooses again.
        else:
            segment["camera"] = camera
    document.update(media=identity(new["sequence_fp"]), duration=round(new["duracion"], 3))
    return document


def _carry(state, name, copy_file):
    """A damaged file must not lose the import. The previous session keeps it as it is."""
    try:
        copy_file()
    except (ValueError, OSError, KeyError, TypeError, IndexError):
        state.setdefault("lost", []).append(name)


def carry_draft_edits(source, target, speech, spoken):
    """The settings point at words, so they are worth the same while the words do not change."""
    if source.is_file() and speech == spoken:
        document = draft_edits.load(source, speech)
        if document["edits"]:
            draft_edits.save(target, document)


def carry_shorts(source, target, old, new):
    document = editorial_shorts.load(source)
    if document:
        editorial_shorts.save(target, remap_shorts(document, old, new))


def reproject(master, old, new, digest):
    if not same_identity(master["media"]["fingerprint"], old["sequence_fp"]):
        raise ValueError("La transcripción no coincide con esta secuencia.")
    if master.get("derivation"):
        raise ValueError("No se puede cambiar el reloj de una exportación derivada.")
    data = copy.deepcopy(master)
    duration = round(new["duracion"], 3)
    rows = [row for row in seq.tracks(new) if row["kind"] == "audio"]
    speech = []
    indices = {_audio_key(t): i for i, t in enumerate(new["pistas"])}
    for track in data["tracks"].values():
        before = old["pistas"][track["stream_index"]]
        index = indices.get(_audio_key(before))
        if index is None:
            raise ValueError("Falta una pista transcrita.")
        after = new["pistas"][index]
        if before["source_index"] != after["source_index"] or not same_identity(
            before["source_fp"], after["source_fp"]
        ):
            raise ValueError("Cambió el audio original. Vuelve a importar el medio.")
        start, scale = seq.timing(before)
        offset, rate = seq.timing(after)

        def mapped(t, start=start, offset=offset, ratio=rate / scale):
            return min(duration, max(0.0, round(offset + (t - start) * ratio, 6)))

        track.update(
            stream_index=index,
            offset=after["delta"],
            sample=rows[index].get("sample"),
            protected=rows[index].get("protected", []),
        )
        for collection in ("words", "utterances", "laughter", "arousal", "emotions"):
            for event in track.get(collection, []):
                for key in ("t_ini", "t_fin", "start", "end", "t_peak", "peak_time"):
                    if key in event and event[key] is not None:
                        event[key] = mapped(event[key])
                event.pop("overlap_group", None)
        for key in ("turns", "exclusive_turns"):
            for turn in (track.get("diarization") or {}).get(key, []):
                turn.update(start=mapped(turn["start"]), end=mapped(turn["end"]))
        speech.extend(track["utterances"])
    speech.sort(key=lambda u: (u["t_ini"], u["track_id"], u["t_fin"]))
    data["conversation"].update(
        utterances=speech,
        clean_utterance_ids=[
            u["utterance_id"] for u in speech if not u.get("duplicate_secondary")
        ],
        overlap_groups=editorial_master._overlap_groups(speech),
    )
    data["media"].update(
        path=new["path"], duration=duration, fingerprint=new["sequence_fp"]
    )
    data["project"]["name"] = "Secuencia"
    data["chunks"] = []
    data["retimed_from"] = digest
    data["chat_origin"] = master.get("chat_origin", digest)
    return data


def publish_edits(old, new, state, store, plan, montage):
    """Write the new session before activating it. A rejected edit leaves the old one intact."""
    path = Path(new["path"])
    root = path.parent / "editorial"
    fp = new["sequence_fp"]
    length = round(new["duracion"], 3)
    master = editorial_layers.media_context(new, fp)
    if state["processed"]:
        master = reproject(store.master, old, new, store.source_digest)
        state["speech_moved"] = speech_moved(store.master, old, new)
        editorial_master.write_package(root, master)
        if state.get("drafts") and not state["speech_moved"]:
            codex_podcast.carry(store.root, root, *state["drafts"])
            _carry(state, "ajustes del borrador", lambda: carry_draft_edits(
                store.root / "views" / draft_edits.FILE, root / "views" / draft_edits.FILE,
                codex_podcast.speech(store.master), codex_podcast.speech(master)))
        if (store.root / "views/voice-review.json").is_file():
            from voice_review import Review
            previous = Review(store.root, store.master)
            if previous.error:
                raise ValueError(previous.error)
            if previous.edits:
                Review(root, master).save(previous.edits)
    if state["marks"]:
        marcas.Registro(path, fp, length, local=True).reemplazar(state["marks"])
    target = editorial_layers.LayerStore(root, master)
    for layer in store.layers.values() if store else []:
        target.save(
            {
                **layer,
                "media_fingerprint": identity(fp),
                "source_master_digest": target.source_digest,
            }
        )
    if state["order"]:
        editorial_layers.save_lane_order(root, state["order"])
    if state["trims"]:
        trims = dict(state["trims"], media=identity(fp), duration=length)
        editorial_trims.save_document(root / "views/trims.json", trims)
    if montage:
        doc = remap_angles(montage, old, new)
        doc.update(media=identity(fp), duration_source=length)
        editorial_montaje.save_document(root / "views/montaje.json", doc)
    try:
        angles = editorial_angles.load_document(store.root / "views" / editorial_angles.FILE) if store else None
    except (ValueError, OSError):
        angles, state["angles_lost"] = None, True  # The previous session keeps the file as it is.
    if store:
        _carry(state, "shorts", lambda: carry_shorts(
            store.root / "views" / editorial_shorts.FILE, root / "views" / editorial_shorts.FILE, old, new))
    if angles:
        angles = editorial_angles.remap(angles, old, new)
        if angles.get("transcript") == store.source_digest:
            angles["transcript"] = target.source_digest
        editorial_angles.save_document(root / "views" / editorial_angles.FILE, angles)
    if plan:
        updated = copy.deepcopy(plan)
        updated["source_master_digest"] = target.source_digest
        updated["chunks"][-1]["t_fin"] = length
        normalized = editorial_chunks.validate_plan(updated, master)
        atomic_write_json(root / "views/chunks.json", normalized)
        editorial_chunks.materialize(root, master, normalized)
    state.update(marks=[], layers=[], trims=None, reused=state["processed"])
