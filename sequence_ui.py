"""Source bin, additive imports and camera selection for the automatic workspace."""

from __future__ import annotations

import copy
import math
import tempfile
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import editorial_layers
import editorial_trims
import media_sequence as seq
import medios
import toolbar_ui
from angles_control import color
from angles_lane import shade
from cameras_ui import Cameras
from editorial_io import atomic_write_json, explain

AUDIO = " ".join("*" + suffix for suffix in seq.SOUND)
VIDEO = " ".join("*" + suffix for suffix in seq.PICTURE)


def _count(n, one, many):
    return f"{n} {one if n == 1 else many}"


class Sources:
    def __init__(self, w):
        self.w = w
        self.pending = None
        self.dialog = None
        self.loading = False
        self.queue = []
        self.empty = []
        self.on_ready = None  # Called with the state of the operation once the media are on screen.
        self.cameras = Cameras(self)

    def pick(self, kind=None, *, replace=False, cameras=False):
        if not self.w.projects.ready():
            return
        title = {
            None: "Importar medios",
            "audio": "Añadir pistas de audio",
            "video": "Añadir pistas de video",
        }[kind]
        if replace:
            title = "Abrir otra secuencia o grabación"
        elif cameras:
            title = "Añadir cámaras a este episodio"
        pattern = VIDEO if kind == "video" else AUDIO + " " + VIDEO
        if not kind and (replace or not self.w.info):
            pattern += " *.tseq"
        files = filedialog.askopenfilenames(
            parent=self.dialog or self.w.f.winfo_toplevel(),
            title=title,
            filetypes=[("Medios", pattern), ("Todos", "*")],
        )
        if files:
            self.add(files, kind, replace=replace, operation="cameras" if cameras else None)

    def pick_audio(self):
        self.pick("audio")

    def add_pictures(self):
        """The video buttons sync on their own once there is an episode to match."""
        if self.cameras.available:
            self.cameras.pick()
        else:
            self.pick("video")

    def open_legacy(self):
        if not self.w.projects.ready():
            return
        path = filedialog.askopenfilename(
            parent=self.w.f.winfo_toplevel(), title="Abrir medio de un proyecto anterior",
            filetypes=[("Medios", AUDIO + " " + VIDEO + " *.tseq"), ("Todos", "*")],
        )
        if path:
            self.add([path], replace=True, legacy=True)

    def import_episode(self, files=()):
        """Bring a whole recording at once. Microphones set the clock, cameras follow and strangers stay out.

        Without files it syncs what is already on the timeline. Once the episode is transcribed, only the voices
        without a place, or everything but the transcribed voices if nothing was ever synced: a camera that cannot be
        compared stays out, as in any other import. True if the work has started: `on_ready` receives the result, and an
        error leaves the session as it was."""
        w = self.w
        files = list(files)
        if self.cameras.available:
            known = {row["path"] for row in seq.tracks(w.info)}
            files = [f for f in files if str(Path(f).resolve()) not in known]
            if files:
                self.add(files, operation="cameras")
                return self.loading
            rows = self.snapshot()
            loose = self.loose()
            lost = () if loose else self.unplaced(rows)
            if not loose and not lost:
                w.editor.status("Este episodio ya está transcrito y sincronizado.")
                return False
            if any(row.get("locked") for row in rows if loose or row["path"] in lost):
                w.editor.status("Desbloquea las pistas que faltan por colocar.")
                return False
            self.add([], rows=rows, operation="sync", only=lost, whole=loose)
            return self.loading
        if not files and not w.info:
            w.editor.status("Elige los micros y las cámaras del episodio.")
            return False
        if w.info and any(row.get("locked") for row in seq.tracks(w.info)):
            w.editor.status("Desbloquea las pistas antes de sincronizar el conjunto.")
            return False
        # The empty project stays open, so that a second attempt does not ask for the folder again.
        if not w.info and not w.projects.current and not w.projects.new():
            return False
        self.add(files, operation="episode")
        return self.loading

    def loose(self):
        """Several files, all where every import starts: nobody has synced them or moved any of them."""
        rows = seq.tracks(self.w.info)
        return (len({row["path"] for row in rows}) > 1 and "program" not in self.w.info.get("sequence", {})
                and all(seq.timing(row) == (0, 1) for row in rows))

    def unplaced(self, rows):
        """Files of the voices added to a transcribed episode that are still where every import starts."""
        import sequence_retime

        spoken = sequence_retime.transcribed(self.w.layers.store.master, self.w.info)
        return {r["path"] for r in rows if spoken and r["kind"] == "audio" and r.get("voice", True)
                and r["path"] not in spoken and seq.timing(r) == (0, 1)}

    def snapshot(self):
        w = self.w
        rows = seq.tracks(w.info)
        audio = (row for row in rows if row["kind"] == "audio")
        for r, t, ctl in zip(audio, w.track_widgets, w.editor._pista_ui):
            r.update(
                label=t["label"].get().strip() or r["label"],
                voice=bool(t["selected"].get()),
                mute=ctl["_mute"],
                solo=ctl["_solo"],
                **copy.deepcopy(w.mics.options(t["idx"])),
            )
        return rows

    def light(self, rows):
        """These tracks only change their clocks and nothing hangs from them, so the open session is still good."""
        w, store = self.w, self.w.layers.store
        return bool(w.projects.current and store and [*map(seq.key, rows)] == [*map(seq.key, seq.tracks(w.info))]
                    and not (w.result or store.layers or w.editor.reg and w.editor.reg.marcas or w.trims or w.montage.doc
                             or w._master_path() or (store.root / "tracks").exists() or w.layers.lane_order))

    def add(self, files, kind=None, *, replace=False, rows=None, operation=None, legacy=False, program=None, only=(),
            whole=False, lead=0.0):
        if self.loading:
            self.queue.append((files, kind, replace, operation))
            return
        w = self.w
        if files and kind != "video" and not (operation or replace or rows or legacy) and self.cameras.available:
            # What is new looks for its place in a transcribed episode. Only the menu for pictures leaves it by hand.
            known = {row["path"] for row in seq.tracks(w.info)}
            if any(str(Path(f).resolve()) not in known for f in files):
                operation = "cameras"
        episode = operation == "episode"
        if not files and not rows and not episode:
            return
        if not w.projects.ready() or not w.projects.flush():
            return
        self.close()
        self.cameras.close()
        if operation and w.editor._playback_activo():
            w.editor._stop_preview()
            w.editor.btn_play.configure(text="▶")
        # Destroy cyclic widget references on the Tk thread before media workers
        # allocate waveforms or import the audio analysis libraries.
        if not operation or episode:
            import gc
            gc.collect()
        base = w.info if not replace else None
        existing = self.snapshot() if base else []
        empty = [] if replace else self.empty.copy()
        single = (not existing and len(files) == 1 and not kind and not episode
                  and (not empty or seq.is_sequence(files[0])))
        if not single and not episode and any(seq.is_sequence(p) for p in files):
            w.editor.status("Para cambiar de secuencia usa Archivo → Abrir otra secuencia.")
            return
        # Opening an old .tseq remains explicit. All new imports use a project.
        legacy = single and (legacy or seq.is_sequence(files[0]))
        from project_store import sequence_owner

        if legacy and (owner := sequence_owner(files[0])):
            target = owner.file if owner.file.is_file() else owner.recovery
            messagebox.showwarning(
                "Secuencia interna",
                f"Abre el proyecto con ⌘O para proteger los cambios de esta sesión.\n{target}",
            )
            return
        project = w.projects.current
        if not legacy and (not project or replace):
            project = w.projects.fresh()
            if not project:
                return
        if base:  # The position and the range that are kept are seconds of Fuente.
            w.program.set(False)
            if w.montage.mode == "montage":
                w.set_mode("source")
        state = {}
        if base:
            state = {
                "position": w.editor.t_play,
                "loop": w.editor.loop,
                "view": list(w.editor.view),
                "duration": base["duracion"],
                "marks": copy.deepcopy(w.editor.reg.marcas) if w.editor.reg else [],
                "layers": w.layers.store.visible() if w.layers.store else [],
                "order": list(w.layers.lane_order),
                "trims": copy.deepcopy(w.trims),
                "embeddings": w.mics.embeddings,
                "processed": bool(w.result),
                "draft": w.codex.review.current if w.codex.review.pending else None,
            }
        state["adrift"] = list(w.flow.adrift) if w.flow.doc else []
        state["arrived"] = list(w.flow.arrived) if w.flow.doc else []
        store, plan, montage = w.layers.store, w.plan, w.montage.doc
        fast = bool(operation and rows and self.light(rows))
        if operation:
            length = ((base or {}).get("sequence") or {}).get("program")
            state.update(operation=operation, before=existing,
                         before_program=length or (base["duracion"] if base and w.result else None),
                         scroll=w.editor.timeline_view.yview()[0])
        if state.get("processed") and base.get("sequence"):
            try:
                state["drafts"] = w.codex.carried()
                state["said"] = w.codex.said
            except (OSError, ValueError) as error:
                w._append_log(f"Borradores de Podcast · {error}")
        self.loading = True
        self.previous_title = w.pipeline_title.cget("text")
        progress = (
            "Preparando micros y cámaras…"
            if episode
            else "Sincronizando por audio…"
            if operation in ("sync", "cameras")
            else "Ajustando pistas…"
            if operation
            else "Importando medios…"
        )
        w.pipeline_title.configure(text=progress)
        w.editor.status(progress)

        def work():
            length = program
            if legacy:
                path = Path(files[0]).resolve()
                info = medios.inspeccionar(path)
                info["_prepared_fingerprint"] = medios.fingerprint(path, info)
                if info["duracion"] <= 0 or not (info["video"] or info["pistas"]):
                    raise ValueError("El archivo no contiene audio ni video reproducible.")
            else:
                import sequence_retime

                carried = bool(state.get("processed") and base.get("sequence"))
                if carried and not store.master.get("tracks"):
                    raise ValueError("Espera a que termine de abrirse la transcripción.")
                if episode:
                    result = self.gather(files, existing, state)
                else:  # Adding the sound of a video on purpose still brings it.
                    chosen = self.unique(files, existing, state) if operation == "cameras" else files
                    result = rows or seq.collect(chosen, existing, kind, w.cancel, guides=kind != "audio")
                    if operation == "cameras" and not kind:  # Next to a transcribed voice, a camera is a picture.
                        pictures = {r["path"] for r in result if r["kind"] == "video"} - {r["path"] for r in existing}
                        result = [r for r in result if r["kind"] == "video" or r["path"] not in pictures]
                if w.cancel.is_set():
                    raise InterruptedError("Importación cancelada.")
                first = Path(base["path"] if base else result[0]["path"])
                if operation not in ("undo", "redo"):  # These two bring back the length of that moment.
                    length = state.get("program") or ((base or {}).get("sequence") or {}).get("program")
                if length is None and carried and (operation in ("sync", "cameras") or
                                                   any(row["kind"] == "video" for row in result)):
                    # From here on what is added adapts to the episode, never the other way around.
                    length = base["duracion"]
                current = (base or {}).get("video_path") or str(first)
                if operation in ("sync", "cameras"):
                    # Once some microphones hold the clock of the episode, only the rest moves.
                    fixed = (sequence_retime.transcribed(store.master, base) if carried else
                             seq.microphones(result) if length is not None else set())
                    result = self.align(result, existing, seq.camera_index(result, current), fixed,
                                        length is not None, state, mixes=not kind, only=only, whole=whole)
                    if operation == "sync" and [(seq.timing(r), r.get("group")) for r in existing] == [
                            (seq.timing(r), r.get("group")) for r in result]:
                        w.events.put({"tipo": "already_synced", "skipped": state["skipped"], "sync": state["sync"]})
                        return
                moved = lead  # Only to undo one of these or to do it again.
                # Without a transcribed voice there will be another import, and that one goes back.
                spoken = sequence_retime.transcribed(store.master, base) if carried else set()
                removing = not operation and rows and carried and spoken <= {row["path"] for row in rows}
                if operation in ("sync", "cameras", "move"):
                    if voice := sequence_retime.early(result, existing):
                        moved = sequence_retime.make_room(result, voice, state.get("sync", ()), state["adrift"])
                        state["early"] = voice["label"]
                        length = length and round(length + moved, 6)
                elif removing and (room := sequence_retime.take_room(rows, existing, state["adrift"], spoken)):
                    sequence_retime.bring_forward(state, store, montage, room)
                    length = length and round(length - room, 6)
                if moved < 0 and sequence_retime.stranded(state, store, montage, -moved):
                    raise ValueError("Al deshacer, el episodio vuelve a empezar "
                                     f"{sequence_retime.tell(-moved)} más tarde. Quita antes las marcas, las zonas y los "
                                     "cortes que hayas puesto en ese rato, y quita o recorta los clips de Montaje que "
                                     "empiecen en él.")
                if moved:
                    sequence_retime.shift(state, moved)
                camera = seq.camera_index(result, current)
                folder = project.new_folder()
                before = {seq.key(row) for row in existing}
                added = [row for row in result if seq.key(row) not in before]
                for row in added:
                    if row["kind"] in empty:
                        empty.remove(row["kind"])
                path = Path(base["path"]) if fast else folder / "Secuencia.tseq"
                doc = {"schema":seq.SCHEMA, "tracks":result, "camera":camera,
                       "embeddings":self.voiceprint(added, state.get("embeddings", True)), "empty":empty}
                if length is not None:
                    doc["program"] = length
                info = seq.compose(path, doc, cached=base)
                ahead, early = state.get("lead", 0.0), "early" in state
                own = sequence_retime.own_length(store.master, base, ahead) if carried else length
                known = existing
                if operation in ("move", "sync"):
                    known = ()
                elif early or removing and ahead:  # A voice that waits for its place has not moved with the others.
                    known = [row for row in existing if row["kind"] == "video"]
                end = self.voice_end(info, known)
                if removing and length and 0 < (soon := sequence_retime.held_end(base, info, own, ahead, spoken)) < length:
                    sequence_retime.end_sooner(state, store, montage, soon, length - soon)
                    length = soon
                placed = sequence_retime.placed_end(state, store, montage)
                if length is not None:
                    # A move may also shorten the episode, but never leave out a mark or a zone. Once there are words to
                    # keep, only what a voice still to be transcribed had made longer.
                    if operation != "move" or carried or not end:
                        end = max(end, own if operation == "move" or early else length)
                    if placed > round(end, 3):
                        end = math.ceil(round(placed * 1000, 3)) / 1000
                    if end != doc["program"]:
                        info = seq.compose(path, dict(doc, program=end), cached=info)
                    if carried:
                        info["sequence"]["base_program"] = min(own, end)
                elif base and base.get("sequence") and placed > round(info["duracion"], 3) + 0.001:
                    # Before the episode is prepared, only its tracks say where it ends.
                    clock = editorial_layers.clock
                    raise ValueError(f"Con ese cambio el episodio acabaría en {clock(info['duracion'])} y hay marcas, zonas "
                                     f"o cortes hasta {clock(placed)}. Quítalos o muévelos antes.")
                if episode:
                    self.summarize(info, state)
                elif not operation and not kind:
                    heard = {p["source_path"] for p in info["pistas"]}
                    if any(info["_sources"][r["path"]][0]["pistas"] and r["path"] not in heard for r in added):
                        w.events.put({"tipo": "log", "message": "El sonido de cámara solo se usa para sincronizar. "
                                      "Las voces salen de los micros."})
                if not fast and base and base.get("sequence"):
                    import shutil

                    try:
                        if state["processed"] and not sequence_retime.carries_speech(store.master, base, info):
                            # A microphone was deliberately removed. Keep the old master intact.
                            state["processed"] = False
                            state["removed_voice"] = True
                        sequence_retime.publish_edits(
                            base, info, state, store, plan if state["processed"] else None, montage
                        )
                    except Exception:
                        # Only the unpublished UUID directory created by this operation.
                        shutil.rmtree(folder, ignore_errors=True)
                        raise
                atomic_write_json(path, info["sequence"])
                if fast:
                    w.events.put({"tipo":"timing_ready", "info":info, "state":state})
                    return
            w.events.put({"tipo": "media_ready", "info":info, "state":state,
                          "project":None if legacy else project})

        w._background(work, label="media")

    def gather(self, files, existing, state):
        """Worker. The recordings of an episode, synced to its microphones, and why the others stay out."""
        import sequence_retime
        from voice_sync import align_episode, own_voices

        w, report, outsiders = self.w, [], []

        def log(text):
            w.events.put({"tipo": "log", "message": text})

        files, ignored = seq.sift(files, w.cancel)
        if ignored:
            log("No son grabaciones y se ignoran · " + ", ".join(path.name for path in ignored))
        # The tracks already here go first: a camera imported only for its picture may have to lend its voice.
        here = list(dict.fromkeys(row["path"] for row in existing))
        # Of two equal files, the one that is marked as a voice stays.
        mute = {row["path"] for row in existing if not row.get("voice", True)}
        copied = self.copied(sorted([*here, *files], key=lambda f: f in mute), w.cancel)
        outsiders += [{k: entry[k] for k in ("path", "label", "reason")} for entry in copied.values()]
        rows = seq.collect([f for f in (*here, *files) if str(Path(f).resolve()) not in copied],
                           [row for row in existing if row["path"] not in copied], cancel=w.cancel, rejected=outsiders)
        if not rows:
            raise ValueError(f"{outsiders[0]['label']} · {outsiders[0]['reason']}" if outsiders else
                             "Ningún archivo elegido es un audio o un video.")
        # What came back after an earlier sync was brought back on purpose.
        keep = here if ((w.info or {}).get("sequence") or {}).get("program") is not None else ()
        rows, strangers = align_episode(seq.without_guides(rows), keep=keep, adrift=state["adrift"], report=report,
                                        cancel=w.cancel, log=log)
        outsiders += strangers
        report += copied.values()
        mics = [row for row in rows if row["kind"] == "audio" and row["path"] in seq.microphones(rows)]
        spoken = [row for row in mics if row.get("voice", True)]
        if len(spoken) == 1:
            spoken[0].pop("focus", None)  # The ones it was going to be compared with are not here.
        for entry in outsiders:
            log(f"Apartado · {entry['label']} · {entry['reason']}")
        sources = {path: medios.inspeccionar(path) for path in dict.fromkeys(row["path"] for row in rows)}
        seq.join_splits(rows, sources, set(sources))
        lead = next((e for e in report if e["status"] == "reference" and e.get("role") != "mic"), None)
        if lead:
            streams, repeats = own_voices(lead["path"], lead["stream"], w.cancel)
            if len(streams) > 1:
                log(f"{lead['label']} · Hay voces distintas en {len(streams)} de sus pistas. Se transcriben todas.")
            seq.lead_voice(rows, lead["path"], *streams, repeats=repeats)
        # A voice that started earlier pushes the others, and what somebody placed on the timeline goes along.
        # One that waited at the beginning for its place, wherever it is in the list, does not tell how far.
        settled = [row for row in existing if row["kind"] == "audio" and row["path"] not in state["adrift"]]
        starts = {seq.key(row): seq.timing(row)[0] for row in
                  [row for row in settled if row["path"] not in state["arrived"]] or settled}
        moves = [seq.timing(row)[0] - starts[seq.key(row)] for row in rows if seq.key(row) in starts]
        moved = moves[0] if moves else 0.0
        if moved < 0:  # Without the voice that started earlier, the others go back to the beginning.
            if max(moves) - min(moves) <= 0.05:  # Or else nothing says which one the decisions follow.
                sequence_retime.bring_forward(state, w.layers.store, w.montage.doc, -moved)
        elif moved:
            sequence_retime.shift(state, moved)
        ends = []
        for row in rows:
            if row["kind"] == "audio" and row.get("voice", True):
                offset, scale = seq.timing(row)
                sound = sources[row["path"]]["pistas"][row["stream"]]
                ends.append(offset + (sound["delta"] + sound["duracion"]) * scale)
        if not ends:
            raise ValueError("Marca VOZ en al menos un micro.")
        # Pictures adapt to the voices: a camera may start earlier or end later without stretching the episode.
        state.update(sync=report, outsiders=outsiders, ignored=[path.name for path in ignored],
                     program=round(max(ends), 6))
        return rows

    def unheard(self):
        """The track to compare with the others of its video before transcribing. None if somebody already did."""
        placed = "sequence" in (self.w.info or {}) and not self.cameras.available
        return seq.unheard(self.snapshot()) if placed else None

    def hear(self, row):
        """Worker. (tracks of that video that hear everybody between them, tracks that only repeat them)."""
        from voice_sync import audible, own_voices

        cancel = self.w.cancel
        with tempfile.TemporaryDirectory(prefix="transcriptor-audio-") as tmp:
            try:
                stream = audible(row["path"], Path(tmp, "sound"), None, cancel)[2]
            except ValueError:  # Silence does not stop an episode.
                return [row["stream"]], []
        return own_voices(row["path"], stream, cancel)

    def heard(self, row, streams, repeats):
        """Mark those voices where they are. The other clocks and the edits of the session stay."""
        w, rows = self.w, self.snapshot()
        here = {r["stream"] for r in rows if r["kind"] == "audio" and r["path"] == row["path"]}
        streams = [s for s in streams if s in here] or [row["stream"]]  # Somebody may have removed a track.
        if len(streams) > 1:
            w._append_log(f"{row['label']} · Hay voces distintas en {len(streams)} de las pistas de su video. "
                          "Se transcriben todas.")
        seq.mark_voices(rows, row["path"], *streams, repeats=repeats)
        w.mics.embeddings = self.voiceprint(rows, w.mics.embeddings)
        w.info["sequence"]["tracks"] = rows
        for r, t in zip((r for r in rows if r["kind"] == "audio"), w.track_widgets):
            (t["selected"].select if r["voice"] else t["selected"].deselect)()
            if r.get("focus"):
                w.mics.enabled.add(t["idx"])
        w.mics.refresh()
        self.save()

    def voiceprint(self, added, wanted):
        """Comparing microphones uses a voice model. Without it they are still compared by their sound."""
        if wanted and any(row.get("focus") for row in added):
            import diarization

            if not (diarization.SHERPA_DIR / "embedding.onnx").is_file():
                self.w.events.put({"tipo": "log", "message": "Falta el modelo de huella de voz. "
                                   "Los micros se comparan solo por su sonido."})
                return False
        return wanted

    @staticmethod
    def summarize(info, state):
        """What another window needs to tell how the episode was put together, in plain JSON."""
        state["program"] = info["duracion"]
        state["cameras"] = [
            {"label": v["label"], "offset": v["offset"], "duration": v["duration"],
             "files": [{"path": p["path"], "label": p["label"], "offset": p["offset"], "duration": p["duration"]}
                       for p in v["parts"]]} for v in info["videos"]]
        audio = (row for row in info["sequence"]["tracks"] if row["kind"] == "audio")
        state["voices"] = [
            {"label": p["titulo"], "path": p["source_path"], "offset": p["offset"], "duration": p["duracion"]}
            for p, row in zip(info["pistas"], audio) if row.get("voice", True)]

    def align(self, rows, existing, camera, fixed, keep_origin, state, *, mixes=True, only=(), whole=False):
        """Worker. Sync by sound and give a single lane to a camera split across files. `only` these files move.

        In a `whole` episode nobody has synced, the cameras that match nothing are set aside."""
        from voice_sync import align_added, align_tracks, recorder_mixes

        w, report = self.w, []
        adding = state["operation"] == "cameras"
        heard = dict(report=report, cancel=w.cancel, log=lambda text: w.events.put({"tipo": "log", "message": text}))
        if fixed:
            new = set(only) or {r["path"] for r in rows} - ({r["path"] for r in existing} if adding else fixed)
            rows, failed = align_added(rows, new, fixed, camera, **heard)
            # A picture without a known position would reach Premiere out of sync. A voice is still wanted.
            strays = set(failed) - seq.microphones(rows) if adding or whole else set()
            if adding and new and strays == new:
                raise ValueError("Ningún archivo comparte sonido con el episodio, así que no se ha añadido nada. "
                                 "Comprueba que son de esa grabación y que la cámara grabó audio. Para colocar una "
                                 "cámara a mano usa Secuencia → Añadir pistas de video.")
            if new and not (adding or only or whole) and new == set(failed):
                raise ValueError("Sin coincidencias fiables. Revisa el sonido de las cámaras o alinea las pistas a mano.")
            if whole:
                state["outsiders"] = [{k: e[k] for k in ("path", "label", "reason")} for e in report if e["path"] in strays]
                for entry in state["outsiders"]:
                    heard["log"](f"Apartado · {entry['label']} · {entry['reason']}")
            if adding and mixes:
                mics = {}
                for row in rows:
                    if row["path"] in seq.microphones(rows):
                        mics.setdefault(row["path"], []).append(row)
                mixed, alike = recorder_mixes(mics, new, cancel=w.cancel, log=heard["log"])
                if new and set(mixed) == new:
                    raise ValueError("No hay nada que añadir. " + " ".join(
                        f"{mics[path][0]['label']}: {reason}" for path, reason in mixed.items()))
                for entry in report:
                    if entry["path"] in alike:
                        entry["parts"] = alike[entry["path"]]
                    if entry["path"] in mixed:
                        entry.update(status="mix", reason=mixed[entry["path"]])
                        state["outsiders"].append({k: entry[k] for k in ("path", "label", "reason")})
                strays |= set(mixed)
            rows = [r for r in rows if r["path"] not in strays]
            skipped = [r["label"] for r in report if r["status"] in ("failed", "mismatch", "unplaced")]
        else:
            rows, skipped = align_tracks(rows, camera, keep_origin=keep_origin, **heard)
            failed = [r["path"] for r in report if r["status"] == "failed"]
        known = (self.w.info or {}).get("_sources", {})
        sources = {r["path"]: known[r["path"]][0] if r["path"] in known else medios.inspeccionar(r["path"])
                   for r in rows if r["kind"] == "video"}
        state.update(skipped=skipped, sync=report + state.get("sync", []))
        return seq.join_splits(rows, sources, set(sources) - set(failed))

    @staticmethod
    def copied(files, cancel):
        """What the report says of every file that repeats another one."""
        paths = dict.fromkeys(str(Path(f).resolve()) for f in files)
        return {path: dict(path=path, label=Path(path).stem, status="copy",
                           reason=f"Es una copia de {Path(original).name}, de la carpeta {Path(original).parent.name}.")
                for path, original in seq.copies(paths, cancel).items()}

    def unique(self, files, existing, state):
        """Worker. The files that are not a copy of a track or of one another."""
        here = {row["path"] for row in existing}
        copied = self.copied([*here, *files], self.w.cancel)
        copied = {path: entry for path, entry in copied.items() if path not in here}
        files = [f for f in files if str(Path(f).resolve()) not in copied]
        if not files:
            raise ValueError("No hay nada que añadir. " + " ".join(
                f"{entry['label']}: {entry['reason']}" for entry in copied.values()))
        state["sync"] = list(copied.values())
        state["outsiders"] = [{k: entry[k] for k in ("path", "label", "reason")} for entry in copied.values()]
        return files

    @staticmethod
    def voice_end(info, existing=()):
        """Where the last voice ends. A longer recording added on purpose extends the program.

        With `existing`, only the added ones count, and not the sound of a camera."""
        known = {r["path"] for r in existing}
        if known:
            known |= {p["path"] for v in info["videos"] for p in v["parts"]}
        audio = (row for row in info["sequence"]["tracks"] if row["kind"] == "audio")
        return max((p["delta"] + p["duracion"] for p, row in zip(info["pistas"], audio)
                    if row.get("voice", True) and p["source_path"] not in known), default=0.0)

    def reposition(self, event):
        """Keep live widgets, original waveforms and worker generation on clock-only edits."""
        w, ed = self.w, self.w.editor
        info, state = event["info"], event["state"]
        ed._stop_preview()
        info["_waveforms"] = w.info["_waveforms"]
        w.info = ed.info = info
        w.fingerprint = ed.fp = info["sequence_fp"]
        ed._program = None  # It still holds the previous clocks.
        if ed.reg:
            ed.reg.fp, ed.reg.dur = ed.fp, info["duracion"]
        w.layers.store = editorial_layers.LayerStore(Path(info["path"]).parent / "editorial",
                                                    editorial_layers.media_context(info, ed.fp))
        for index, row in enumerate(r for r in info["sequence"]["tracks"] if r["kind"] == "audio"):
            if row.get("sample"):
                w.mics.samples[index] = row["sample"]
            w.mics.protected[index] = copy.deepcopy(row.get("protected", []))
        ed._tiles.clear()
        ed._tiles_ver += 1
        ed._wave_keys.clear()
        ed._wave_view_cache.clear()
        ed._fcache.clear()
        ed._fcache_bytes = 0
        ed._exact_frames.clear()
        ed._clear_picture()
        if ed.view[1] >= state["duration"] - 0.05:
            ed.view = [0.0, info["duracion"]]
        ed._clamp_view()
        if ed.loop and ed.loop[1] > info["duracion"]:
            ed._clear_loop()
        ed._set_playhead(state["position"])
        self.loading = False
        w._set_processing(False)
        self.update_bar()
        ed.refrescar_layout()
        w.timing.loaded(state)
        w.projects.flush(automatic=True)

    def receive(self, event):
        self.loading = True
        self.pending = event["state"]
        if draft := self.pending.pop("later_draft", None):
            try:
                self.w.codex.archive().create(draft)
            except (OSError, ValueError) as error:
                self.w._append_log(f"Borrador de Podcast · Se queda en la versión anterior. {explain(error)}")
        project = event.get("project")
        if project is not self.w.projects.current:
            self.w.projects.activate(project)
        if project:
            event["info"]["_waveforms"] = str(project.root / "Cache/waveforms")
        self.w.projects.pending = event.get("restore_ui")
        self.w.editor.cargar(event["info"]["path"], prepared=event["info"])

    def finish(self):
        w = self.w
        info = w.info
        state = self.pending or {}
        self.pending = None
        self.loading = False
        w._set_processing(False)
        doc = info.get("sequence")
        self.empty = list((doc or {}).get("empty", []))
        if doc:
            w.mics.embeddings = doc.get("embeddings", True)
            rows = [r for r in doc["tracks"] if r["kind"] == "audio"]
            for row, t in zip(rows, w.track_widgets):
                i = t["idx"]
                (t["selected"].select if row.get("voice", True) else t["selected"].deselect)()
                if row.get("focus"):
                    w.mics.enabled.add(i)
                if row.get("sample"):
                    w.mics.samples[i] = row["sample"]
                w.mics.protected[i] = copy.deepcopy(row.get("protected", []))
                for prop in ["mute", "solo"]:
                    if row.get(prop):
                        w.editor._toggle(i, prop)
            w.mics.refresh()
            w._append_log("Secuencia guardada · " + info["path"])
        episode = state.get("operation") == "episode"
        if "duration" in state:
            self.restore(state)
        self.update_bar()
        w.editor.refrescar_layout()
        w.timing.loaded({} if episode else state)  # An import starts a new history of positions.
        if episode:
            self.announce(state)
        if w.projects.current:
            if not w._master_path():
                w.projects.restore()
            if not w.projects.pending:
                w.projects.flush(automatic=True)
        if self.queue:
            files, kind, replace, operation = self.queue.pop(0)
            w.f.after(5, lambda: self.add(files, kind, replace=replace, operation=operation))
        if state.get("operation") == "cameras":
            self.cameras.show(state)
        if self.on_ready:
            self.on_ready(state)

    def announce(self, state):
        """Tell the result without a window. Whoever started the import decides when to show the details."""
        parts = ["Episodio sincronizado", _count(len(state["voices"]), "voz", "voces"),
                 _count(len(state["cameras"]), "cámara", "cámaras")]
        if state["outsiders"]:
            parts.append(_count(len(state["outsiders"]), "archivo apartado", "archivos apartados"))
        lost = sum(entry["status"] == "unplaced" for entry in state["sync"])
        if lost:
            parts.append(_count(lost, "micro sin colocar", "micros sin colocar"))
        text = " · ".join(parts)
        self.w.pipeline_title.configure(text=parts[0])
        self.w.editor.status(text)
        self.w._append_log(text)

    def restore(self, state):
        w = self.w
        end = w.info["duracion"]
        # Old revisions remain intact. Carry selections and edits on the same timebase.
        errors = []
        try:
            if state["marks"] and w.editor.reg and not w.editor.reg.marcas:
                w.editor.reg.reemplazar(state["marks"])
            store = w.layers.store
            if store and state["layers"]:
                for layer in state["layers"]:
                    if layer["kind"] == "user":
                        layer.update(
                            media_fingerprint=editorial_trims.identity(w.fingerprint),
                            source_master_digest=store.source_digest,
                        )
                        store.save(layer)
                w.layers.lane_order = state["order"]
                editorial_layers.save_lane_order(store.root, state["order"])
            if store and state["trims"] and state["trims"].get("cuts"):
                doc = state["trims"]
                doc.update(media=editorial_trims.identity(w.fingerprint), duration=round(end, 3))
                doc = editorial_trims.validate_document(doc)
                w.trims_path = store.root / "views" / "trims.json"
                editorial_trims.save_document(w.trims_path, doc)
                w.trims = doc
                w._reindex_trims()
                w._refresh_trims_status()
                w.montage_changed()
        except (OSError, ValueError, KeyError) as exc:
            errors.append(str(exc))
        if state["view"][1] < state["duration"] - 0.05:
            w.editor.view = state["view"]
            w.editor._clamp_view()
        if state["loop"] and state["loop"][1] <= end:
            w.editor._set_loop(*state["loop"])
        w.editor._set_playhead(state["position"])
        if state.get("angles_lost"):
            w._append_log("El archivo de cámaras elegidas está dañado y no pasa a esta versión. La anterior lo conserva.")
        if state.get("gone"):
            w._append_log(state["gone"])
        if errors:
            messagebox.showwarning(
                "Ediciones en la secuencia anterior",
                "Parte de las ediciones sigue en el proyecto anterior. " + " ".join(errors),
            )
        elif state.get("removed_voice"):
            w._append_log("Se retiró una voz transcrita. La transcripción se conserva en la versión anterior. "
                          "Procesa las voces restantes antes de pedir nuevas propuestas. "
                          "Para volver, usa Archivo → Recuperar versión.")
        elif not state.get("operation") and state.get("reused"):
            from sequence_retime import tell

            if state.get("lead"):
                w._append_log(f"Sin la voz que empezaba antes, el episodio empieza {tell(-state['lead'])} más tarde. "
                              "Los recortes, las zonas y las marcas se han movido con las voces.")
            if state.get("sooner"):
                w._append_log(f"Sin la voz que acababa después, el episodio acaba {tell(state['sooner'])} antes.")
            w._append_log("Se conserva la transcripción existente. Procesa las pistas para incluir voces nuevas.")
        elif not state.get("operation"):
            w._append_log("Pistas actualizadas. Procesa las voces para actualizar la transcripción.")

    def save(self):
        w = self.w
        if self.loading:
            return
        if w.info and not w.info.get("sequence") and self.empty:
            self.add([], rows=self.snapshot())
            return
        if not w.info or not w.info.get("sequence"):
            w.editor.status("La secuencia se crea al añadir pistas. Las marcas se guardan automáticamente.")
            return
        doc = dict(
            w.info["sequence"], tracks=self.snapshot(), embeddings=w.mics.embeddings, empty=self.empty.copy()
        )
        try:
            atomic_write_json(w.info["path"], doc)
            w.info["sequence"] = doc
            w.editor.status("Secuencia guardada · " + w.info["path"])
        except OSError as exc:
            w.editor.status(str(exc))

    def reserve(self, kind, remove=False):
        w = self.w
        if w.timing.busy():
            w.editor.status("Espera a que termine la operación actual.")
            return
        if w.montage.mode == "montage":
            w.set_mode("source")
        if remove:
            self.empty.remove(kind)
        else:
            self.empty.append(kind)
        if w.info:
            if "sequence" in w.info:
                self.save()
            w.editor.refrescar_layout()
        else:
            w.editor._armar_pistas()
        self.update_bar()
        if self.dialog:
            self.close()
            self.manage()

    def update_bar(self):
        w = self.w
        info = w.info or {}
        v = len(info.get("videos", [])) or int(bool(info.get("video")))
        a = len(info.get("pistas", []))
        w.sync_button.configure(state="normal" if a + v > 1 and not w.processing else "disabled")
        w.import_button.configure(text="＋ Añadir" if info else "＋ Importar")
        total_v = v + self.empty.count("video")
        total_a = a + self.empty.count("audio")
        w.tracks_button.configure(text=f"Pistas  {total_v}V  {total_a}A" if info or self.empty else "Pistas")
        self.name_pictures()
        if info:
            length = editorial_layers.clock(info["duracion"])
            if info["duracion"] >= 3600:  # There is room for about twenty characters.
                length = length.partition(".")[0]
            media = _count(v, "cámara", "cámaras") if v else _count(a, "audio", "audios")
            w.project_status.configure(text=f"{length}  ·  {media}")

    def name_pictures(self):
        self.w.add_track_buttons[1].configure(text="＋ Cámaras" if self.cameras.available else "＋ Video")

    def switch(self, index):
        w = self.w
        info = w.info
        if w.timing.busy() or not info or "sequence" not in info:
            return
        v = info["videos"][index]
        angles = getattr(w, "angles", None)
        if angles is not None and angles.active:
            angles.look(index)
            w.editor.status(f"Monitor · V{index + 1} · {v['label']} · La exportación sigue los planos")
            if self.dialog:
                self.close()
                self.manage()
            return
        if index == info["sequence"]["camera"]:
            return
        try:
            doc = dict(info["sequence"], camera=index)
            atomic_write_json(info["path"], doc)
        except OSError as exc:
            w.editor.status(str(exc))
            return
        info.update(video=v["video"], video_path=v["path"], sequence=doc,
                    frame_rate=info["_sources"][v["path"]][0].get("frame_rate"))
        ed = w.editor
        ed._program = None
        playing = ed._playback_activo()
        reverse = ed._reverse
        ed._stop_preview()
        ed._fcache.clear()
        ed._fcache_bytes = 0
        ed._exact_frames.clear()
        ed._frame_pil = None
        ed._frame_rev += 1
        ed._redibujar()
        ed._set_playhead(ed.t_play)
        ed.refrescar_layout()
        if reverse:
            ed._start_reverse(reverse.speed)
        elif playing:
            ed._play(reiniciar=True)
        ed.status(f"Monitor y exportación · V{index + 1} · {v['label']}")
        if self.dialog:
            self.close()
            self.manage()

    @property
    def director(self):
        """The camera director, while the monitor follows its shots."""
        angles = getattr(self.w, "angles", None)
        return angles if angles is not None and angles.active and angles.follow else None

    @property
    def monitor(self):
        """Camera of the monitor. None while it follows the shots of the director."""
        angles = getattr(self.w, "angles", None)
        if angles is not None and angles.active:
            return angles.pinned
        return (self.w.info or {}).get("sequence", {}).get("camera", 0)

    def rail(self, spacer, lanes):
        """Mirror lane names on the fixed-width track header, including camera selectors."""
        import tkinter as tk

        from editorial_layers_ui import lane_title

        w = self.w
        editor = w.editor
        panel = getattr(spacer, "rail", None)
        if panel is None:
            panel = spacer.rail = tk.Canvas(spacer, highlightthickness=0, bg="#1c2026")
            panel.place(x=0, y=0, relwidth=1, relheight=1)
        names = {l["layer_id"]: lane_title(l) for l in w.layers.all()}
        videos = self.videos()
        # With the director on, the badge of the monitor belongs to its lane and to no camera.
        directed, camera = self.director is not None, self.monitor
        signature = (tuple((l["nombre"], l["alto"], l.get("title"), l.get("swatch")) for l in lanes), tuple(names.items()), camera)
        if getattr(panel, "signature", None) == signature:
            return
        panel.signature = signature
        panel.delete("all")
        panel.create_text(
            5, 10, text="PISTAS", anchor="w", fill="#9aacbf", font=("TkDefaultFont", 10, "bold")
        )

        def command(tag, action):
            panel.tag_bind(tag, "<Button-1>", lambda e: action())
            panel.tag_bind(tag, "<Enter>", lambda e: panel.configure(cursor="pointinghand"))
            panel.tag_bind(tag, "<Leave>", lambda e: panel.configure(cursor=""))

        for i, (text, action) in enumerate(
            [("−", lambda: editor._zoom(0.67)), ("Ajustar", editor._fit), ("+", lambda: editor._zoom(1.5))]
        ):
            x = (121, 146, 211)[i]
            width = (22, 62, 22)[i]
            tag = "zoom" + str(i)
            panel.create_rectangle(x, 1, x + width, 19, fill="#2a323c", outline="", tags=tag)
            panel.create_text(
                x + width / 2, 10, text=text, fill="#c8d3df", font=("TkDefaultFont", 10, "bold"), tags=tag
            )
            command(tag, action)
        y = 20
        for lane in lanes:
            name, h = lane["nombre"], lane["alto"]
            center = y + h / 2
            if lane.get("empty"):
                kind = lane["empty"]
                tag = name
                color = "#8fc2ff" if kind == "video" else "#8adcb5"
                panel.create_text(
                    7,
                    center,
                    anchor="w",
                    text="＋ " + kind.title() + "   ·   vacía",
                    font=("TkDefaultFont", 11, "bold"),
                    fill=color,
                    tags=tag,
                )
                command(tag, self.add_pictures if kind == "video" else self.pick_audio)
                panel.create_text(
                    220, center, text="×", fill="#b0b8c3", font=("TkDefaultFont", 16), tags=tag + "-remove"
                )
                command(tag + "-remove", lambda k=kind: self.reserve(k, True))
            elif name == "angles":
                panel.create_rectangle(1, y + 2, 234, y + h - 2, fill="#243e5c" if directed else "#242a33",
                                       outline="", tags=name)
                panel.create_rectangle(5, y + 6, 10, y + h - 6, fill=lane["swatch"], outline="", tags=name)
                panel.create_text(17, center, anchor="w", text=lane["title"], font=("TkDefaultFont", 11, "bold"),
                                  fill="#b2d4ff" if directed else "#a4b4c7", tags=name)
                panel.create_text(225, center, anchor="e", text="●  Monitor" if directed else "Seguir planos",
                                  font=("TkDefaultFont", 10), fill="#89bcfb", tags=name)
                command(name, lambda: w.angles.set_follow(True))
            elif lane.get("swatch"):
                panel.create_rectangle(5, y+5, 10, y+h-5, fill=lane["swatch"], outline="")
                panel.create_text(17, center, anchor="w", text=lane["title"][:30],
                                  font=("TkDefaultFont", 11, "bold"), fill="#d3e2ed")
            elif name.startswith("camera-"):
                i = int(name.split("-")[1])
                tag = "video" + str(i)
                on = i == camera
                more = len(videos[i].get("parts", ())) - 1
                label = videos[i]["parts"][0]["label"] if more > 0 else videos[i]["label"]
                tail = f" +{more}" if more > 0 else ""
                room = (15 if on else 20) - len(tail)
                label = (label if len(label) <= room else label[:room - 1] + "…") + tail
                panel.create_rectangle(
                    1, y + 2, 234, y + h - 2, fill="#243e5c" if on else "#242a33", outline="", tags=tag
                )
                panel.create_text(
                    6,
                    center,
                    anchor="w",
                    text=f"V{i + 1}   {label}",
                    font=("TkDefaultFont", 11, "bold"),
                    fill="#b2d4ff" if on else "#a4b4c7",
                    tags=tag,
                )
                panel.create_text(
                    225,
                    center,
                    anchor="e",
                    text="●  Monitor" if on else "Ver",
                    font=("TkDefaultFont", 10),
                    fill="#89bcfb",
                    tags=tag,
                )
                command(tag, lambda n=i: self.switch(n))
            else:
                panel.create_text(
                    6,
                    center,
                    anchor="w",
                    text=(names.get(name) or lane.get("title", name))[:32],
                    font=("TkDefaultFont", 11, "bold"),
                    fill="#dbad70" if name == "autor" else "#adbacd",
                )
            y += h

    def videos(self):
        info = self.w.info or {}
        if "videos" in info:
            return info["videos"]
        if info.get("video"):
            return [{"path": info["path"], "label": Path(info["path"]).stem, "duration": info["duracion"]}]
        return []

    @property
    def lane_height(self):
        return max(28, self.w.editor.video_height - 14)

    def empty_lanes(self, kind):
        height = self.lane_height if kind == "video" else self.w.editor.lane_height

        def draw(canvas, g, y):
            canvas.create_rectangle(
                g[0] + 1, y + 2, sum(g) - 1, y + height - 2, fill="#181f26", outline="#455263", dash=(4, 4)
            )
            canvas.create_text(
                g[0] + 9,
                y + height / 2,
                anchor="w",
                fill="#afbac7",
                font=("TkDefaultFont", 11),
                text="Elegir archivo de " + kind + "…",
            )

        def fill(phase, *args):
            if phase == "press":
                self.w.f.after_idle(self.add_pictures if kind == "video" else self.pick_audio)
            return True

        return [
            {"nombre": f"empty-{kind}-{i}", "empty": kind, "alto": height, "dibujar": draw, "gesto": fill}
            for i in range(self.empty.count(kind))
        ]

    def lanes(self):
        cameras = [
            {
                "nombre": f"camera-{i}",
                "alto": self.lane_height,
                "dibujar": lambda canvas, g, y, i=i, v=v: self.draw(canvas, g, y, i, v),
                "gesto": lambda phase, e, g, y, i=i: self.choose(phase, i, e, g, y),
            }
            for i, v in reversed(list(enumerate(self.videos())))
        ]
        return self.empty_lanes("video") + cameras + self.empty_lanes("audio")

    def choose(self, phase, index, event, g, y):
        if phase != "press":
            return self.w.timing.gesture(phase, event, g, y)
        if self.w.timing.press("video", index, event, g):
            return True
        self.switch(index)
        return False

    def draw(self, canvas, g, y, i, v):
        ed = self.w.editor
        left, width = g
        director = self.director
        selected = i == self.monitor
        offset = self.w.timing.position("video", i, v.get("offset", 0.0))
        start = max(left, ed._t2x(offset, g))
        end = min(left + width, ed._t2x(offset + v["duration"], g))
        joins = [ed._t2x(offset + p["offset"] - v["offset"], g) for p in v.get("parts", [])[1:]]
        canvas.create_rectangle(left, y, left + width, y + self.lane_height, fill="#161a20", outline="#282e35")
        if end <= start:
            return
        canvas.create_rectangle(
            start + 1,
            y + 2,
            end,
            y + self.lane_height - 2,
            fill="#264b76" if selected else "#263446",
            outline="#f3c477"
            if ("video", i) in self.w.timing.preview
            else "#609ee9"
            if selected
            else "#394e67",
        )
        if director is not None:
            for a, b in director.lane.on_air(i, g):
                a, b = max(a, start + 2), min(b, end - 1)
                if b > a:
                    canvas.create_rectangle(a, y + 3, b, y + self.lane_height - 3, fill=shade(color(i), 0.6),
                                            outline="", tags="on-air")
        for x in joins:
            if start < x < end:
                canvas.create_line(x, y + 3, x, y + self.lane_height - 3, fill="#7fa3c9", dash=(2, 3))
        label = f"V{i + 1}   {'●  ' if selected else ''}{v['label']}"
        if offset:
            label = f"{offset:.3f} s  ·  {label}"
        if end - start > 40:
            canvas.create_text(
                start + 8,
                y + self.lane_height / 2,
                anchor="w",
                text=label[: max(3, int((end - start - 14) / 7))],
                fill="#e2edff" if selected or director is not None else "#aabdd3",
                font=("TkDefaultFont", 11, "bold"),
            )

    def close(self):
        if self.dialog:
            self.dialog.destroy()
            self.dialog = None

    def manage(self):
        if self.dialog:
            self.dialog.lift()
            return
        win = self.dialog = ctk.CTkToplevel(self.w.f, fg_color="#16191e")
        win.title("Pistas de la secuencia")
        win.geometry("900x460")
        win.minsize(860, 340)
        win.transient(self.w.f.winfo_toplevel())  # Stays in front, since its clips are dragged on the timeline.
        win.protocol("WM_DELETE_WINDOW", self.close)
        for keys in ("<Escape>", *(("<Command-w>", "<Command-W>") if self.w.editor.aqua else ("<Control-w>",))):
            win.bind(keys, lambda _e: self.close())
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=15, pady=14)
        ctk.CTkLabel(bar, text="Pistas de la secuencia", font=ctk.CTkFont(size=17, weight="bold")).pack(
            side="left"
        )
        episode = self.cameras.available
        for label, action in [("＋ Cámaras" if episode else "＋ Video", self.add_pictures),
                              ("＋ Audio", self.pick_audio), ("＋ Medios", self.pick)]:
            ctk.CTkButton(bar, text=label, width=90, height=28, command=action).pack(side="right", padx=3)
        ctk.CTkLabel(
            win,
            text="Arrastra los clips en el timeline o pulsa su tiempo de inicio. "
            + ("Al sincronizar, las voces transcritas no se mueven." if episode
               else "El audio de la cámara en monitor sirve de referencia."),
            text_color="#a6b3c5",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 8))
        body = ctk.CTkScrollableFrame(win, fg_color="#111317")
        body.pack(fill="both", expand=True, padx=14)
        rows = self.snapshot()
        if not rows and not self.empty:
            ctk.CTkLabel(body, text="Selecciona uno o varios archivos o crea pistas vacías.").pack(pady=52)
        for kind in ("video", "audio"):
            # A camera split across files is one line. Every control acts on all its files.
            lanes = seq.cameras(rows) if kind == "video" else [
                [i] for i, row in enumerate(rows) if row["kind"] == kind]
            for pos, lane in enumerate(lanes):
                i = min(lane, key=lambda n: seq.timing(rows[n])[0])
                r = rows[i]
                locked = any(rows[n].get("locked") for n in lane)
                line = ctk.CTkFrame(body, fg_color="#22272f")
                line.pack(fill="x", padx=3, pady=2)
                ctk.CTkLabel(
                    line,
                    text=("V" if kind == "video" else "A") + str(pos + 1),
                    width=40,
                    text_color="#80b7ff" if kind == "video" else "#69d7aa",
                ).pack(side="left", padx=3)
                more = f"  +{len(lane) - 1}" if len(lane) > 1 else ""
                name = ctk.CTkLabel(line, text=r["label"][:23 - len(more)] + more, width=190, anchor="w")
                name.pack(side="left", pady=7)
                toolbar_ui.Tooltip(name, "\n".join(rows[n]["path"] for n in lane))
                position = ctk.CTkButton(
                    line,
                    text=f"{seq.timing(r)[0]:.3f} s",
                    width=96,
                    height=24,
                    fg_color="#304052",
                    command=lambda n=i: self.w.timing.precise(n),
                )
                position.pack(side="left", padx=(0, 6))
                toolbar_ui.Tooltip(position, "Ajustar el inicio de esta pista en segundos.")
                if self.w.info.get("sequence"):
                    ctk.CTkButton(line, text="Desbloquear" if locked else "Bloquear", width=88,
                                  height=24, fg_color="#694338" if locked else "#39414c",
                                  command=lambda n=i: self.toggle(n, "locked")).pack(side="left", padx=3)
                    if len(lane) > 1 or r.get("group") is False:
                        ctk.CTkButton(line, text="Separar" if more else "Unir", width=70, height=24,
                                      fg_color="#39414c", state="disabled" if locked else "normal",
                                      command=lambda lane=lane: self.regroup(lane)).pack(side="left", padx=3)
                    paths = {rows[n]["path"] for n in lane}
                    if kind == "video" and any(a["kind"] == "audio" and a["path"] in paths for a in rows):
                        linked = r.get("linked", True)
                        ctk.CTkButton(line, text="Desvincular" if linked else "Vincular", width=88,
                                      height=24, fg_color="#39414c",
                                      command=lambda n=i: self.toggle(n, "linked")).pack(side="left", padx=3)
                if kind == "video":
                    on = pos == self.monitor
                    ctk.CTkButton(
                        line,
                        text="En monitor" if on else "Ver",
                        width=84,
                        height=24,
                        fg_color="#2c588a" if on else "#39414c",
                        command=lambda n=pos: self.switch(n),
                    ).pack(side="left")
                for text, other in [("Quitar", None), ("↓", pos + 1), ("↑", pos - 1)]:
                    valid = len(rows) > len(lane) if other is None else 0 <= other < len(lanes)
                    swap = lanes[other] if valid and other is not None else None
                    valid = valid and not locked and not any(rows[n].get("locked") for n in swap or ())
                    ctk.CTkButton(
                        line,
                        text=text,
                        width=62 if other is None else 34,
                        height=25,
                        fg_color="#343d49",
                        state="normal" if valid else "disabled",
                        command=lambda lane=lane, swap=swap: self.change(lane, swap),
                    ).pack(side="right", padx=3)
            count = self.empty.count(kind)
            if count:
                line = ctk.CTkFrame(body, fg_color="#22272f")
                line.pack(fill="x", padx=3, pady=2)
                ctk.CTkLabel(line, text=f"{kind.title()} · {count} sin archivo").pack(side="left", padx=10)
                ctk.CTkButton(
                    line, text="Quitar una", width=90, command=lambda k=kind: self.reserve(k, True)
                ).pack(side="right", padx=4)
                ctk.CTkButton(line, text="Elegir…", width=88,
                              command=self.add_pictures if kind == "video" else self.pick_audio).pack(
                    side="right", padx=4
                )
        foot = ctk.CTkFrame(win, fg_color="transparent")
        foot.pack(fill="x", padx=16, pady=12)
        ctk.CTkLabel(foot, text="Crear pista vacía", text_color="#a6b3c5").pack(side="left")
        for kind in ("audio", "video"):
            ctk.CTkButton(
                foot,
                text="＋ " + kind.title(),
                width=86,
                fg_color="#343d49",
                command=lambda k=kind: self.reserve(k),
            ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(foot, text="Listo", width=90, command=self.close).pack(side="right")
        win.after(120, lambda: win.lift() if self.dialog is win else None)

    def toggle(self, index, flag):
        w = self.w
        if not w.projects.ready() or not w.info or "sequence" not in w.info:
            return
        rows = self.snapshot()
        lane = w.timing.files(rows, index)
        if flag == "linked":
            value = not rows[index].get("linked", True)
            paths = {rows[i]["path"] for i in lane}
            for child in rows:
                if child["path"] in paths:
                    child["linked"] = value
        else:
            value = not any(rows[i].get("locked") for i in lane)
            for i in lane:
                rows[i]["locked"] = value
        before = w.info["sequence"]
        doc = dict(before, tracks=rows)
        w.info["sequence"] = doc
        try:
            if w.projects.current:
                if not w.projects.flush():
                    w.info["sequence"] = before
                    return
            else:
                atomic_write_json(w.info["path"], doc)
        except OSError as exc:
            w.info["sequence"] = before
            w.editor.status(str(exc))
            return
        self.close()
        self.manage()

    def change(self, lane, swap):
        """Remove a track or exchange it with its neighbour, with every file of a split camera."""
        rows = self.snapshot()
        if any(rows[i].get("locked") for i in [*lane, *(swap or ())]):
            self.w.editor.status("Desbloquea la pista antes de modificarla.")
            return
        if swap is None:
            rows = [row for i, row in enumerate(rows) if i not in lane]
        else:
            order = swap + lane if min(lane) < min(swap) else lane + swap
            moved = [rows[i] for i in order]
            for slot, row in zip(sorted(order), moved):
                rows[slot] = row
        self.add([], rows=rows)

    def regroup(self, lane):
        """Separate the files of a camera, or join again the ones that follow each other."""
        rows = self.snapshot()
        if len(lane) > 1:
            for i in lane:
                rows[i]["group"] = False
        else:
            known = self.w.info["_sources"]
            pictures = [r for r in rows if r["kind"] == "video"]
            for row in pictures:
                if row.get("group") is False:
                    del row["group"]
            before = len(seq.cameras(rows))
            seq.join_splits(rows, {r["path"]: known[r["path"]][0] for r in pictures}, {r["path"] for r in pictures})
            if len(seq.cameras(rows)) == before:
                self.w.editor.status("Solo se unen archivos de la misma cámara que empiezan donde acaba el anterior.")
                return
        self.add([], rows=rows)
