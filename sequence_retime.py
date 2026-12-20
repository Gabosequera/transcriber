"""Reproject local speech events while keeping human edits on the sequence clock."""

from __future__ import annotations

import copy
from pathlib import Path

import editorial_chunks
import editorial_layers
import editorial_master
import editorial_montaje
import editorial_trims
import marcas
import media_sequence as seq
from editorial_io import atomic_write_json
from editorial_trims import identity, same_identity


def reproject(master, old, new, digest):
    if not same_identity(master["media"]["fingerprint"], old["sequence_fp"]):
        raise ValueError("La transcripción no coincide con esta secuencia.")
    if master.get("derivation"):
        raise ValueError("No se puede cambiar el reloj de una exportación derivada.")
    data = copy.deepcopy(master)
    duration = round(new["duracion"], 3)
    rows = [row for row in seq.tracks(new) if row["kind"] == "audio"]
    speech = []
    for track in data["tracks"].values():
        index = track["stream_index"]
        before, after = old["pistas"][index], new["pistas"][index]
        if before["source_index"] != after["source_index"] or not same_identity(
            before["source_fp"], after["source_fp"]
        ):
            raise ValueError("Cambió el audio original. Vuelve a importar el medio.")
        start, scale = seq.timing(before)
        offset, rate = seq.timing(after)

        def mapped(t, start=start, offset=offset, ratio=rate / scale):
            return min(duration, max(0.0, round(offset + (t - start) * ratio, 6)))

        track.update(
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
        editorial_master.write_package(root, master)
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
        doc = dict(montage, media=identity(fp), duration_source=length)
        editorial_montaje.save_document(root / "views/montaje.json", copy.deepcopy(doc))
    if plan:
        updated = copy.deepcopy(plan)
        updated["source_master_digest"] = target.source_digest
        updated["chunks"][-1]["t_fin"] = length
        normalized = editorial_chunks.validate_plan(updated, master)
        atomic_write_json(root / "views/chunks.json", normalized)
        editorial_chunks.materialize(root, master, normalized)
    state.update(marks=[], layers=[], trims=None, reused=state["processed"])
