"""Linked imports, stream selection and playback against real local files."""

import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

import media_sequence as sequence
import medios
import premiere_json


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
class SequenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b = self.root / "Mic A.wav", self.root / "Mic B.wav"
        for number, path in enumerate((self.a, self.b), 1):
            with wave.open(str(path), "wb") as file:
                file.setparams((1, 2, 8000, 0, "NONE", ""))
                file.writeframes(bytes([0, number]) * 8000 * number)

    def test_additive_and_batch_import_keep_streams_and_prior_revision(self):
        first = sequence.collect([self.a])
        first[0].update(label="Locutor", solo=True)
        old_path, old = sequence.publish(first, self.root, "Secuencia")
        rows = sequence.collect([self.a, self.b], sequence.tracks(old))
        self.assertEqual([r["label"] for r in rows], ["Locutor", "Mic B"])
        self.assertTrue(rows[0]["solo"])
        self.assertEqual(len(sequence.read(old_path)["tracks"]), 1)
        path, info = sequence.publish(rows, self.root, "Secuencia")
        self.assertNotEqual(path, old_path)
        self.assertEqual(sequence.audio_refs(path), [(str(self.a), 0), (str(self.b), 0)])
        self.assertEqual([p["idx"] for p in info["pistas"]], [0, 1])
        self.assertEqual(info["duracion"], 2)
        self.assertNotEqual(medios.fingerprint(path), medios.fingerprint(old_path))
        with self.assertRaisesRegex(ValueError, "ya están"):
            sequence.collect([self.a], rows)
        with self.assertRaises(ValueError):
            sequence.collect([self.a], rows, "video")

    def test_selection_and_empty_tracks_do_not_change_media_identity(self):
        rows = sequence.collect([self.a, self.b])
        path, info = sequence.publish(rows, self.root, "Secuencia", empty=["video"])
        doc = sequence.read(path)
        doc["tracks"][0].update(voice=False, mute=True, label="A")
        doc["empty"].append("audio")
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(medios.fingerprint(path), info["sequence_fp"])
        self.assertEqual(len(medios.inspeccionar(path)["pistas"]), 2)
        doc["camera"] = 4
        path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cámara"):
            sequence.read(path)

    def test_short_solo_plays_silence_until_end(self):
        path, info = sequence.publish(sequence.collect([self.a, self.b]), self.root, "Secuencia")
        for start in (0.5, 1.5):
            raw = subprocess.check_output(
                medios.comando_mezcla(path, [0], start), **medios.flags_subprocess()
            )
            with wave.open(io.BytesIO(raw), "rb") as f:
                data = f.readframes(96000)
            self.assertEqual(len(data), int((info["duracion"] - start) * 96000))
            self.assertEqual(data[-1000:], bytes(1000))
        out = self.root / "extracted.flac"
        medios.extraer_pista(path, info["pistas"][1], out, mono=True, sample_rate=8000)
        self.assertEqual(medios.inspeccionar(out)["duracion"], 2)

    def test_a_proposal_is_worth_the_same_with_the_disk_of_the_originals_disconnected(self):
        path, _ = sequence.publish(sequence.collect([self.a, self.b]), self.root, "Secuencia")
        master = {"media": {"path": str(path), "duration": 2.0}, "conversation": {"utterances": []}, "tracks": {}}
        plan = premiere_json.podcast(master, {"cuts": [], "duration": 2.0}, 1, allow_empty=True)
        self.a.unlink()
        self.assertEqual(premiere_json.podcast(master, {"cuts": [], "duration": 2.0}, 1, allow_empty=True), plan)
        self.assertEqual(plan["source_name"], "Mic A.wav")
        with self.assertRaisesRegex(ValueError, "No se encuentra un original válido en .*Mic A.wav"):
            sequence.read(path)

    def test_a_damaged_recording_does_not_stall_its_extraction(self):
        """FFmpeg complains about every unreadable piece, and that can be more than a pipe holds."""
        info = medios.inspeccionar(self.a)
        launch, started, result = medios._popen, [], []
        noisy = "import sys; sys.stderr.write('ilegible\\n' * 50000); print('out_time_us=1'); sys.exit(1)"

        def ffmpeg(command, **options):
            started.append(launch([sys.executable, "-c", noisy], **options))
            return started[-1]

        def extract():
            try:
                medios.extraer_pista(self.a, info["pistas"][0], self.root / "damaged.flac")
            except RuntimeError as error:
                result.append(str(error))

        with mock.patch.object(medios, "_popen", ffmpeg):
            worker = threading.Thread(target=extract, daemon=True)
            worker.start()
            worker.join(20)
        stuck = worker.is_alive()
        if stuck:
            started[0].kill()
            worker.join(5)
        self.assertFalse(stuck)
        self.assertRegex(result[0], "ffmpeg falló.*«Mic A.wav».*ilegible")

    def test_the_mix_keeps_its_clock_before_and_after_a_late_microphone(self):
        rows = sequence.collect([self.a, self.b])
        sequence.retime(rows[1], 0.5, 1.0)
        path, _ = sequence.publish(rows, self.root, "Secuencia")
        for start in (0.0, 0.7):
            raw = subprocess.check_output(medios.comando_mezcla(path, [0, 1], start), **medios.flags_subprocess())
            with wave.open(io.BytesIO(raw), "rb") as f:
                self.assertEqual(f.getframerate(), 48000, start)

    def test_add_picture_and_sound_from_same_file_independently(self):
        cam = self.root / "Cámara.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=blue:size=64x48:duration=1",
                "-i",
                str(self.a),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-map",
                "1:a",
                "-c:v",
                "ffv1",
                "-c:a",
                "copy",
                str(cam),
            ],
            check=True,
            **medios.flags_subprocess(),
        )
        rows = sequence.collect([cam], kind="video")
        self.assertEqual([r["kind"] for r in rows], ["video"])
        rows = sequence.collect([cam], rows, kind="audio")
        path, info = sequence.publish(rows, self.root, "Secuencia")
        self.assertGreater(medios.frame_preview(path, 0.2, info).getpixel((2, 2))[2], 200)
        self.assertEqual(sequence.audio_refs(path), [(str(cam), 0), (str(cam), 1)])
        cmd = sequence.export_inputs(info, 0, 1)
        self.assertEqual(cmd.count("-i"), 1)
        self.assertEqual(cmd[-6:], ["-map", "0:v:0", "-map", "0:a:0", "-map", "0:a:1"])

    def test_repeated_source_time_switches_angle_and_keeps_ntsc_rate(self):
        import podcast_export as export

        red, blue = self.root / "red.mov", self.root / "blue.mov"
        for path, size in ((red, "160x90"), (blue, "320x180")):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"color={path.stem}:size={size}:rate=30000/1001:d=1",
                            "-c:v", "mpeg4", str(path)], check=True, **medios.flags_subprocess())
        rows = sequence.collect([red, blue, self.a])
        _, info = sequence.publish(rows, self.root, "Secuencia")
        script = self.root / "graph.txt"
        target = self.root / "program.mov"
        angles = [1, 0, 1]
        script.write_text(export.filter_script([(0, .4)] * 3, 1, True, cameras=angles, clock="30000/1001"))
        inputs = sequence.export_inputs(info, 0, 1, script, cameras=angles)
        subprocess.run(["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script),
                        "-map", "[vout]", "-map", "[ac0]", "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                        str(target)], check=True, **medios.flags_subprocess())
        self.assertEqual(medios.inspeccionar(target)["frame_rate"], "30000/1001")
        for t, channel in ((.2, 2), (.6, 0), (1, 2)):
            self.assertGreater(medios.frame_preview(target, t).getpixel((10, 10))[channel], 200)

    def test_fractional_cuts_do_not_pad_audio_to_each_video_boundary(self):
        import podcast_export as export

        camera = self.root / "v.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=green:size=96x64:rate=30000/1001:d=1",
                        "-c:v", "mpeg4", str(camera)], check=True, **medios.flags_subprocess())
        _, info = sequence.publish(sequence.collect([camera, self.a, self.b]), self.root, "Serie")
        pieces = [(0.050, 0.267)] * 40
        script = self.root / "series.txt"
        script.write_text(export.filter_script(pieces, 2, True, clock=info["frame_rate"]))
        inputs = sequence.export_inputs(info, 0, 1, script)
        target = self.root / "edits.mov"
        subprocess.run(["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script),
                        "-map", "[vout]", "-map", "[ac0]", "-map", "[ac1]",
                        "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(target)], check=True, **medios.flags_subprocess())
        probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                        "stream=duration_ts,time_base,nb_frames", "-of", "json", str(target)],
                                       **medios.flags_subprocess())
        video, *audio = json.loads(probe)["streams"]
        self.assertEqual(int(video["nb_frames"]), round(40 * .217 * 30000 / 1001))
        self.assertEqual(len(audio), 2)
        for track in audio:
            self.assertEqual(track["time_base"], "1/48000")
            self.assertEqual(int(track["duration_ts"]), 40 * 217 * 48)

    def test_clock_change_updates_fingerprint_and_preserves_voice_examples(self):
        rows = sequence.collect([self.a, self.b])
        before, old = sequence.publish(rows, self.root, "Secuencia")
        rows[0].update(sample=[0.1, 0.8], protected=[[0.15, 0.32]])
        sequence.retime(rows[0], 1.5, 1.0002)
        path, current = sequence.publish(rows, self.root, "Secuencia")
        self.assertNotEqual(current["sequence_fp"], old["sequence_fp"])
        self.assertAlmostEqual(current["duracion"], 2.5002)
        self.assertAlmostEqual(sequence.read(path)["tracks"][0]["sample"][1], 2.30016)
        self.assertEqual(sequence.timing(sequence.read(before)["tracks"][0]), (0, 1))
        sequence.retime(rows[0], 0, 1)
        self.assertEqual(rows[0]["protected"], [[0.15, 0.32]])
        self.assertEqual(rows[0]["sample"], [0.1, 0.8])

    def test_synchronized_audio_survives_seek_and_extraction(self):
        rows = sequence.collect([self.a, self.b])
        sequence.retime(rows[0], 0.5, 1.0)
        path, info = sequence.publish(rows, self.root, "Secuencia")
        for position in (0.0, 0.25, 0.75):
            raw = subprocess.check_output(
                medios.comando_mezcla(path, [0], position), **medios.flags_subprocess()
            )
            with wave.open(io.BytesIO(raw), "rb") as f:
                rate = f.getframerate()
                audio = f.readframes(2 * rate)
            self.assertAlmostEqual(len(audio) / (2 * rate), 2 - position, places=3)
            silent = round(max(0, 0.5 - position) * rate) * 2
            self.assertFalse(any(audio[:silent]))
            self.assertTrue(any(audio[silent : silent + 512]))
            self.assertFalse(any(audio[-1000:]))
        out = self.root / "clock.flac"
        result = medios.extraer_pista(path, info["pistas"][0], out, mono=True, sample_rate=16000)
        self.assertAlmostEqual(result["duracion"], 1.5, places=3)
        with self.assertRaisesRegex(ValueError, "recodificación"):
            sequence.export_inputs(info, 0, 2)

    def test_video_only_import_uses_embedded_sound_and_preserves_preroll(self):
        try:
            import numpy as np

            from voice_sync import RATE, align_tracks
        except ImportError:
            self.skipTest("requires scipy")
        rng = np.random.default_rng(117)
        sound = (rng.standard_normal(RATE * 10) * np.repeat(rng.uniform(10, 3100, 100), RATE // 10)).astype(
            "<i2"
        )

        def record(name, delay):
            file = self.root / name
            with wave.open(str(file), "wb") as f:
                f.setparams((1, 2, RATE, 0, "NONE", ""))
                f.writeframes(sound[round(delay * RATE) :].tobytes())
            return file

        full = record("mic.wav", 0)
        later = record("later.wav", 2.25)
        cam = self.root / "cam.mkv"
        guide = record("guide.wav", 1)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=blue:size=64x48:duration=9",
                "-i",
                str(guide),
                "-c:v",
                "ffv1",
                "-c:a",
                "copy",
                str(cam),
            ],
            check=True,
            **medios.flags_subprocess(),
        )
        rows = sequence.collect([cam], kind="video")
        rows = sequence.collect([full, later, self.a], rows)
        sequence.retime(rows[-1], 0.2, 1)
        aligned, skipped = align_tracks(rows)
        self.assertEqual(skipped, ["Mic A"])
        self.assertEqual([sequence.timing(r)[0] for r in aligned], [1.0, 0.0, 2.25, 0.2])
        self.assertEqual(sequence.timing(rows[0]), (0, 1))
        path, info = sequence.publish(aligned, self.root, "Secuencia")
        self.assertEqual(len(info["pistas"]), 3)
        self.assertIsNone(medios.frame_preview(path, 0.1, info))
        self.assertGreater(medios.frame_preview(path, 1.5, info).getpixel((2, 2))[2], 210)

    def episode(self):
        """A transcribed microphone and two cameras that started earlier. The second one split its take."""
        try:
            import numpy as np

            from voice_sync import RATE
        except ImportError:
            self.skipTest("requires scipy")
        rng = np.random.default_rng(21)
        count = RATE * 40
        sound = (rng.standard_normal(count) * np.repeat(rng.uniform(10, 3100, 400), RATE // 10)).astype("<i2")

        def record(name, start, end, color=None, data=sound):
            file = self.root / (name + ".wav")
            with wave.open(str(file), "wb") as f:
                f.setparams((1, 2, RATE, 0, "NONE", ""))
                f.writeframes(data[round(start * RATE) : round(end * RATE)].tobytes())
            if not color:
                return file
            movie = self.root / (name + ".mov")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"color={color}:size=64x48:rate=30000/1001:duration={end - start}", "-i", str(file),
                            "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(movie)], check=True, **medios.flags_subprocess())
            return movie

        mic = record("Voz", 3, 30)
        wide = record("Plano", 1.5, 34, "green")
        parts = [record("Toma 1", .5, 15, "red"), record("Toma 2", 15.02, 36, "blue")]
        alien = record("Otro día", 0, 20, "white", rng.normal(0, 900, count).astype("<i2"))
        return mic, wide, parts, alien

    def test_cameras_adapt_to_a_transcribed_voice(self):
        from voice_sync import align_tracks

        mic, wide, parts, alien = self.episode()
        rows = sequence.collect([mic])
        rows[0].update(sample=[1, 2])
        rows = sequence.collect([wide, *parts, alien], rows, kind="video")
        report = []
        aligned, skipped = align_tracks(rows, fixed={str(mic)}, keep_origin=True, report=report)
        self.assertEqual(aligned[0], rows[0])
        self.assertEqual(skipped, ["Otro día"])
        self.assertEqual({r["label"]: r["status"] for r in report},
                         {"Plano": "ok", "Toma 1": "ok", "Toma 2": "ok", "Otro día": "failed"})
        for row, start in zip(aligned[1:4], (-1.5, -2.5, 12.02)):
            self.assertAlmostEqual(sequence.timing(row)[0], start, delta=.004)

        known = {r["path"]: medios.inspeccionar(r["path"]) for r in aligned[1:]}
        joined = sequence.join_splits(aligned, known, set(known) - {str(alien)})
        self.assertEqual(sequence.cameras(joined), [[1], [2, 3], [4]])
        for row in joined[2:4]:
            row["group"] = False
        sequence.join_splits(joined, known, set(known))
        self.assertEqual(len(sequence.cameras(joined)), 4)

    def test_a_split_camera_is_continuous_and_the_program_keeps_its_length(self):
        import podcast_export as export

        mic, wide, parts, _ = self.episode()
        rows = sequence.collect([wide, *parts], sequence.collect([mic]), kind="video")
        for row, start in zip(rows[1:], (-1.5, -2.5, 12.02)):
            sequence.retime(row, start, 1)
        rows[2]["group"] = rows[3]["group"] = "cam-1"
        doc = {"schema": sequence.SCHEMA, "tracks": rows, "camera": 1}
        path = self.root / "Secuencia.tseq"
        with self.assertRaises(ValueError):  # Only an anchored episode accepts earlier recorders.
            sequence.compose(path, doc)
        doc["program"] = 27.0
        info = sequence.compose(path, doc)
        path.write_text(json.dumps(info["sequence"]), encoding="utf-8")
        self.assertEqual(info["duracion"], 27)
        self.assertEqual([len(v["parts"]) for v in info["videos"]], [1, 2])
        for t, channel in ((0, 0), (11.9, 0), (12.01, 0), (12.1, 2), (26.9, 2)):
            self.assertGreater(medios.frame_preview(path, t, info).getpixel((9, 9))[channel], 200, t)

        script, target = self.root / "graph.txt", self.root / "program.mov"
        script.write_text(export.filter_script([(0, 27)], 1, True, clock="30000/1001"))
        inputs = sequence.export_inputs(info, 0, 27, script)
        subprocess.run(["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script),
                        "-map", "[vout]", "-map", "[ac0]", "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(target)],
                       check=True, **medios.flags_subprocess())
        self.assertAlmostEqual(medios.inspeccionar(target)["duracion"], 27, delta=.04)
        for n in range(-3, 4):  # No black frame around the join.
            pixel = medios.frame_preview(target, 12 + n / 30).getpixel((9, 9))
            self.assertGreater(max(pixel[0], pixel[2]), 200, n)

    def late_picture(self):
        """A recording trimmed without encoding: its sound starts 0.4 s before the picture, and a tone and the blue
        come together 1 s after the first picture."""
        whole, trimmed = self.root / "whole.mkv", self.root / "trimmed.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=25:d=1",
                        "-f", "lavfi", "-i", "color=blue:size=64x48:rate=25:d=3",
                        "-f", "lavfi", "-i", "aevalsrc='gte(t,1.4)*sin(2764*t)/2':s=48000:d=4.4",
                        "-filter_complex", "[0][1]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a",
                        "-c:v", "mpeg4", "-g", "25", "-c:a", "pcm_s16le", str(whole)],
                       check=True, **medios.flags_subprocess())
        subprocess.run(["ffmpeg", "-v", "error", "-itsoffset", "0.4", "-i", str(whole), "-i", str(whole),
                        "-map", "0:v", "-map", "1:a", "-c", "copy", str(trimmed)],
                       check=True, **medios.flags_subprocess())
        return trimmed

    @staticmethod
    def tone(path):
        """Second in which the first track of a file starts to sound."""
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1",
                                       "-ar", "8000", "-f", "u8", "-"], **medios.flags_subprocess())
        return next(n for n, value in enumerate(raw) if abs(value - 128) > 2) / 8000

    def test_a_picture_that_starts_after_its_sound_keeps_every_clock(self):
        import podcast_export as export

        camera = self.late_picture()
        self.assertAlmostEqual(medios.previo(camera), 0.4, delta=.002)
        self.assertEqual(medios.previo(self.a), 0)
        script, target, heard = self.root / "graph.txt", self.root / "program.mov", self.root / "heard.flac"
        # Without moving, moved less than what precedes the picture, moved more, and started before the program.
        for offset, start in ((0, 0), (0, .5), (.2, 0), (1, 0), (-.5, 0), (-.5, .2)):
            rows = sequence.collect([camera])
            for row in rows:
                row["offset"] = offset
            info = sequence.compose(self.root / "x.tseq", {"schema": sequence.SCHEMA, "tracks": rows, "camera": 0,
                                                           "program": 3.0})
            medios.extraer_pista(camera, info["pistas"][0], heard, mono=True)
            self.assertAlmostEqual(self.tone(heard), 1 + offset, delta=.002)
            script.write_text(export.filter_script([(0, 3 - start)], 1, True, clock="25"))
            inputs = sequence.export_inputs(info, start, 3 - start, script, hold=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, export.filter_script_option(), str(script),
                            "-map", "[vout]", "-map", "[ac0]", "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(target)],
                           check=True, **medios.flags_subprocess())
            change = 1 + offset - start
            self.assertAlmostEqual(self.tone(target), change, delta=.002, msg=(offset, start))
            for t, channel in ((change - .06, 0), (change + .06, 2)):
                self.assertGreater(medios.frame_preview(target, t).getpixel((9, 9))[channel], 200, (offset, start, t))

    def test_the_monitor_shows_a_late_picture_at_the_time_of_its_words(self):
        camera = self.late_picture()
        path, info = sequence.publish(sequence.collect([camera]), self.root, "Secuencia")
        for t, channel in ((.9, 0), (1.1, 2), (info["duracion"] - .01, 2)):
            self.assertGreater(medios.frame_preview(path, t, info).getpixel((9, 9))[channel], 200, t)
        stream = subprocess.check_output(medios.comando_stream(str(camera), .5, 64, 48, 25, dur=1),
                                         **medios.flags_subprocess())
        first = [stream[at] < 100 for at in range(0, len(stream), 64 * 48 * 3)].index(True)
        self.assertAlmostEqual(first / 25, .5, delta=.041)
        for video in (path, camera):
            played = self.root / "played.wav"
            played.write_bytes(subprocess.check_output(medios.comando_mezcla(video, [0], .5),
                                                       **medios.flags_subprocess()))
            self.assertAlmostEqual(self.tone(played), .5, delta=.002)

    def test_an_avchd_camera_that_started_earlier_does_not_begin_frozen(self):
        """In an .MTS FFmpeg seeks to the next keyframe, here at 2 s, when the picture is already blue."""
        import podcast_export as export

        camera = self.root / "00001.MTS"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x48:rate=25:d=1.72",
                        "-f", "lavfi", "-i", "color=blue:size=64x48:rate=25:d=3", "-filter_complex",
                        "[0][1]concat=n=2:v=1:a=0", "-c:v", "libx264", "-g", "25", "-keyint_min", "25",
                        "-sc_threshold", "0", "-f", "mpegts", str(camera)], check=True, **medios.flags_subprocess())
        rows = sequence.collect([self.b, camera])
        rows[1]["offset"] = -1.5
        info = sequence.compose(self.root / "x.tseq", {"schema": sequence.SCHEMA, "tracks": rows, "camera": 0,
                                                       "program": 2.0})
        script, target = self.root / "graph.txt", self.root / "program.mov"
        script.write_text(export.filter_script([(0, 2)], 1, True, clock="25"))
        inputs = sequence.export_inputs(info, 0, 2, script, hold=True)
        subprocess.run(["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script),
                        "-map", "[vout]", "-map", "[ac0]", "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(target)],
                       check=True, **medios.flags_subprocess())
        for t, channel in ((0, 0), (.17, 0), (.29, 2), (1.9, 2)):
            self.assertGreater(medios.frame_preview(target, t).getpixel((9, 9))[channel], 200, t)
            self.assertGreater(medios.frame_preview(camera, 1.5 + t).getpixel((9, 9))[channel], 200, t)
        stream = subprocess.check_output(medios.comando_stream(str(camera), 1.5, 64, 48, 25, dur=1),
                                         **medios.flags_subprocess())
        first = [stream[at] < 100 for at in range(0, len(stream), 64 * 48 * 3)].index(True)
        self.assertAlmostEqual(first / 25, .22, delta=.041)

    def test_a_file_that_starts_in_the_middle_of_a_frame_leaves_no_black(self):
        import podcast_export as export

        take = [self.root / f"{color}.mov" for color in ("red", "blue")]
        for path in take:
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={path.stem}:size=64x48:rate=25:d=3",
                            "-c:v", "mpeg4", str(path)], check=True, **medios.flags_subprocess())
        rows = sequence.collect(take)
        rows[0]["group"] = rows[1]["group"] = "cam-1"
        script = self.root / "graph.txt"
        for start in (0.5, 0.58):  # Frames 12.5 and 14.5, which floats put just before the half.
            sequence.retime(rows[1], start, 1)
            info = sequence.compose(self.root / "x.tseq", {"schema": sequence.SCHEMA, "tracks": rows, "camera": 0,
                                                           "program": 2.0})
            script.write_text(export.filter_script([(0, 2)], 0, True, clock="25"))
            inputs = sequence.export_inputs(info, 0, 2, script, hold=True)
            raw = subprocess.check_output(
                ["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script), "-map", "[vout]",
                 "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], **medios.flags_subprocess())
            size = 64 * 48 * 3
            frames = [max(raw[at:at + 3]) for at in range(0, len(raw), size)]
            self.assertEqual(len(frames), 50)
            self.assertGreater(min(frames), 200, (start, frames))

    def test_a_render_that_starts_inside_a_file_shows_each_picture_at_its_time(self):
        import podcast_export as export

        script = self.root / "graph.txt"
        for name, rate in (("25", 25), ("30000/1001", 30000 / 1001)):
            # Cada fotograma lleva su número en el brillo. La segunda parte de la toma sigue la cuenta de la primera.
            take = [self.root / f"{round(rate)}-{n}.mov" for n in (0, 1)]
            for n, path in enumerate(take):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"color=black:size=64x48:rate={name},format=gray,geq=lum=4*(N+{30 * n})",
                                "-frames:v", "30", "-c:v", "png", str(path)], check=True, **medios.flags_subprocess())
            for split, offset, cameras in ((False, 0, None), (False, 0, [0]), (False, 0.2, None), (True, 0.2, None)):
                rows = sequence.collect(take[:1 + split])
                for n, row in enumerate(rows):
                    sequence.retime(row, offset + n * 30 / rate, 1)
                    row["group"] = "cam-1"
                info = sequence.compose(self.root / "x.tseq", {"schema": sequence.SCHEMA, "tracks": rows, "camera": 0,
                                                               "program": 2.0 if split else 0.9})
                start = offset + 10.3 / rate  # Entre dos fotogramas, más cerca del que ya pasó.
                length = info["duracion"] - start
                script.write_text(export.filter_script([(0, length)], 0, True, clock=name))
                inputs = sequence.export_inputs(info, start, length, script, cameras=cameras, hold=True)
                raw = subprocess.check_output(
                    ["ffmpeg", "-v", "error", *inputs, export.filter_script_option(), str(script), "-map", "[vout]",
                     "-pix_fmt", "gray", "-f", "rawvideo", "-"], **medios.flags_subprocess())
                shown = [round(raw[at] / 4) for at in range(0, len(raw), 64 * 48)]
                late = [n - 10.3 - i for i, n in enumerate(shown)]
                with self.subTest(rate=name, split=split, offset=offset, cameras=cameras):
                    self.assertAlmostEqual(len(shown), length * rate, delta=1)
                    self.assertLess(max(map(abs, late[1:])), 0.6, shown)  # El primero ya no puede ser el que pasó.
