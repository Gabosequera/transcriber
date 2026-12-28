import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import media_sequence as seq
import project_store as ps
from editorial_io import atomic_write_json, explain, forget_project, keep_aside, read_json, watch_project


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = ps.Project(self.root / "Nuevo")
        self.project.create()

    def sound(self, name, sample):
        path = self.root / name
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(sample * 8000)
        return path

    def episode(self, *paths, known=True):
        """A saved session with those originals. Without `known`, as projects were saved before."""
        folder = self.project.new_folder()
        path = folder / "Secuencia.tseq"
        info = seq.compose(path, {"schema": seq.SCHEMA, "tracks": seq.collect(paths), "camera": 0})
        sources = {k: fp for k, (_, fp) in info["_sources"].items()} if known else None
        state = ps.snapshot(folder.name, info["sequence"], info["sequence_fp"], sources=sources)
        atomic_write_json(folder / "editorial/views/trims.json", {"cuts": [1]})
        self.project.save(state)
        return state

    def test_internal_session_stays_managed_if_manifest_is_lost(self):
        folder = self.project.new_folder()
        folder.mkdir()
        internal = folder / "Secuencia.tseq"
        internal.touch()
        legacy = self.root / "Secuencia.tseq"
        legacy.touch()
        self.assertIsNone(ps.sequence_owner(legacy))
        self.assertEqual(ps.sequence_owner(internal).root, self.project.root)
        self.project.file.unlink()
        self.assertEqual(ps.sequence_owner(internal).recovery, self.project.recovery)
        if os.name == "posix":
            alias = self.root / "enlace.tseq"
            alias.symlink_to(internal)
            self.assertEqual(ps.sequence_owner(alias).root, self.project.root)

    def test_empty_only_and_no_escape(self):
        with self.assertRaises(ValueError):
            self.project.create()
        for bad in ["../data", "a/b", "A" * 32]:
            with self.assertRaises(ValueError):
                self.project.folder(bad)
        with self.assertRaises(ValueError):
            self.project.duplicate(self.project.root / "nested", self.project.load())

    @unittest.skipUnless(os.name == "posix", "bloqueo local de carpeta")
    def test_directory_lock_survives_atomic_saves_reload_and_cancel(self):
        other = ps.Project(self.project.root)
        self.project.save(ps.snapshot(editor={"position": 1}))
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()
        reload = ps.Project.from_file(self.project.file)
        reload.reserve(self.project)
        reload.release()
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()
        reload.reserve(self.project)
        self.project.release()
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()
        reload.release()
        other.reserve()
        self.assertEqual(other.load()["editor"]["position"], 1)
        other.release()

    @unittest.skipUnless(os.name == "posix", "bloqueo local de carpeta")
    def test_every_save_is_refused_while_another_window_holds_the_returned_folder(self):
        # Copied to another disk and back: the same project in a different folder.
        shutil.copytree(self.project.root, self.root / "copia")
        shutil.rmtree(self.project.root)
        (self.root / "copia").rename(self.project.root)
        other = ps.Project(self.project.root)
        other.reserve()
        other.load()
        for position in (1, 2):
            with self.assertRaisesRegex(ValueError, "otra ventana"):
                self.project.save(ps.snapshot(editor={"position": position}))
        self.assertTrue(other.save(ps.snapshot(editor={"position": 9})))
        other.release()
        self.project.load()
        self.assertTrue(self.project.save(ps.snapshot(editor={"position": 3})))
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()

    @unittest.skipUnless(os.name == "posix", "bloqueo local de carpeta")
    def test_exit_without_cleanup_releases_directory(self):
        self.project.release()
        script = """
import os
import sys
import project_store
p = project_store.Project(sys.argv[1])
p.reserve()
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(self.project.root)], check=True, timeout=15)
        self.project.reserve()
        self.assertEqual(self.project.load(), self.project.last)

    def test_invalid_ui_or_revision_is_rejected_early(self):
        for state in [
            {"view": [1, 0]},
            {"other_view": {"view": [0, 0]}},
            {"other_view": {"view": [1, 2], "position": float("nan")}},
            {"other_view": {"view": [0, 5], "loop": [15, 3]}},
            {"other_view": []},
            {"options": {"model": "tiny"}},
            {"selection": [["V1"]]},
            {"clips": [{}]},
        ]:
            with self.assertRaises(ValueError):
                ps.snapshot(editor=state)
        with self.assertRaises(ValueError):
            ps.validate(dict(ps.snapshot(), edits={"../other.json": "x"}))

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_edits_only_changes_recover_without_overwriting_work(self):
        audio = self.root / "A.wav"
        with wave.open(str(audio), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(16000))
        folder = self.project.new_folder()
        path = folder / "Secuencia.tseq"
        doc = {"schema": seq.SCHEMA, "tracks": seq.collect([audio]), "camera": 0}
        info = seq.compose(path, doc)
        state = ps.snapshot(folder.name, info["sequence"], info["sequence_fp"])
        cut = "editorial/views/trims.json"
        atomic_write_json(folder / cut, {"cuts": [1]})
        self.project.save(state)
        atomic_write_json(folder / cut, {"cuts": [2]})
        self.assertTrue(self.project.save(state, automatic=True))
        self.assertFalse(self.project.save(state))
        revision = self.project.load(self.project.versions()[0])
        restored = Path(self.project.prepare(revision)["path"]).parent
        self.assertNotEqual(restored, folder)
        self.assertEqual(read_json(restored / cut), {"cuts": [1]})
        self.assertEqual(read_json(folder / cut), {"cuts": [2]})

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_latest_edit_backup_survives_lost_and_corrupt_sidecars(self):
        audio = self.root / "Voz.wav"
        with wave.open(str(audio), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(16000))
        folder = self.project.new_folder()
        doc = {"schema": seq.SCHEMA, "tracks": seq.collect([audio]), "camera": 0}
        info = seq.compose(folder / "Secuencia.tseq", doc)
        state = ps.snapshot(folder.name, info["sequence"], info["sequence_fp"])
        marks = "Secuencia.marcas.json"
        clips = "editorial/views/montaje.json"
        atomic_write_json(folder / marks, {"marks": [1]})
        atomic_write_json(folder / clips, {"clips": [2]})
        self.project.save(state)
        (folder / marks).unlink()
        fresh = ps.Project(self.project.root)
        _, warning = fresh.open_state(fresh.file)
        self.assertIn("Faltan", warning)
        _, warning = fresh.open_state(fresh.recovery)
        self.assertIn("Elegiste", warning)
        (folder / clips).write_text("{")
        recovered, warning = fresh.open_state(fresh.file)
        self.assertIn("No se pudo", warning)
        with self.assertRaises(ValueError):
            self.project.save(state)
        restored = Path(fresh.prepare(recovered)["path"]).parent
        self.assertNotEqual(restored, folder)
        self.assertEqual(read_json(restored / marks), {"marks": [1]})
        self.assertEqual(read_json(restored / clips), {"clips": [2]})
        self.assertEqual((folder / clips).read_text(), "{")
        self.assertFalse((folder / marks).exists())

    def test_a_project_from_a_newer_version_is_not_replaced_by_an_old_copy(self):
        for number in (1, 2):
            self.project.save(ps.snapshot(editor={"position": number}))
        newer = dict(read_json(self.project.file), schema="transcriptor-project/2")
        atomic_write_json(self.project.file, newer)
        with self.assertRaisesRegex(ps.NewerProject, "Actualiza la app"):
            ps.Project(self.project.root).open_state(self.project.file)
        atomic_write_json(self.project.recovery, newer)
        self.project.file.write_text("{")  # La copia más reciente también es de la versión nueva.
        with self.assertRaises(ps.NewerProject):
            ps.Project(self.project.root).open_state(self.project.file)
        atomic_write_json(self.project.recovery, dict(newer, schema="otra cosa"))
        self.assertIn("No se pudo leer", ps.Project(self.project.root).open_state(self.project.file)[1])

    def test_rotation_only_removes_generated_revisions(self):
        foreign = self.project.history / "revision-manual.json"
        foreign.write_text("respaldo personal")
        self.assertNotIn(foreign, self.project.versions())
        for i in range(ps.HISTORY + 1):
            self.project.save(ps.snapshot(editor={"position": i}))
        self.assertEqual(foreign.read_text(), "respaldo personal")

    @unittest.skipUnless(os.name == "posix", "the system stops FFmpeg with the app")
    def test_opening_clears_what_a_crash_left_half_exported(self):
        render = self.project.root / "Exports/Render"
        done, half = render / "podcast-1/001.mp4", render / ".podcast-abc/001.mp4"
        for path in (done, half):
            path.parent.mkdir()
            path.write_bytes(b"video")
        orphan, other = (subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(path)])
                         for path in (half, done))
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.addCleanup(orphan.kill)
        ps.Project(self.project.root).clear_unfinished()  # From another window, which has not reserved it.
        self.assertTrue(half.is_file())
        self.project.clear_unfinished()
        self.assertEqual([p.name for p in render.iterdir()], ["podcast-1"])
        self.assertTrue(done.is_file())
        self.assertLess(orphan.wait(5), 0)
        self.assertIsNone(other.poll())

    def test_a_clock_set_back_does_not_lose_the_new_versions(self):
        old = [ps.snapshot(editor={"position": i}) for i in range(ps.HISTORY + 1)]
        with patch.object(ps.time, "time_ns", return_value=ps.time.time_ns() + 40 * 86400 * 10**9):
            for state in old:
                self.project.save(state)
        self.assertEqual(len(self.project.versions()), ps.HISTORY)
        new = [ps.snapshot(editor={"position": 100 + i}) for i in range(3)]
        for state in new:
            self.project.save(state)
        versions = [self.project.load(p)["editor"]["position"] for p in self.project.versions()]
        self.assertEqual(versions[:4], [101, 100, ps.HISTORY, ps.HISTORY - 1])
        self.assertEqual(len(versions), ps.HISTORY)

    def test_autosaving_playback_does_not_consume_edit_history(self):
        saved = ps.snapshot(editor={"empty": ["audio"]})
        self.project.save(saved)
        history = self.project.versions()
        for time in range(1, 41):
            state = ps.snapshot(editor={"position": time, "view": [time, 8], "empty": ["audio"]})
            self.project.save(state, automatic=True)
        self.assertEqual(self.project.versions(), history)
        self.assertEqual(read_json(self.project.file), state)
        self.assertEqual(read_json(self.project.recovery), state)
        self.project.save(ps.snapshot(editor={"empty": ["video"]}), automatic=True)
        self.assertEqual(len(self.project.versions()), len(history) + 1)
        self.assertEqual(self.project.load(self.project.versions()[0]), state)

    def test_last_active_session_survives_missing_manifest(self):
        folder = self.project.new_folder()
        row = {"path": str(self.root / "absent.mp4"), "kind": "video", "stream": 0, "label": "V1"}
        state = ps.snapshot(folder.name, {"schema": seq.SCHEMA, "camera": 0, "tracks": [row]},
                            {"size": 1, "hash_muestreado": "a", "inventario_sha256": "b"})
        self.project.save(state, automatic=True)
        self.project.file.unlink()
        fresh = ps.Project.from_file(self.project.recovery)
        with self.assertRaises(OSError):
            fresh.load()
        self.assertEqual(fresh.load_recovery(), state)
        fresh.save(state)
        self.assertEqual(fresh.load(), state)
        malformed = read_json(fresh.file)
        malformed["sequence"]["tracks"][0]["offset"] = "ayer"
        atomic_write_json(fresh.file, malformed)
        with self.assertRaises(ValueError):
            fresh.load()
        self.assertEqual(fresh.load_recovery(), state)
        self.project.recovery.write_text("{")
        self.project.file.write_text("{")
        self.assertIsNone(ps.Project(self.project.root).load_recovery()["active"])
        with self.assertRaises(ValueError):
            ps.Project.from_file(self.root / "Actual.transcriptor")

    def test_versions_recover_after_truncation(self):
        for position in range(20):
            state = ps.snapshot(editor={"position": position})
            self.assertTrue(self.project.save(state))
            self.assertFalse(self.project.save(state))
        self.assertEqual(len(self.project.versions()), ps.HISTORY)
        self.project.file.write_text("{")
        recovered = ps.Project(self.project.root)
        with self.assertRaises(ValueError):
            recovered.load()
        previous = recovered.load(recovered.versions()[0])
        self.assertEqual(previous["editor"]["position"], 18)
        recovered.save(previous)
        self.assertEqual(self.project.load(), previous)

    def test_external_edit_and_failed_save_do_not_overwrite(self):
        original = self.project.load()
        state = ps.snapshot(editor={"position": 2})
        with (
            patch("project_store.atomic_write_json", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            self.project.save(state)
        self.assertEqual(read_json(self.project.file), original)
        atomic_write_json(self.project.file, ps.snapshot(editor={"position": 1}))
        with self.assertRaises(ValueError):
            self.project.save(state)
        self.assertEqual(self.project.load()["editor"]["position"], 1)

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_cached_move_relocation_and_independent_copy(self):
        def audio(path, sample):
            with wave.open(str(path), "wb") as f:
                f.setparams((1, 2, 8000, 0, "NONE", ""))
                f.writeframes(sample * 8000)

        a = self.root / "A.wav"
        b = self.root / "B.wav"
        audio(a, b"\x01\x00")
        folder = self.project.new_folder()
        path = folder / "Secuencia.tseq"
        doc = {"schema": seq.SCHEMA, "tracks": seq.collect([a]), "camera": 0}
        info = seq.compose(path, doc)
        doc["tracks"][0].update(offset=1.25, sample=[1.5, 2], mute=True, label="Ana")
        with patch("medios.inspeccionar", side_effect=AssertionError):
            changed = seq.compose(path, doc, cached=info)
        self.assertEqual(info["duracion"], 1)
        self.assertEqual(changed["duracion"], 2.25)
        state = ps.snapshot(
            folder.name, changed["sequence"], changed["sequence_fp"], {"view": [1, 1]}
        )
        self.project.save(state)
        a.rename(b)
        with self.assertRaises(ValueError):
            self.project.prepare(state)
        recovered = self.project.prepare(state, {str(a): str(b)})
        self.assertEqual(recovered["sequence"]["tracks"][0]["sample"], [1.5, 2])
        self.assertEqual(seq.read(path)["tracks"][0]["path"], str(b))
        audio(b, b"\x00\x02")
        with self.assertRaises(ValueError):
            self.project.prepare(state, {str(a): str(b)})
        atomic_write_json(folder / "editorial/views/trims.json", {"cuts": []})
        atomic_write_json(self.project.root / "AI/agente/encargo.json", {})
        atomic_write_json(self.project.root / "AI/codex/x/agente", {})
        other = self.project.duplicate(self.root / "Copia", state)
        self.assertFalse((other.root / "AI/agente").exists())  # El encargo sigue siendo del original.
        self.assertTrue((other.root / "AI/codex/x/agente").exists())
        self.assertEqual(other.load(), state)
        self.assertTrue(
            (other.folder(folder.name) / "editorial/views/trims.json").exists()
        )
        self.assertFalse(list(other.root.rglob("*.wav")))

    def test_nothing_recreates_the_folder_of_a_project_that_was_moved(self):
        views = self.project.new_folder() / "editorial/views"
        atomic_write_json(views / "trims.json", {"cuts": []})
        watch_project(self.project.file)
        self.addCleanup(forget_project, self.project.file)
        moved = self.root / "Movido"
        self.project.root.rename(moved)
        self.assertTrue(self.project.gone)
        for write in (lambda: atomic_write_json(views / "trims.json", {"cuts": [1]}),
                      lambda: atomic_write_json(self.project.root / "AI/flujo.json", {}),
                      lambda: self.project.save(self.project.last)):
            with self.assertRaisesRegex(OSError, "No se encuentra la carpeta del proyecto «Nuevo»"):
                write()
        self.assertFalse(self.project.root.exists())
        # Something else left an empty folder there. It is still not the project.
        views.mkdir(parents=True)
        with self.assertRaises(OSError):
            atomic_write_json(views / "trims.json", {"cuts": [1]})
        self.assertTrue(self.project.gone)
        shutil.rmtree(self.project.root)
        atomic_write_json(self.root / "Otra/cosa.json", {})
        moved.rename(self.project.root)
        self.assertFalse(self.project.gone)
        atomic_write_json(views / "trims.json", {"cuts": [2]})
        self.assertEqual(read_json(views / "trims.json"), {"cuts": [2]})

    def test_a_new_project_can_take_the_place_of_one_that_was_moved(self):
        watch_project(self.project.file)
        self.addCleanup(forget_project, self.project.file)
        self.project.root.rename(self.root / "Movido")
        other = ps.Project(self.project.root)
        other.create()
        self.assertEqual(other.load(), ps.snapshot())

    @unittest.skipUnless(os.name == "posix", "bloqueo local de carpeta")
    def test_a_moved_project_is_still_ours_and_keeps_its_lock(self):
        moved = self.root / "Movido"
        self.project.root.rename(moved)
        if sys.platform == "darwin":
            self.assertEqual(self.project.moved, moved)
        here, other = ps.Project(moved), ps.Project(moved)
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()
        here.reserve(self.project)
        self.project.release()
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            other.reserve()
        here.release()

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_changed_original_is_named(self):
        a, b = self.sound("A.wav", b"\x01\x00"), self.sound("B.wav", b"\x02\x00")
        date = os.stat(b)
        good = self.root / "bueno.wav"
        shutil.copy2(b, good)
        for known in (True, False):
            state = self.episode(a, b, known=known)
            self.sound("B.wav", b"\x00\x07")
            if known:  # A replacement with the date of the original.
                os.utime(b, ns=(date.st_atime_ns, date.st_mtime_ns))
            with self.assertRaises(ps.ChangedMedia) as caught:
                self.project.prepare(state)
            self.assertEqual(caught.exception.paths, [str(b)])
            self.assertIn("B.wav", str(caught.exception))
            with self.assertRaises(ps.ChangedMedia) as caught:
                self.project.prepare(state, {str(b): str(a)})
            self.assertEqual(caught.exception.paths, [str(b)])
            b.write_bytes(b"RIFF")
            with self.assertRaises(ps.ChangedMedia) as caught:
                self.project.prepare(state)
            self.assertEqual(caught.exception.paths, [str(b)])
            info = self.project.prepare(state, {str(b): str(good)})
            self.assertEqual([r["path"] for r in info["sequence"]["tracks"]], [str(a), str(good)])
            shutil.copy2(good, b)
        # Nothing tells which one of an older project it is: all of them are named.
        self.sound("B.wav", b"\x00\x07")
        os.utime(b, ns=(date.st_atime_ns, date.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "A.wav, B.wav"):
            self.project.prepare(state)

    @unittest.skipUnless(shutil.which("ffprobe") and os.name == "posix", "ffprobe")
    def test_without_ffmpeg_no_original_takes_the_blame(self):
        a = self.sound("A.wav", b"\x01\x00")
        state, tools = self.episode(a), self.root / "herramientas"
        tools.mkdir()
        for program in (None, "kill -ABRT $$", "exit 127"):  # No está, le falta una biblioteca, no se puede lanzar.
            if program:
                (tools / "ffprobe").write_text(f"#!/bin/sh\n{program}\n")
                (tools / "ffprobe").chmod(0o755)
            with self.subTest(program), patch.dict(os.environ, PATH=str(tools)):
                with self.assertRaisesRegex(RuntimeError, "^FFmpeg falta o no funciona"):
                    self.project.prepare(state)
                with self.assertRaisesRegex(RuntimeError, "^FFmpeg falta o no funciona"):
                    seq.collect([a], rejected=[])
        a.write_bytes(b"RIFF")  # Con FFmpeg, el problema sí es del archivo.
        rejected = []
        self.assertEqual(seq.collect([a], rejected=rejected), [])
        self.assertEqual([row["label"] for row in rejected], ["A"])

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_an_older_project_is_not_changed_just_by_opening_it(self):
        state = self.episode(self.sound("A.wav", b"\x01\x00"), known=False)
        info = self.project.prepare(state)
        known = dict(state, sources={k: fp for k, (_, fp) in info["_sources"].items()})
        with patch("project_store.atomic_write_json", side_effect=PermissionError(13, "Permission denied", "x")):
            self.assertFalse(self.project.save(known))
        self.assertTrue(self.project.save(dict(known, editor={"position": 1})))
        self.assertEqual(self.project.load()["sources"], known["sources"])

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe")
    def test_failed_copy_leaves_nothing_behind(self):
        state = self.episode(self.sound("A.wav", b"\x01\x00"))
        target = self.root / "Copia"
        with patch("shutil.copyfile", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(ValueError, "espacio"):
                self.project.duplicate(target, state)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.project.duplicate(target, state).load(), state)

    @unittest.skipUnless(os.name == "posix" and os.getuid() and shutil.which("ffprobe"), "permisos y ffprobe")
    def test_copy_of_a_read_only_project_can_be_edited(self):
        state = self.episode(self.sound("A.wav", b"\x01\x00"))
        work = self.project.folder(state["active"])
        parts = [work, *work.rglob("*")]
        modes = [p.stat().st_mode for p in parts]
        for p in parts:
            p.chmod(p.stat().st_mode & ~0o222)
        self.addCleanup(lambda: [p.chmod(m) for p, m in zip(parts, modes)])
        other = self.project.duplicate(self.root / "Copia", state)
        cuts = other.folder(state["active"]) / "editorial/views/trims.json"
        atomic_write_json(cuts, {"cuts": [2]})
        self.assertEqual(read_json(cuts), {"cuts": [2]})

    def test_an_unreadable_file_is_copied_aside_once_and_stays_in_place(self):
        path = self.root / "montaje.json"
        self.assertEqual(keep_aside(path), "")
        path.write_text("{roto")
        name = keep_aside(path)
        self.assertRegex(name, r"^montaje-dañado-\d{8}-\d{6}\.json$")
        with patch("time.strftime", return_value="20990101-000000"):
            self.assertEqual(keep_aside(path), name)  # Volver a intentarlo no deja otra copia.
            path.write_text("{otro")
            self.assertEqual(keep_aside(path), "montaje-dañado-20990101-000000.json")
        self.assertEqual([p.read_text() for p in (path, self.root / name)], ["{otro", "{roto"])

    def test_file_errors_are_told_in_spanish(self):
        path = "/Episodio/Autosave/x.json"
        self.assertEqual(explain(OSError(28, "No space left on device", path)), "No queda espacio en el disco.")
        self.assertEqual(explain(FileNotFoundError(2, "No such file or directory", path)), "No se encuentra «x.json».")
        self.assertIn("«Autosave»", explain(PermissionError(13, "Permission denied", path)))
        # Con una carpeta sin permiso el error la nombra a ella, y no a lo que lleva dentro.
        self.assertIn(f"«{self.root.name}»", explain(PermissionError(13, "Permission denied", str(self.root))))
        self.assertEqual(explain(ValueError("Elige otra carpeta.")), "Elige otra carpeta.")
        self.assertEqual(explain(FileNotFoundError("No se encuentra la carpeta.")), "No se encuentra la carpeta.")
