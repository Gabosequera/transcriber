"""Reproject local speech events while keeping human edits on the sequence clock."""

from __future__ import annotations

import copy
import math
from pathlib import Path

import codex_drafts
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
from editorial_io import atomic_write_json, read_json
from editorial_trims import identity, same_identity

EDGES = ("t", "t_ini", "t_fin", "source_ini", "source_fin")  # How marks, zones, cuts, clips and shots name a time.
EARLY = 0.04  # s. Less than this before the episode holds no word, and is not worth moving everything.
DRAFTED = ("document", "intervals", "regions", "unread", "edits", "pauses", "changes", "pause_changes", "issues",
           "problems", "goals", "applied")  # What a draft says with times. Its answers point at words.


def tell(seconds):
    return f"{seconds:.1f} s".replace(".", ",")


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


def speech_moved(master, old, new, lead=0.0):
    """Whether a voice changed its place, apart from the whole episode starting `lead` seconds later."""
    clocks = {_audio_key(track): seq.timing(track) for track in new["pistas"]}
    rows = [old["pistas"][t["stream_index"]] for t in master["tracks"].values()]
    pairs = [(seq.timing(row), clocks[_audio_key(row)]) for row in rows]
    return any(scale != rate or abs(start + lead - offset) > 1e-6 for (start, scale), (offset, rate) in pairs)


def later(value, seconds, edges=EDGES):
    """A copy of some decisions, these seconds later on the timeline. In them, a list of numbers is a stretch.

    With fewer seconds, what began before the new start begins there."""
    if not seconds:
        return copy.deepcopy(value)

    def moved(t):
        return max(0.0, round(t + seconds, 6))

    if isinstance(value, dict):
        return {k: v if k == "numbers" else moved(v) if k in edges and v is not None else later(v, seconds, edges)
                for k, v in value.items()}  # `numbers` are the cuts that a draft talks about.
    if isinstance(value, (list, tuple)):
        times = all(type(v) in (int, float) for v in value)
        return [moved(v) if times else later(v, seconds, edges) for v in value]
    return value


def stretches(value):
    """The first and last second of each mark, zone, cut or clip of some decisions."""
    if isinstance(value, dict):
        own = [value[k] for k in EDGES if value.get(k) is not None]
        yield from [(min(own), max(own))] if own else []
        value = list(value.values())
    for v in value if isinstance(value, (list, tuple)) else ():
        yield from stretches(v)


def last(value):
    """The last second that some decisions name on the timeline, or zero."""
    return max((b for _, b in stretches(value)), default=0.0)


def _zones(store):
    """The layers of the session. A deleted one still holds its zones, but there is nothing left to remove."""
    return [layer for layer in store.layers.values() if not layer.get("deleted")] if store else []


def placed_end(state, store, montage):
    """Where the last thing that somebody placed on the timeline ends. `shift` has already moved `state`."""
    rest = last([_zones(store), montage])
    return max(last([state.get("marks"), state.get("trims")]), rest and rest + state.get("lead", 0.0))


def stranded(state, store, montage, start):
    """Whether something placed on the timeline would be left with nothing if it began at this second.

    A clip of Montaje cannot even begin before: it would shrink and leave a hole until the next one."""
    placed = [state["marks"], (state["trims"] or {}).get("cuts"), _zones(store), montage]
    return any(b < start or a < b < start + editorial_trims.MIN_CUT_SECONDS for a, b in stretches(placed)) or any(
        clip["source_ini"] < start - 0.001 for clip in (montage or {}).get("clips", ()))


def shift(state, seconds):
    """Every track starts later. What somebody placed on the timeline goes along, here and in `publish_edits`."""
    state.update({name: later(state[name], seconds) for name in ("marks", "layers", "trims", "loop")}, lead=seconds,
                 position=max(0.0, state["position"] + seconds),
                 view=[max(0.0, state["view"][0] + seconds), state["view"][1]])
    if state["loop"] and state["loop"][0] == state["loop"][1]:
        state["loop"] = None  # It was all before the new start.
    if kept := ((state["trims"] or {}).get("pauses") or {}).get("kept"):  # So are those pauses.
        state["trims"]["pauses"]["kept"] = [p for p in kept if p["t_fin"] - p["t_ini"] >= editorial_trims.MIN_CUT_SECONDS]


def bring_forward(state, store, montage, seconds):
    """Without the voice that started earlier, the episode begins this much later. What was cut there no longer exists."""
    if state.get("trims"):
        state["trims"]["cuts"] = [c for c in state["trims"]["cuts"]
                                  if c["t_fin"] - seconds >= editorial_trims.MIN_CUT_SECONDS]
    if stranded(state, store, montage, seconds):
        raise ValueError(f"Sin la voz que empezaba antes, el episodio empieza {tell(seconds)} más tarde. Quita antes las "
                         "marcas y las zonas que hayas puesto en ese rato, y quita o recorta los clips de Montaje que "
                         "empiecen en él.")
    shift(state, -seconds)


def own_length(master, info, lead=0.0):
    """How long the episode was before the microphones still to be transcribed made it longer."""
    doc = info["sequence"]
    waiting = seq.microphones(doc["tracks"]) - transcribed(master, info)
    return round((waiting and doc.get("base_program") or doc.get("program") or info["duracion"]) + lead, 6)


def held_end(old, new, own, lead=0.0, spoken=frozenset()):
    """Without the microphones that are gone, where the episode ends: at its `own` end or with the last microphone left.
    Zero if none of the others ended later.

    If only cameras are `spoken`, their sound is the voice. Next to a transcribed microphone, a camera may record longer."""
    def ends(info):
        voices = seq.microphones(info["sequence"]["tracks"])
        voices = voices if voices & spoken else voices | spoken
        return {p["source_path"]: p["delta"] + p["duracion"] for p in info["pistas"] if p["source_path"] in voices}

    here = ends(new)
    end = max([own, *here.values()])
    return end if any(t + lead >= end + EARLY for path, t in ends(old).items() if path not in here) else 0.0


def end_sooner(state, store, montage, end, seconds):
    """Without the voice that ended later, the episode ends here, these seconds sooner. What was cut after it no longer
    exists."""
    if placed_end({**state, "trims": None}, store, montage) > end + 0.001:
        raise ValueError(f"Sin la voz que acababa después, el episodio acaba {tell(seconds)} antes. Quita antes las marcas "
                         "y las zonas que hayas puesto en ese rato, y quita o recorta los clips de Montaje que lleguen "
                         "a él.")
    trims, end = state.get("trims") or {}, round(end, 3)
    for cuts in (trims.get("cuts"), (trims.get("pauses") or {}).get("kept")):
        if cuts:
            cuts[:] = [{**c, "t_fin": min(c["t_fin"], end)} for c in cuts
                       if min(c["t_fin"], end) - c["t_ini"] >= editorial_trims.MIN_CUT_SECONDS]
    state["sooner"] = seconds


def early(rows, existing):
    """The microphone that has just found its place farthest before the episode. Its first words cannot stay out."""
    before, mics = {seq.key(row): seq.timing(row) for row in existing}, seq.microphones(rows)
    found = [row for row in rows if row["kind"] == "audio" and row.get("voice", True) and row["path"] in mics
             and seq.timing(row)[0] <= -EARLY and before.get(seq.key(row)) != seq.timing(row)]
    return min(found, key=lambda row: seq.timing(row)[0], default=None)


def make_room(rows, first, report, adrift=()):
    """Every track starts later, so that the `first` one fits. Returns how many seconds."""
    # Whole milliseconds, so that the words and the cuts that met still meet.
    seconds = math.ceil(round(-seq.timing(first)[0] * 1000, 3)) / 1000
    waiting = {entry["path"] for entry in report if entry["status"] == "unplaced"}  # Where every import starts.
    waiting |= set(adrift) - {first["path"], *(entry["path"] for entry in report)}  # And those that still wait there.
    for row in rows:
        if row["path"] not in waiting:
            offset, scale = seq.timing(row)
            seq.retime(row, offset + seconds, scale)
    for entry in report:
        if entry.get("role") == "mic" and entry["path"] not in waiting:
            entry["offset"] = round(entry["offset"] + seconds, 6)
    return seconds


def take_room(rows, existing, adrift=(), spoken=()):
    """The opposite: without the microphone that held the start, the next voice takes its place. Returns how many seconds.

    The `adrift` ones still wait where every import starts. A `spoken` file is a voice, even if it is the sound of a camera."""
    def start(tracks):
        voices = seq.microphones(tracks) - set(adrift) | set(spoken)
        return min((seq.timing(row)[0] for row in tracks if row["kind"] == "audio" and row["path"] in voices), default=0.0)

    seconds = math.floor(round(start(rows) * 1000, 3)) / 1000
    if not start(existing) < EARLY <= seconds:
        return 0.0
    for row in rows:
        if row["path"] not in adrift:
            offset, scale = seq.timing(row)
            seq.retime(row, offset - seconds, scale)
    return seconds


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


def remap_shorts(document, old, new, lead=0.0):
    """The shorts keep their times. Only the cameras chosen by hand may have another number."""
    document, end = later(document, lead), round(new["duracion"], 3)
    # What was said before the new start, or after the new end, no longer exists.
    document["shorts"] = [{**short, "segments": kept} for short in document["shorts"] if (kept := [
        {**s, "t_fin": min(s["t_fin"], end)} for s in short["segments"]
        if min(s["t_fin"], end) - s["t_ini"] >= editorial_shorts.MIN_SEGMENT - 1e-6])]
    cameras = {path: index for index, row in enumerate(new.get("videos", [])) for path in _files(row)}
    for segment in (s for short in document["shorts"] for s in short["segments"] if s.get("camera") is not None):
        before = old["videos"][segment["camera"]] if segment["camera"] < len(old.get("videos", [])) else {"path": None}
        camera = next((cameras[p] for p in _files(before) if p in cameras), None)
        if camera is None:
            del segment["camera"]  # That camera is gone, so the director chooses again.
        else:
            segment["camera"] = camera
    document.update(media=identity(new["sequence_fp"]), duration=end)
    return document


def _carry(state, name, copy_file):
    """A damaged file must not lose the import. The previous session keeps it as it is."""
    try:
        copy_file()
    except (ValueError, OSError, KeyError, TypeError, IndexError):
        state.setdefault("lost", []).append(name)


def _reachable(edits):
    """The settings of a draft at its new times. A cut with no length left goes back to its proposal, or stays kept."""
    result = {}
    for key, row in edits.items():
        if {"t_ini", "t_fin"} <= row.keys() and row["t_fin"] - row["t_ini"] < editorial_trims.MIN_CUT_SECONDS - 1e-9:
            row = {k: v for k, v in row.items() if k == "keep"}
        if row:
            result[key] = row
    return result


def carry_draft_edits(source, target, before, after, lead=0.0):
    """The settings name words and seconds of one speech. They only move when all of it starts later.

    With any other change they are copied as they are, and wait until the voices come back to their place."""
    if not source.is_file():
        return
    document = draft_edits.load(source, codex_podcast.speech(before)) if lead else {}
    if draft_edits.own(document):
        away = {k: document.pop(k) for k in ("away",) if k in document}  # Each one on the clock of its own speech.
        document = later(document, lead)
        document["edits"] = _reachable(document["edits"])
        if "others" in document:
            document["others"] = {scope: _reachable(edits) for scope, edits in document["others"].items()}
        draft_edits.save(target, {**document, **away, "speech": codex_podcast.speech(after)})
    else:
        atomic_write_json(target, draft_edits.validate(read_json(source)))


def later_draft(draft, seconds, master, said):
    """The open draft at its new times. It becomes another version, because what an agent answered is never rewritten.

    It remembers which one, for whoever goes back to the times of before, where this one means nothing."""
    origin, draft = draft.get("id"), {k: v for k, v in draft.items() if k not in codex_drafts._RESERVED}
    moved = {k: later(draft[k], seconds, (*EDGES, "start", "end")) for k in DRAFTED if k in draft}
    if "edits" in moved:
        moved["edits"] = _reachable(moved["edits"])
    if span := codex_podcast.reach(draft):
        moved["reach"] = later(span, seconds)
    if moved.get("document"):
        moved["document"].update(media=identity(master["media"]["fingerprint"]), duration=master["media"]["duration"])
    options = draft["turn"]["options"]
    if options.get("region"):
        moved["turn"] = {**draft["turn"], "options": {**options, "region": later(options["region"], seconds)}}
    return {**draft, **moved, "said": said, "moved_from": origin}


def lost_later(lost, old, new):
    """The corrections still to be repeated go along with the nearest word of their track."""
    result = []
    for row in lost:
        words = [pair for tid, track in old["tracks"].items() if track["label"] == row["track"]
                 for pair in zip(track["words"], new["tracks"][tid]["words"])]
        if words:
            a, b = min(words, key=lambda pair: abs(pair[0]["t_ini"] - row["t"]))
            shift = b["t_ini"] - a["t_ini"]
            result.append({**row, **{k: round(row[k] + shift, 3) for k in ("t", "t_fin") if k in row}})
    return result


def carry_voices(source, target, session):
    """Without a transcription, the corrections stay in their session until the next one is ready."""
    if source.is_file():
        document = read_json(source)
        session = session or document.get("from")
        if session:
            atomic_write_json(target, {"schema": document["schema"], "sources": {}, "from": session})


def carry_shorts(source, target, old, new, lead=0.0):
    """Returns how many stay out, whole and in part."""
    document = editorial_shorts.load(source)
    if not document:
        return 0, 0
    moved = remap_shorts(document, old, new, lead)
    editorial_shorts.save(target, moved)
    return _shrunk(*({s["short_id"]: sum(p["t_fin"] - p["t_ini"] for p in s["segments"]) for s in doc["shorts"]}
                     for doc in (document, moved)))


def _shrunk(before, after):
    """How many lose all their seconds, and how many only some of them."""
    return sum(k not in after for k in before), sum(after.get(k, long) < long - 0.002 for k, long in before.items())


def left_out(shorts, shots, unseen=0):
    """What only the previous session keeps, in words. Of each kind, how many whole ones and how many in part.

    The `unseen` corrections are the ones of a camera that is not here any more."""
    def told(whole, part, one, many):
        if whole and part:
            return f"{told(whole, 0, one, many)} y parte de {'otro' if part == 1 else f'otros {part}'}"
        return f"parte de {told(part, 0, one, many)}" if part else f"{whole} {one if whole == 1 else many}" if whole else ""

    shot = "plano corregido", "planos corregidos"
    said = list(filter(None, (told(*shorts, "short", "shorts"), told(*shots, *shot))))
    parts = [f"En el rato que desaparece había {', y '.join(said)}."] if said else []
    if unseen:
        parts.append(f"{told(unseen, 0, *shot)} {'usaba' if unseen == 1 else 'usaban'} una cámara que ya no está.")
    return " ".join([*parts, "Eso solo queda en la versión anterior: Archivo → Recuperar versión."]) if parts else ""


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
    lead = state.get("lead", 0.0)
    master = editorial_layers.media_context(new, fp)
    if state["processed"]:
        master = reproject(store.master, old, new, store.source_digest)
        state["speech_moved"] = speech_moved(store.master, old, new, lead)
        editorial_master.write_package(root, master)
        _carry(state, "ajustes del borrador", lambda: carry_draft_edits(
            store.root / "views" / draft_edits.FILE, root / "views" / draft_edits.FILE,
            store.master, master, 0.0 if state["speech_moved"] else lead))
        if state.get("drafts") and not state["speech_moved"]:
            codex_podcast.carry(store.root, root, *state["drafts"])
            if lead and state.get("draft"):  # `Sources.receive` stores it once this session is the open one.
                said = codex_podcast.speech(master) + "/" + state["said"].rpartition("/")[2]
                _carry(state, "borrador", lambda: state.update(later_draft=later_draft(state["draft"], lead, master, said)))
        if (store.root / "views/voice-review.json").is_file():
            from voice_review import Review
            previous = Review(store.root, store.master)
            if previous.error:
                raise ValueError(previous.error)
            if previous.edits or previous.lost:
                review = Review(root, master)
                review.lost = lost_later(previous.lost, store.master, master)
                review.save(previous.edits)
    elif store:
        _carry(state, "correcciones de voz", lambda: carry_voices(
            store.root / "views/voice-review.json", root / "views/voice-review.json",
            store.root.parent.name if state.get("removed_voice") else None))
    if state["marks"]:
        marcas.Registro(path, fp, length, local=True).reemplazar(state["marks"])
    elif (sidecar := marcas.sidecar_path(old.get("path", ""))).is_file() and marcas._leer(sidecar) is None:
        state.setdefault("lost", []).append("zonas y notas")
    target = editorial_layers.LayerStore(root, master)
    for layer in store.layers.values() if store else []:
        target.save(
            {
                # Of a deleted layer only its name still counts. Its zones may have no place in this episode.
                **later({**layer, "items": []} if layer.get("deleted") else layer, lead),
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
        doc = remap_angles(later(montage, lead), old, new)
        doc.update(media=identity(fp), duration_source=length)
        editorial_montaje.save_document(root / "views/montaje.json", doc)
    try:
        angles = editorial_angles.load_document(store.root / "views" / editorial_angles.FILE) if store else None
    except (ValueError, OSError):
        angles, state["angles_lost"] = None, True  # The previous session keeps the file as it is.
    gone = {"shorts": (0, 0), "shots": (0, 0)}
    if store:
        _carry(state, "shorts", lambda: gone.update(shorts=carry_shorts(
            store.root / "views" / editorial_shorts.FILE, root / "views" / editorial_shorts.FILE, old, new, lead)))
    if angles:
        here = {n for n, found in enumerate(editorial_angles.followed(old, new)) if found}
        before, angles = {n: f for n, f in enumerate(angles["fixes"]) if f["camera"] in here}, later(angles, lead)
        long = {n: min(angles["fixes"][n]["t_fin"], length) - angles["fixes"][n]["t_ini"] for n in before}
        gone["shots"] = _shrunk({n: f["t_fin"] - f["t_ini"] for n, f in before.items()},
                                {n: seconds for n, seconds in long.items() if seconds >= editorial_angles.MIN_FIX})
        gone["unseen"] = len(angles["fixes"]) - len(before)
        angles = editorial_angles.remap(angles, old, new)
        if angles.get("transcript") == store.source_digest:
            angles["transcript"] = target.source_digest
        editorial_angles.save_document(root / "views" / editorial_angles.FILE, angles)
    if plan:
        updated = copy.deepcopy(plan)
        updated.update(source_master_digest=target.source_digest,
                       chunks=[c for c in later(plan["chunks"], lead) if c["t_ini"] < length])
        updated["chunks"][0]["t_ini"] = 0.0
        updated["chunks"][-1]["t_fin"] = length

        def carry_plan():
            normalized = editorial_chunks.validate_plan(updated, master)
            atomic_write_json(root / "views/chunks.json", normalized)
            editorial_chunks.materialize(root, master, normalized)

        # The first or the last block may no longer fit in its maximum. That is no reason to leave a voice out.
        _carry(state, "bloques", carry_plan) if lead or length > plan["chunks"][-1]["t_fin"] else carry_plan()
    if said := left_out(**gone):
        state["gone"] = said
    state.update(marks=[], layers=[], trims=None, reused=state["processed"])
