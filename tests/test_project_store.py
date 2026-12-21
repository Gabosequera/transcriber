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
from editorial_io import atomic_write_json, read_json


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = ps.Project(self.root / "Nuevo")
        self.project.create()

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

    def test_rotation_only_removes_generated_revisions(self):
        foreign = self.project.history / "revision-manual.json"
        foreign.write_text("respaldo personal")
        self.assertNotIn(foreign, self.project.versions())
        for i in range(ps.HISTORY + 1):
            self.project.save(ps.snapshot(editor={"position": i}))
        self.assertEqual(foreign.read_text(), "respaldo personal")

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
        other = self.project.duplicate(self.root / "Copia", state)
        self.assertEqual(other.load(), state)
        self.assertTrue(
            (other.folder(folder.name) / "editorial/views/trims.json").exists()
        )
        self.assertFalse(list(other.root.rglob("*.wav")))
