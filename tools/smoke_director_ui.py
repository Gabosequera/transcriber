"""Ensayo del director de cámaras en la app real: conexiones, reproducción, recortes, deshacer y exportación.

Usa medios generados y una transcripción inventada. No necesita modelos ni conexión."""

from __future__ import annotations

import multiprocessing
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app_paths
import editorial_angles as angles
import editorial_master
import editorial_trims
import hardware
import media_sequence
import medios
import project_store
from editorial_io import atomic_write_json

LENGTH = 60
COLORS = ("red", "blue", "lime")  # One solid colour per camera, so a frame tells which one is on air.
# Ana, Bruno, both at once, a short "sí" from Bruno inside Ana's turn, and Bruno again.
SPEECH = {"A": [(1, 12), (24, 32), (34, 48)], "B": [(12.5, 32), (40, 40.4), (49, 58)]}


def media(root):
    def run(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, timeout=60, **medios.flags_subprocess())

    rows = []
    for i, color in enumerate(COLORS):
        path = root / f"Camara {i + 1}.mov"
        run("-f", "lavfi", "-i", f"color={color}:size=320x180:rate=30000/1001:duration={LENGTH}",
            "-c:v", "libx264", "-g", "15", "-pix_fmt", "yuv420p", str(path))
        rows.append({"kind": "video", "path": str(path), "stream": 0, "label": path.stem})
    for i, name in enumerate(("Ana", "Bruno")):
        path = root / f"{name}.wav"
        run("-f", "lavfi", "-i", f"sine=frequency={330 + 110 * i}:sample_rate=48000:duration={LENGTH}", str(path))
        rows.append({"kind": "audio", "path": str(path), "stream": 0, "label": name})
    return rows


def transcript(info, folder, letters="AB"):
    """A master with one word every 300 ms of speech. `letters` are the tracks of Ana and Bruno."""
    tracks = []
    for tid, i in sorted(zip(letters, range(2))):
        runs = SPEECH["AB"[i]]
        words, turns = [], []
        for a, b in runs:
            first = len(words)
            t = a
            while t < b - 0.05:
                words.append({"start": t, "end": min(b, t + 0.28), "word": "habla", "speaker_id": "MIC"})
                t += 0.3
            turns.append({"start": a, "end": b, "text": "habla", "speaker_id": "MIC",
                          "word_indices": list(range(first, len(words)))})
        files = {}
        for name, value in (("words", words), ("utterances", turns)):
            files[name + "_path"] = str(atomic_write_json(folder / f"{tid}.{name}.json", value) or
                                        folder / f"{tid}.{name}.json")
        tracks.append(dict(files, track_id=tid, stream_index=i, label=info["pistas"][i]["titulo"], focus=True))
    return editorial_master.build_master(media=info, tracks=tracks, project_name="Secuencia",
                                         fingerprint=info["sequence_fp"], transcription={"model": "ensayo"})


def create(root):
    """A project already transcribed, as it is after adding the cameras."""
    project = project_store.Project(root / "Episodio")
    project.create()
    folder = project.new_folder()
    info = media_sequence.compose(folder / "Secuencia.tseq", {
        "schema": media_sequence.SCHEMA, "tracks": media(root), "camera": 0, "embeddings": True, "empty": [],
        "program": float(LENGTH)})
    atomic_write_json(info["path"], info["sequence"])
    editorial_master.write_package(folder / "editorial", transcript(info, root / "borrador"))
    project.save(project_store.snapshot(folder.name, info["sequence"], info["sequence_fp"], {}))
    project.release()
    return project.file


def session(root, manifest, phase, shot=None):
    app_paths.STATE_DIR = root / "state"
    app_paths.LOGS_DIR = root / "logs"
    hardware._CONFIG = root / "config.json"
    from app import App

    app = App()
    w = app.automatico
    ed = w.editor
    failures = []
    app.report_callback_exception = lambda *args: failures.append("".join(traceback.format_exception(*args)))

    def ready(condition=lambda: True, seconds=45):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.update()
            if failures:
                raise AssertionError(failures[0])
            if (not w.sources.loading and not w.projects.pending and not w.processing
                    and not (w.worker and w.worker.is_alive()) and condition()):
                return
            time.sleep(0.01)
        raise AssertionError(w.log.get("end-12l", "end"))

    def color():
        """Camera on the monitor, read from the pixels."""
        if ed._frame_pil is None:
            return None
        r, g, b = ed._frame_pil.convert("RGB").getpixel((5, 5))
        return max(range(3), key=lambda i: (r, b, g)[i])

    def look(t, camera):
        ed._set_playhead(t)
        ready(lambda: color() == camera, 10)

    def capture(name):
        if shot:
            app.update()
            shot(app, w, name)

    try:
        w.projects.open(manifest)
        ready(lambda: w.result and w.voices.review and len(ed._envs) == 2)
        director = w.angles
        assert director.available and w.angles_button.winfo_ismapped()
        if phase == "new":
            assert director.doc is None and not director.active and not director.lane.lanes()
            look(20, 0)  # Without decisions the monitor shows the camera of always.
            plain = root / "plain.xml"
            export(w, ready, plain)
            assert director.ensure()["cameras"] == [["A-MIC"], ["B-MIC"], ["A-MIC", "B-MIC"]]
            w.angles_button.invoke()
            ready()
            assert director.window and director.doc is None
            capture("propuesta")
            director.change("usar las propuestas", dict(director.ensure(), variety=False))
            ready()
            assert director.active and w.angles_button.cget("text") == "Cámaras · auto"
            assert "activada en sus planos" in w.inspector.export.sequence.cget("text")
            assert director.lane.lanes()
            for t, camera in ((5, 0), (18, 1), (28, 2), (40.2, 0), (55, 1)):
                assert director.camera(t) == camera, (t, director.track.shots)
                look(t, camera)
            capture("activo")
            playback(w, ready, color)
            # Without a shared camera, two people at once keep the current shot.
            director.change("desconectar", angles.with_voice(director.ensure(), 2, "A-MIC", False))
            assert director.camera(28) in (0, 1)
            assert ed.ejecutar("edit.undo") and director.camera(28) == 2
            assert ed.ejecutar("edit.redo") and director.camera(28) != 2
            assert ed.ejecutar("edit.undo")
            director.fix([(16, 20, 0)], "elegir cámara")
            assert director.camera(18) == 0
            look(18, 0)
            # Looking at one camera does not change what is exported.
            shots = director.frozen()
            w.sources.switch(2)
            director.set_follow(False)
            look(5, 2)
            assert director.frozen() == shots
            director.set_follow(True)
            look(5, 0)
            director.lane.selected = 18.0  # Delete belongs to the selected shot, not to what is behind it.
            fixes, position = director.doc["fixes"], ed.t_play
            assert ed.ejecutar("edit.delete") and director.doc["fixes"] == fixes and ed.t_play == position
            assert ed.ejecutar("edit.deselect") and director.lane.chosen() is None
            cut(w)
            assert director.track.shots[-1].t_fin == LENGTH
            target = root / "episodio.xml"
            export(w, ready, target)
            check(target, plain, director, w)
            w.set_mode("montage")
            w.montage.add_range(26, 30, label="Los dos")
            look(1, 2)
            w.montage.select([w.montage.doc["clips"][0]["clip_id"]])
            w.montage.assign_camera(1)  # A clip with its own camera ignores the director.
            look(1, 1)
            assert director.window._air == 1, "La ventana marca una cámara que no está en el monitor"
            w.montage.assign_camera(None)
            w.montage.add_range(48.5, 54, label="Un destello de Ana")
            look(4.1, 1)  # The clip opens on Bruno, although the shot of Ana has not finished in Fuente.
            w.montage.add_range(34.2, 35.8, label="Ana, recortada en Fuente")
            # Montaje may use what the trims of Fuente remove, so it decides with its own clips.
            assert director.cuts == [(0.0, 26), (30, 34.2), (35.8, 48.5), (54, 60.0)], director.cuts
            assert director.camera(35) in (0, 2)
            w.set_mode("source")
            rename(w, director)
            look(55, 1)  # Not the camera of the sequence, which is the third one by now.
            assert w.projects.save()
        else:
            assert director.doc["fixes"] == [{"t_ini": 16, "t_fin": 20, "camera": 0}]
            assert [row["label"] for row in director.voices] == ["Ana Ruiz", "Bruno"]
            assert director.active and ed.t_play == 55
            ready(lambda: color() == 1, 10)  # The first picture after opening is already the right one.
            look(18, 0)
            look(28, 2)
            w.inspector.select("Salida")
            w._format_changed("H.264 (compatible)")
            w.trim_export_button.invoke()
            ready(lambda: w._export_child is not None, 120)
            render(w, director)
            process_again(w, director, ready, root / "borrador")
        assert not failures, failures
    finally:
        w.cerrar()
        app.destroy()


def rename(w, director):
    """A person keeps the cameras when the name changes, and also when it is undone."""
    before, shots = director.doc["cameras"], director.frozen()
    with patch("project_ui.Prompt", lambda *_, read: SimpleNamespace(ask=lambda: read("Ana Ruiz"))):
        w.voices.rename("A-MIC")
    who = director.voices[0]
    assert (who["label"], who["id"]) != ("Ana", "A-MIC") and director.doc["cameras"][0] == [who["id"]]
    assert director.frozen() == shots
    assert w.editor.ejecutar("edit.undo") and director.doc["cameras"] == before and director.frozen() == shots
    assert w.editor.ejecutar("edit.redo") and director.doc["cameras"][0] == [who["id"]]
    assert director.frozen() == shots


def process_again(w, director, ready, folder):
    """Processing the tracks in another order gives each person the id of the other. The cameras stay."""
    shots = [shot[:3] for shot in director.frozen()]
    master = w.layers.store.master
    editorial_master.write_package(w._master_path().parent, transcript(w.info, folder, "BA"))
    w._load_trims_async()
    ready(lambda: w.layers.store.master is not master and w.voices.review and w.trims)
    assert [(row["id"], row["label"]) for row in director.voices] == [("A-MIC", "Bruno"), ("B-MIC", "Ana")]
    assert [set(seen) for seen in director.doc["cameras"]] == [{"B-MIC"}, {"A-MIC"}, {"A-MIC", "B-MIC"}]
    assert [shot[:3] for shot in director.frozen()] == shots


def cut(w):
    doc = editorial_trims.new_document(w.fingerprint, w.info["duracion"])
    editorial_trims.add_cut(doc, 6, 9)
    editorial_trims.add_cut(doc, 28, 36)
    w.trims_path = w.layers.store.root / "views/trims.json"
    w.codex._commit_cuts(doc, "recortar")


def playback(w, ready, color):
    """Cross two camera changes. The sound starts once and the picture follows."""
    ed, director = w.editor, w.angles
    starts = []
    play = ed.repro.play

    def count(*args, **kwargs):
        starts.append(args)
        return play(*args, **kwargs)

    first = director.track.between(10, 14)[-1].t_ini
    ed.repro.play = count
    seen = []
    try:
        director.close()
        ed._play(desde=first - 2)
        ready(lambda: ed.t_play > first - 1.5, 20)
        w.angles_button.invoke()  # The window opens in the middle of the playback and does not stop it.
        assert director.window
        ready(lambda: (seen.append((ed.t_play, color())), ed.t_play > first + 1)[1], 20)
        assert director.window and director.window._air == 1
        before = dict(w.info)
        w.sources.switch(2)  # Looking at one camera changes neither the sound nor what is exported.
        ready(lambda: color() == 2, 10)
        assert w.info == before and w.sources.monitor == 2 and director.active
        director.set_follow(True)
        ready(lambda: color() == 1, 10)
    finally:
        ed.repro.play = play
        ed._stop_preview()
        ed.repro.stop()
    assert len(starts) == 1, "La reproducción reinició el audio al cambiar de cámara."
    assert w.sources.monitor is None
    late = [t for t, camera in seen if t > first + 0.5 and camera != 1]
    assert not late and any(camera == 0 for _, camera in seen), (first, late[:5])


def export(w, ready, target):
    with patch("project_ui.filedialog.asksaveasfilename", return_value=str(target)):
        w.exchange_buttons[".xml"].invoke()
    ready(lambda: target.is_file() and w.exchange_buttons[".xml"].cget("state") == "normal")


def clips(path, kind):
    tracks = ET.parse(path).findall(f"./sequence/media/{kind}/track")
    return [[(int(c.findtext("start")), int(c.findtext("end")), c.findtext("enabled") == "TRUE")
             for c in track.findall("clipitem")] for track in tracks]


def check(target, plain, director, w):
    """Exactly one camera on air in every frame, the one the director chose, and whole microphones."""
    fps = 30000 / 1001
    kept = editorial_trims.kept_segments(w._skip_intervals, 0, LENGTH, min_keep=0)
    sound, picture = clips(target, "audio"), clips(target, "video")
    assert len(sound) == 2 and len(picture) == 3 and all(len(track) == len(kept) for track in sound), sound
    assert all(len(track) == 1 for track in clips(plain, "video"))
    end, at = max(c[1] for c in sound[0]), 0.0
    chosen = []
    for a, b in kept:
        chosen.append((at, a, b))
        at += b - a
    for frame in range(end):
        on = [i for i, track in enumerate(picture) for a, b, enabled in track if enabled and a <= frame < b]
        assert len(on) == 1, (frame, on)
        t = (frame + 0.5) / fps
        at, a, _ = next(row for row in reversed(chosen) if row[0] <= t)
        nearby = {director.camera(a + t - at + shift) for shift in (-0.05, 0, 0.05)}
        assert on[0] in nearby, (frame, on, nearby)


def render(w, director):
    movie, _ = w._export_child
    kept = editorial_trims.kept_segments(w._skip_intervals, 0, LENGTH, min_keep=0)
    info = medios.inspeccionar(movie)
    assert len(info["pistas"]) == 2 and abs(info["duracion"] - sum(b - a for a, b in kept)) < 0.1
    at = 0.0
    for a, b in kept:
        for x, y, camera in angles.split(director.track.shots, a, b):
            for t in (x + 0.1, (x + y) / 2, y - 0.1):
                pixel = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-ss", str(at + t - a), "-i", str(movie), "-frames:v", "1", "-vf",
                     "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=20, **medios.flags_subprocess())
                r, g, blue = pixel
                assert max(range(3), key=lambda i: (r, blue, g)[i]) == camera, (t, camera, tuple(pixel))
        at += b - a


def main():
    with tempfile.TemporaryDirectory(prefix="transcriptor-camaras-") as tmp:
        root = Path(tmp).resolve()
        manifest = create(root)
        for phase in ("new", "reopen"):
            child = multiprocessing.get_context("spawn").Process(target=session, args=(root, manifest, phase))
            child.start()
            child.join(180)
            if child.is_alive():
                child.terminate()
                child.join()
                raise TimeoutError("La ventana de prueba no terminó a tiempo.")
            assert child.exitcode == 0
    print("CÁMARAS OK · propuesta, monitor, reproducción continua, corrección, deshacer, XML, montaje y render")


if __name__ == "__main__":
    main()
