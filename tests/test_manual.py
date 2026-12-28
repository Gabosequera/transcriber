"""El modo Manual: transcribir, limpiar, extraer y marcar, con los campos de la ventana simulados."""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cara
import core
import hardware
import pipeline

UI = unittest.skipUnless(find_spec("customtkinter"), "Requiere la interfaz")


class Field:
    """Lo que la app usa de un campo de texto."""

    def __init__(self, text=""):
        self.text = text

    def get(self):
        return self.text

    def delete(self, _start, _end):
        self.text = ""

    def insert(self, _at, text):
        self.text = str(text) + self.text


class Label:
    def __init__(self):
        self.values = {}

    def configure(self, **values):
        self.values.update(values)

    def cget(self, key):
        return self.values.get(key, "")


@UI
class TranscribeTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.w = SimpleNamespace(audio_entry=Field(), out_entry=Field(), _out_auto="")
        self.w._propose_out = lambda audio: app.App._propose_out(self.w, audio)
        self.w._count_tracks = lambda audio: 1

    def pick(self, path):
        with patch.object(self.app.dialogs, "open_file", return_value=str(path)):
            self.app.App._pick_audio(self.w)

    def test_the_folder_follows_the_audio_until_another_is_chosen(self):
        one, two = Path("uno/voz.wav"), Path("dos/voz.wav")
        self.pick(one)
        self.pick(two)
        self.assertEqual(self.w.out_entry.get(), str(two.parent))
        with patch.object(self.app.dialogs, "open_dir", return_value=str(two.parent)):
            self.app.App._pick_out(self.w)
        self.pick(one)
        self.assertEqual(self.w.out_entry.get(), str(two.parent))  # La eligió la persona, aunque sea la misma.

    def work(self, transcribe):
        self.w.msgs, self.w.cancel = queue.Queue(), threading.Event()
        with patch.object(core, "transcribe", transcribe), patch.object(self.app.models, "free_if_tight"):
            worker = threading.Thread(target=self.app.App._work_tx, args=(self.w,),
                                      kwargs={"audio": "a", "outdir": "b"})
            worker.start()
            yield worker
            worker.join(5)
        self.assertFalse(worker.is_alive())
        yield list(self.w.msgs.queue)

    def test_cancelling_is_never_an_error(self):
        def interrupted(*_args, cancel, **_options):
            cancel.set()
            raise InterruptedError("inferencia cancelada")

        def broken(*_args, **_options):
            raise RuntimeError("roto")

        _, said = self.work(interrupted)
        self.assertEqual(said, [("tx_log", "Cancelado."), ("tx_done", None, 0)])
        _, said = self.work(broken)
        self.assertEqual(said, [("tx_error", "roto")])

    def test_a_file_with_several_tracks_says_which_one_is_transcribed(self):
        for tracks, notes in ((1, 0), (3, 1)):
            self.w._count_tracks = lambda audio: tracks
            _, said = self.work(lambda *_args, **_options: None)
            self.assertEqual(sum("pistas de audio" in str(message[1]) for message in said), notes)
        with patch.object(self.app.medios, "inspeccionar", return_value={"pistas": [{}, {}]}):
            self.assertEqual(self.app.App._count_tracks("video.mp4"), 2)
        self.assertEqual(self.app.App._count_tracks("no existe.wav"), 1)

    def test_it_can_be_cancelled_while_it_waits_for_another_job(self):
        with self.app.jobs.heavy():
            steps = self.work(lambda *_args, **_options: self.fail("no debía empezar"))
            next(steps)
            self.w.cancel.set()
            self.assertEqual(next(steps)[-1], ("tx_done", None, 0))


@UI
class CleanTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.w = SimpleNamespace(g_audio=Field(), g_words=Field(), g_out=Field(), g_words_status=Label())

    def pick(self, name):
        with patch.object(self.app.dialogs, "open_file", return_value=str(self.root / name)):
            self.app.App._g_pick_audio(self.w)

    def test_the_words_of_the_previous_audio_are_not_used_with_the_next(self):
        (self.root / "uno.words.json").write_text("[]", encoding="utf-8")
        self.pick("uno.wav")
        self.assertEqual(self.w.g_words.get(), str(self.root / "uno.words.json"))
        self.pick("dos.wav")
        self.assertEqual(self.w.g_words.get(), "")
        self.assertIn("no encontré", self.w.g_words_status.cget("text"))

    def test_words_chosen_by_hand_before_the_audio_stay(self):
        self.w.g_words.insert(0, "a mano.json")
        self.pick("dos.wav")
        self.pick("dos.wav")
        self.assertEqual(self.w.g_words.get(), "a mano.json")


@unittest.skipUnless(find_spec("soundfile"), "Se necesita soundfile")
class GateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.words = self.root / "voz.words.json"
        self.words.write_text(json.dumps([{"word": "hola", "start": .1, "end": .4}]), encoding="utf-8")

    def test_the_clean_file_keeps_the_bits_of_the_original(self):
        import numpy as np
        import soundfile as sf

        import gate
        loud = np.sin(np.arange(8000) * .05) * 1.8  # Una grabadora en coma flotante puede pasar de 0 dB.
        for subtype, expected in (("PCM_16", "PCM_16"), ("PCM_24", "PCM_24"), ("FLOAT", "FLOAT"), ("DOUBLE", "FLOAT")):
            audio, out = self.root / f"{subtype}.wav", self.root / f"{subtype}_gated.wav"
            sf.write(audio, loud, 8000, subtype=subtype)
            gate.process(audio, self.words, out)
            self.assertEqual(sf.info(str(out)).subtype, expected)
            if expected == "FLOAT":
                self.assertGreater(np.abs(sf.read(out)[0]).max(), 1.7)
        flac = self.root / "FLOAT.flac"  # FLAC no admite coma flotante.
        gate.process(self.root / "FLOAT.wav", self.words, flac)
        self.assertEqual(sf.info(str(flac)).subtype, "PCM_24")
        # Un WAV no pasa de 4 GB: en una grabación de horas se guarda lo mejor que quepa.
        for samples, best in ((9e8, "FLOAT"), (1.2e9, "PCM_24"), (1.5e9, None)):
            self.assertEqual(gate._subtype(self.root / "FLOAT.wav", out, samples), best)

    def test_what_is_not_a_gap_does_not_change_a_single_bit(self):
        import numpy as np
        import soundfile as sf

        import gate
        audio, out = self.root / "voz.wav", self.root / "sale.wav"
        for subtype in ("PCM_16", "PCM_24", "PCM_32", "FLOAT"):
            sf.write(audio, np.sin(np.arange(16000) * .05) * .9, 8000, subtype=subtype)
            gate.process(audio, self.words, out)
            kind = "float32" if subtype == "FLOAT" else "int32"
            before, after = (sf.read(path, dtype=kind)[0] for path in (audio, out))
            self.assertTrue(np.array_equal(before[800:3200], after[800:3200]), subtype)
            self.assertLess(np.abs(after[8000:12000]).max(), np.abs(before[8000:12000]).max() * .06)

    def test_a_long_recording_fits_in_memory(self):
        """Con un micro de dos horas, «Avanzado» llegaba a 6,6 GB y «VAD» a 14."""
        import tracemalloc

        import numpy as np
        import soundfile as sf

        import gate
        audio, samples = self.root / "voz.wav", 48000 * 60
        sf.write(audio, np.random.default_rng(1).uniform(-.5, .5, samples), 48000, subtype="PCM_24")
        self.words.write_text(json.dumps([{"word": f"w{i}", "start": i, "end": i + .2} for i in range(60)]),
                              encoding="utf-8")
        mono = sf.read(audio, dtype="float32")[0]

        def peak(run):
            tracemalloc.start()
            try:
                run()
                return tracemalloc.get_traced_memory()[1] / mono.nbytes
            finally:
                tracemalloc.stop()

        self.assertLess(peak(lambda: gate.analyze(audio, self.words)), 2.5)
        self.assertLess(peak(lambda: gate.process(audio, self.words, self.root / "sale.wav")), 2.5)
        self.assertLess(peak(lambda: gate._to_16k(mono, 48000)), 1)

    def test_the_voice_detector_hears_the_same_in_pieces(self):
        import numpy as np

        import gate
        for sr, samples in ((48000, 700001), (44100, 400000), (8000, 90000), (48000, 5), (48000, 2)):
            mono = np.random.default_rng(samples).uniform(-1, 1, samples).astype(np.float32)
            whole = np.interp(np.linspace(0, samples - 1, int(samples * 16000 / sr)), np.arange(samples), mono)
            np.testing.assert_array_equal(gate._to_16k(mono, sr), whole.astype(np.float32))

    def test_an_ogg_of_minutes_does_not_close_the_app(self):
        """libsndfile guarda en la pila lo que recibe: de una vez, violación de segmento. Por eso va en otro proceso."""
        code = ("import sys, numpy as np, soundfile as sf, gate\n"
                "audio, words, out = sys.argv[1:]\n"
                "with sf.SoundFile(audio, 'w', 48000, 1) as voice:\n"
                "    [voice.write(np.full(48000, .1)) for _ in range(120)]\n"
                "gate.process(audio, words, out)\n"
                "print(sf.info(out).duration)")
        result = subprocess.run([sys.executable, "-c", code, self.root / "voz.ogg", self.words, self.root / "sale.ogg"],
                                capture_output=True, text=True, cwd=Path(core.__file__).parent)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "120.0"), result.stderr[-500:])

    def test_the_name_of_the_output_is_one_it_can_write(self):
        import gate
        for name, expected in (("voz.aif", "voz_gated.aif"), ("voz.opus", "voz_gated.wav"),
                               ("voz.WAV", "voz_gated.WAV"), ("voz.ogg", "voz_gated.ogg")):
            self.assertEqual(gate.default_output(self.root / name).name, expected)

    def test_an_aif_is_cleaned_and_a_type_it_cannot_write_is_said_first(self):
        import numpy as np
        import soundfile as sf

        import gate
        audio = self.root / "voz.aif"
        sf.write(audio, np.zeros(8000), 8000, format="AIFF", subtype="PCM_24")
        out = gate.default_output(audio)
        gate.process(audio, self.words, out)
        self.assertEqual((sf.info(str(out)).format, sf.info(str(out)).subtype), ("AIFF", "PCM_24"))
        for name in ("limpio.m4a", "limpio"):
            with patch.object(gate, "_read") as read, self.assertRaisesRegex(RuntimeError, f"«{name}».*a .wav"):
                gate.process(audio, self.words, self.root / name)
            read.assert_not_called()

    def test_an_audio_it_cannot_read_is_explained(self):
        import gate
        audio = self.root / "voz.m4a"
        audio.write_bytes(b"otra cosa")
        for run in (lambda: gate.process(audio, self.words, self.root / "sale.wav"),
                    lambda: gate.analyze(audio, self.words)):
            with self.assertRaisesRegex(RuntimeError, "«voz.m4a».*conviértelo a WAV"):
                run()

    @UI
    def test_the_list_of_gaps_is_written_at_once(self):
        """Línea a línea, los cientos de huecos de un episodio paraban la ventana más de un segundo."""
        import numpy as np
        import soundfile as sf

        import app
        import gate
        audio = self.root / "voz.wav"
        sf.write(audio, np.zeros(8000 * 30), 8000)
        self.words.write_text(json.dumps([{"word": f"w{i}", "start": i, "end": i + .2} for i in range(30)]),
                              encoding="utf-8")
        said, w = [], SimpleNamespace(g_status=Label())
        w._glog = said.append
        gaps, total = gate.analyze(audio, self.words)
        app.App._gate_analyzed(w, gaps, total)
        report = gate.process(audio, self.words, self.root / "sale.wav", log_cb=said.append)
        self.assertEqual((len(gaps), report["touched"]), (30, 30))
        self.assertLess(len(said), 10)
        for text in (said[0], said[-1]):
            self.assertEqual(sum("dB" in line and "→" in line for line in text.splitlines()), 30)


@unittest.skipUnless(os.name == "posix" and os.getuid(), "permisos")
class LockedFolderTests(unittest.TestCase):
    """Una tarjeta bloqueada o un disco NTFS: se dice antes de trabajar, no al guardar."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.locked = Path(folder.name) / "tarjeta"
        self.locked.mkdir()
        self.locked.chmod(0o555)
        self.addCleanup(self.locked.chmod, 0o755)

    def test_nothing_is_transcribed_if_it_cannot_be_saved(self):
        with patch.object(core, "run_whisper") as whisper, patch.object(core.torch_worker, "run", whisper), \
                self.assertRaisesRegex(RuntimeError, "carpeta «tarjeta».*Elige otra carpeta"):
            core.transcribe(self.locked / "voz.wav", self.locked)
        whisper.assert_not_called()

    @UI
    def test_breaths_are_not_searched_for_nothing_nor_need_the_folder_of_the_audio(self):
        import app
        w = SimpleNamespace(msgs=queue.Queue())
        w._mode_kwargs = lambda *args: app.App._mode_kwargs(w, *args)
        found = [{"start": 1, "end": 2}]
        with patch.object(app.detect_breaths, "detect", return_value=found) as detect, \
                patch.object(app.models, "free_if_tight"), \
                patch.object(app.gate, "process", side_effect=lambda *_args, breaths_json, **_options:
                             json.loads(Path(breaths_json).read_text(encoding="utf-8"))):
            for out, said, searched in ((self.locked, "g_error", 0), (self.locked.parent, "g_done", 1)):
                app.App._work_gate(w, audio=str(self.locked / "voz.wav"), words_json="", out=str(out / "limpio.wav"),
                                   mode=app.GM_SURG)
                self.assertEqual((list(w.msgs.queue)[-1][0], detect.call_count), (said, searched))
        self.assertEqual(list(w.msgs.queue)[-1][1], found)

    def test_the_wizard_says_the_same(self):
        with self.assertRaisesRegex(RuntimeError, "carpeta «tarjeta».*Elige otra carpeta"):
            pipeline.correr({"fuente": str(self.locked / "video.mkv"), "outdir": str(self.locked / "metadata")})


class CueTests(unittest.TestCase):
    def test_the_last_tenth_of_a_minute_is_the_next_minute(self):
        self.assertEqual([core.fmt_cue(t) for t in (0, 59.94, 59.97, 119.96, 3600)],
                         ["00:00.0", "00:59.9", "01:00.0", "02:00.0", "60:00.0"])


class LanguageTests(unittest.TestCase):
    def test_a_language_is_a_code_in_any_case(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "resolve_device", return_value="cpu"), \
                patch.object(core, "run_whisper", return_value=None) as whisper:
            for written, used in ((" ES ", "es"), ("en", "en"), ("", None), (None, None)):
                core.transcribe("voz.wav", folder, lang=written)
                self.assertEqual(whisper.call_args.kwargs["lang"], used)
            whisper.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "«español».*es, en"):
                core.transcribe("voz.wav", folder, lang="Español")
            whisper.assert_not_called()

    @unittest.skipUnless(find_spec("faster_whisper"), "faster-whisper")
    def test_the_codes_are_those_of_whisper(self):
        from faster_whisper.tokenizer import _LANGUAGE_CODES
        self.assertEqual(core.LANGUAGES, set(_LANGUAGE_CODES))


@UI
class CloseTests(unittest.TestCase):
    def test_closing_asks_before_leaving_a_transcription_halfway(self):
        import app
        running, ended = SimpleNamespace(is_alive=lambda: True), SimpleNamespace(is_alive=lambda: False)
        for worker, gate_worker, answer, asked, closed in (
                (None, None, None, False, True), (ended, ended, None, False, True),
                (running, None, False, True, False), (None, running, True, True, True)):
            destroy = Mock()
            w = SimpleNamespace(worker=worker, gate_worker=gate_worker, destroy=destroy, wizard=None, marcar=None,
                                automatico=SimpleNamespace(projects=SimpleNamespace(current=None), cerrar=lambda: None))
            with patch.object(app.messagebox, "askyesno", return_value=answer) as ask:
                app.App._cerrar(w)
            self.assertEqual((ask.called, destroy.called), (asked, closed))

    def test_closing_stops_if_the_script_of_marcar_cannot_be_saved(self):
        import app
        for leave in (False, True):
            marcar, destroy = Mock(puede_dejar=lambda: leave), Mock()
            app.App._cerrar(SimpleNamespace(
                worker=None, gate_worker=None, destroy=destroy, wizard=None, marcar=marcar,
                automatico=SimpleNamespace(projects=SimpleNamespace(current=None), cerrar=lambda: None)))
            self.assertEqual((marcar.cerrar.called, destroy.called), (leave, leave))


class OutputFolderTests(unittest.TestCase):
    """OBS deja todos los videos en la misma carpeta: lo extraído de uno no reemplaza lo de otro."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def extracted(self, folder, video, content):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pipeline.state.json").write_text(json.dumps(
            {"status": "ok", "fuente": {"path": str(self.root / video), "hash_muestreado": content}}), encoding="utf-8")

    def folder(self, video, content):
        return pipeline.salida_para(self.root / video, {"hash_muestreado": content}).relative_to(self.root).as_posix()

    def test_each_video_gets_its_own_folder(self):
        self.assertEqual(self.folder("uno.mkv", "1"), "metadata")
        self.extracted(self.root / "metadata", "uno.mkv", "1")
        self.assertEqual(self.folder("uno.mkv", "1"), "metadata")
        self.assertEqual(self.folder("uno.mkv", "exportado otra vez"), "metadata")
        self.assertEqual(self.folder("renombrado.mkv", "1"), "metadata")
        self.assertEqual(self.folder("dos.mkv", "2"), "metadata/dos")
        self.extracted(self.root / "metadata" / "dos", "dos.mkv", "2")
        self.assertEqual(self.folder("dos.mkv", "2"), "metadata/dos")
        self.assertEqual(self.folder("dos.mp4", "3"), "metadata/dos.mp4")
        self.assertEqual(pipeline.video_de(self.root / "metadata", self.root / "dos.mkv", None), "uno.mkv")

    def test_a_folder_without_a_state_is_free(self):
        (self.root / "metadata").mkdir()
        self.assertEqual(self.folder("uno.mkv", "1"), "metadata")
        (self.root / "metadata" / "pipeline.state.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.folder("uno.mkv", "1"), "metadata")

    def test_what_an_earlier_version_did_in_the_shared_folder_is_not_repeated(self):
        """Hasta la 0.7.0 los dos videos se extraían en metadata/, y el estado era del último."""
        shared = self.root / "metadata"
        for owner, busy, moved in (("uno.mkv", False, False), ("dos.mkv", True, False), ("dos.mkv", False, True)):
            with self.subTest(owner=owner, busy=busy):
                self.extracted(shared, owner, owner)
                done = shared / ".pipeline-work" / "1" / "manifests" / "voz.json"
                done.parent.mkdir(parents=True, exist_ok=True)
                done.write_text("{}", encoding="utf-8")
                if busy:
                    (shared / ".pipeline-work" / "1" / "lock").write_text(str(os.getpid()), encoding="utf-8")
                own = shared / "uno"
                own.mkdir(exist_ok=True)
                ctx = SimpleNamespace(outdir=own, work=own / ".pipeline-work" / "1", fuente=self.root / "uno.mkv",
                                      fp={"hash_muestreado": "1"}, log=Mock())
                pipeline._traer_lo_hecho(ctx)
                (shared / ".pipeline-work" / "1" / "lock").unlink(missing_ok=True)
                self.assertEqual((done.exists(), (ctx.work / "manifests" / "voz.json").exists()), (not moved, moved))

    @UI
    def test_marcar_finds_the_master_in_either_folder(self):
        import marcar
        for place in ("metadata", "metadata/dos"):
            path = self.root / place / "dos.master.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({"header": {"media": {"hash_muestreado": "2"}}}), encoding="utf-8")
        with patch.object(marcar, "_identidad_media", return_value=True):
            strong, _ = marcar.buscar_masters(self.root / "dos.mkv", {"hash_muestreado": "2"}, 10)
        self.assertEqual([p.parent.name for p in strong], ["metadata", "dos"])


@UI
class LoadErrorTests(unittest.TestCase):
    def test_a_late_error_does_not_say_that_the_video_could_not_be_opened(self):
        """Si el video no se abre, Marcar vacía el guion. Con el video abierto borraría el que se está escribiendo."""
        import editor_medios
        for info, failed in ((None, 1), ({"path": "video.mkv"}, 0)):
            editor = SimpleNamespace(q=queue.Queue(), _gen=1, info=info, status=Mock(), on_load_error=Mock(),
                                     f=Mock(), _pump=None)
            editor.q.put(("err1", 1, "no hay más procesos"))
            editor_medios.EditorMedios._pump(editor)
            editor.status.assert_called_once_with("✗ no hay más procesos")
            self.assertEqual(editor.on_load_error.call_count, failed)


@UI
class PreparedPackageTests(unittest.TestCase):
    def test_the_master_just_made_is_the_one_that_is_opened(self):
        """Tras renombrar el video el master lleva el nombre nuevo, y el de antes sigue al lado sin las marcas."""
        import marcar
        tab = marcar.TabMarcar.__new__(marcar.TabMarcar)
        vars(tab).update(q=queue.Queue(), tab=Mock(), btn_paquete=Label(), lbl_aviso=Label(), doc=None,
                         _deriv_job=1, _gen=1, master_path=Path("metadata/uno.master.json"), _usar_master=Mock(),
                         _estado_paquete=Mock())
        report = {"status": "ok", "outputs": {"master": str(Path("metadata/dos.master.json"))}}
        tab.q.put(("deriv_fin", 1, 1, report, None, False))
        tab._pump()
        tab._usar_master.assert_called_once_with(Path("metadata/dos.master.json"), fuerte=True)


@UI
class GuionTests(unittest.TestCase):
    """El guion .md lo edita también la IA: si cambia fuera, ni eso ni lo que se escribe en la app se pierde."""

    def setUp(self):
        import guion
        import marcar
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = patch.object(guion, "STORE_DIR", Path(folder.name) / "store")
        store.start()
        self.addCleanup(store.stop)
        doc = guion.Documento(Path(folder.name) / "uno.mkv", {"hash_muestreado": "1"})
        self.path, self.text, doc.texto = guion.sidecar_path(doc.video), "Lo de siempre", "Lo de siempre"
        doc.guardar()
        self.tab = marcar.TabMarcar.__new__(marcar.TabMarcar)
        vars(self.tab).update(
            doc=doc, tab=Mock(), txt=Mock(get=lambda *_: self.text), lbl_aviso=Label(), lbl_guion=Label(),
            lbl_paquete=Label(), btn_reparar=Mock(), ed=SimpleNamespace(reg=None, info=None), master=None,
            _guardado=self.text, _externo=False, _autosave_after=None, _calcular_ghost=lambda: None)

    def outside(self):
        self.path.write_text(self.path.read_text(encoding="utf-8") + "\nLo de fuera", encoding="utf-8")

    def leave(self, answer=None):
        with patch("tkinter.messagebox.askyesno", return_value=answer) as ask:
            return self.tab.puede_dejar(), ask.called

    def test_save_keeps_what_is_written_and_sets_the_other_aside(self):
        self.outside()
        self.text += " y algo más"
        self.assertFalse(self.tab._guardar_guion())
        self.assertIn("Lo último que escribiste NO se ha guardado", self.tab.lbl_aviso.cget("text"))
        self.tab.btn_reparar.grid.assert_called_once_with()
        self.assertIn("Lo de fuera", self.path.read_text(encoding="utf-8"))
        self.tab._guardar_a_mano()
        self.assertIn(self.text, self.path.read_text(encoding="utf-8"))
        copy, = self.path.parent.glob("*.bak-*")
        self.assertIn("Lo de fuera", copy.read_text(encoding="utf-8"))
        self.assertIn(copy.name, self.tab.lbl_aviso.cget("text"))
        self.text += " y más"
        self.assertTrue(self.tab._guardar_guion())

    def test_leaving_asks_only_if_something_written_would_be_lost(self):
        self.assertEqual(self.leave(), (True, False))
        self.outside()
        self.assertEqual(self.leave(), (True, False))  # Aquí no se había escrito nada.
        self.text += " y algo más"
        self.tab._autosave_after = "pausa"
        self.assertEqual(self.leave(False), (False, True))
        self.assertEqual(self.leave(True), (True, True))  # El guardado ya falló: antes se perdía sin preguntar.
        self.tab._guardar_a_mano()
        self.assertEqual(self.leave(), (True, False))

    def test_a_pasted_copy_of_a_mark_does_not_empty_the_script(self):
        """Dos bloques de la misma marca detienen la sincronización: el texto sigue entero hasta «Reparar»."""
        import guion
        doc = self.tab.doc
        marks = SimpleNamespace(revision=1, marcas=[{"id": "m0001", "tipo": "punto", "t": 1, "prompt": "acelera"}])
        doc.sincronizar(marks)
        doc.texto += "\n" + doc.texto.replace("Lo de siempre", "Lo pegado")
        with self.assertRaises(guion.SentinelasRotos):
            doc.sincronizar(marks)
        self.assertEqual("".join(text for _, text in doc.slices_render()), doc.texto)
        self.assertIn("«Reparar»", doc.avisos[-1])
        doc.reparar(marks)
        for text in ("Lo de siempre", "Lo pegado", "acelera"):
            self.assertIn(text, doc.texto)
        self.assertEqual(doc.texto.count(":marca:m0001 sha"), 1)


class PackageTests(unittest.TestCase):
    def test_what_was_done_on_another_device_is_still_valid(self):
        with tempfile.TemporaryDirectory() as folder:
            done = {}
            ctx = SimpleNamespace(fp={}, work=Path(folder), outdir=Path(folder), manifest=done.get)
            step = {"id": "voz", "params": lambda ctx: ctx.params}
            done["voz"] = {"version": 1, "params_hash": pipeline._json_hash({"modelo": "tiny", "device": "auto"}),
                           "entradas_hash": pipeline._entradas_hash(ctx, step), "artefactos": {}, "generacion": "1"}
            for params, answer in (({"modelo": "tiny", "device": "cpu"}, None),
                                   ({"modelo": "base", "device": "auto"},
                                    "se hizo con otra versión de la app o con otros ajustes")):
                ctx.params = params
                self.assertEqual(pipeline._reuso_derivados(ctx, step), answer)

    def test_a_face_read_askew_by_an_earlier_version_is_not_packed(self):
        """Hasta la 0.7.0 una región de ancho impar daba fotogramas torcidos: se pide repetirla, y se dice cómo."""
        ctx = SimpleNamespace(fp={}, info={"video": {"width": 1000, "height": 1000}}, outdir=Path(), run_id="1",
                              fuente=Path("v.mkv"),
                              spec={"rects": {"camara": {"norm": [.1, .2, .501, .6], "confirmado": True}}})
        step = pipeline._paso_cara()
        old = {**step["params"](ctx), "region": pipeline._rect_px(ctx, "camara")}
        ctx.manifest = {"cara": {"version": 1, "params_hash": pipeline._json_hash(old)}}.get
        with patch.object(pipeline, "_snapshot_marcas"), \
                patch.object(pipeline, "estado_previo", return_value={"pasos": {"cara": {"status": "ok"}}}), \
                self.assertRaisesRegex(RuntimeError, "otra versión de la app.*Vuelve a extraer.*solo se repite"):
            pipeline._derivados_cuerpo(ctx, "log")


@unittest.skipUnless(shutil.which("ffmpeg") and find_spec("numpy"), "FFmpeg")
class RenamedVideoTests(unittest.TestCase):
    def setUp(self):
        import marcas
        import vision
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for target, name, value in (
                (pipeline, "LOGS_DIR", self.root / "logs"), (pipeline, "HISTORY_FILE", self.root / "historial.json"),
                (marcas, "STORE_DIR", self.root / "marcas"), (pipeline, "_disp_cara", lambda ctx: (True, "")),
                (pipeline, "_disp_vision", lambda ctx: (True, "")), (cara, "analizar_video", self.face),
                (vision, "analizar_lane", self.look), (pipeline.medios, "archivo_estable", lambda path: True)):
            replaced = patch.object(target, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)
        self.online = True
        self.video = self.root / "uno.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=8:d=2", "-pix_fmt",
                        "yuv420p", str(self.video)], check=True)

    def face(self, video, *, outdir, **_options):
        moment = {"t_ini": 0, "t_fin": 1}
        for name in ("cara", "cara.detalle", "facecam"):
            (Path(outdir) / f"{Path(video).stem}.{name}.json").write_text(
                json.dumps({"header": {}, "streams": {"presencia": [moment]}}), encoding="utf-8")
        return {}

    def look(self, *_args, **_options):
        if not self.online:
            raise RuntimeError("sin conexión")
        return {"chunks": [{"id": "vj0001", "t_ini": 0, "t_fin": 2, "respuesta": {"descripcion": "Un menú"}}],
                "stats": {"chunks": 1, "fallos": 0}}

    def streams(self, report):
        return sorted(json.loads(Path(report["outputs"]["master"]).read_text(encoding="utf-8"))["streams"])

    def test_what_was_already_analysed_reaches_the_new_master(self):
        whole = {"norm": [0, 0, 1, 1], "confirmado": True}
        spec = {"outdir": str(self.root / "metadata"), "roles": {}, "rects": {"juego": whole, "camara": whole},
                "config": {"vision": {"juego": True}}}
        self.online = False  # La visión se queda para otro día.
        report = pipeline.correr({**spec, "fuente": str(self.video)})
        self.assertEqual(self.streams(report), ["video.cara.presencia"])
        self.online = True
        both = ["video.cara.presencia", "video.juego.vlm"]
        for name, again in (("dos.mkv", ["vision_juego", "consolidar", "vistas"]),
                            ("tres.mkv", ["consolidar", "vistas"])):
            self.video = self.video.rename(self.root / name)
            report = pipeline.correr({**spec, "fuente": str(self.video)})
            self.assertEqual([step["id"] for step in report["pasos"] if step["status"] == "ok"], again)
            self.assertEqual(self.streams(report), both)
        self.video = self.video.rename(self.root / "cuatro.mkv")
        self.assertEqual(self.streams(pipeline.actualizar_derivados(spec["outdir"], fuente=self.video)), both)

    def test_a_folder_that_now_belongs_to_another_video_is_named(self):
        """Hasta la 0.7.0 los dos se extraían en metadata/: este video no ha cambiado, la carpeta es del último."""
        folder = self.root / "metadata"
        work = folder / ".pipeline-work" / "2"
        work.mkdir(parents=True)
        (work / "spec.resuelto.json").write_text('{"fuente": "dos.mkv", "outdir": "metadata"}', encoding="utf-8")
        (folder / "pipeline.state.json").write_text(json.dumps(
            {"status": "ok", "fuente": {"path": "dos.mkv", "hash_muestreado": "2"}}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "«metadata» ya guarda lo extraído de «dos.mkv».*Extraer metadata"):
            pipeline.actualizar_derivados(folder, fuente=self.video)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg")
class FaceRegionTests(unittest.TestCase):
    def test_the_detector_sees_the_region_that_was_drawn(self):
        """El ratón deja casi siempre un ancho o un alto impar."""
        import numpy as np
        frames = []
        detector = SimpleNamespace(detect_for_video=lambda image, _ms: frames.append(image.copy()))
        mediapipe = SimpleNamespace(Image=lambda image_format, data: data, ImageFormat=SimpleNamespace(SRGB=None))
        # Sin patch.dict: al salir quitaría también lo que NumPy carga a medias, y no se puede cargar dos veces.
        real = sys.modules.get("mediapipe")
        self.addCleanup(lambda: sys.modules.update(mediapipe=real) if real else sys.modules.pop("mediapipe"))
        sys.modules["mediapipe"] = mediapipe
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "video.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=8:d=2", "-pix_fmt",
                            "yuv420p", "-c:v", "ffv1", str(video)], check=True)
            for region in ((100, 60, 400, 260), (101, 61, 402, 260), (100, 60, 401, 263)):
                frames.clear()
                # Con los fotogramas basta: lo que viene después necesita SciPy.
                with patch.object(cara, "medidas", return_value={}), self.assertRaises(InterruptedError), \
                        patch.object(cara, "_load", return_value=detector), \
                        patch.object(cara, "_curvas", side_effect=InterruptedError):
                    cara.analizar_video(video, outdir=folder, region=region, emociones=False)
                self.assertEqual(len(frames), 16)
                x0, y0, x1, y1 = cara.region_par(region)
                whole = cara._leer_frame(video, 1)
                self.assertLess(np.abs(whole[y0:y1, x0:x1].astype(int) - frames[8]).mean(), 3, region)

    def test_what_was_analysed_with_even_sides_is_still_valid(self):
        ctx = SimpleNamespace(info={"video": {"width": 1000, "height": 1000}}, spec={"rects": {}})
        for drawn, used in (([.1, .2, .5, .6], (100, 200, 500, 600)), ([.101, .2, .5, .601], (100, 200, 500, 600))):
            ctx.spec["rects"]["camara"] = {"norm": drawn, "confirmado": True}
            self.assertEqual(pipeline._region_cara(ctx), used)
        ctx.spec["rects"]["camara"]["confirmado"] = False
        self.assertIsNone(pipeline._region_cara(ctx))

    @unittest.skipUnless(find_spec("mediapipe") and find_spec("scipy"), "MediaPipe")
    def test_a_region_without_any_face_still_gives_valid_json(self):
        samples = [{"t": i / 8, "presente": False} for i in range(80)]
        with tempfile.TemporaryDirectory() as folder, warnings.catch_warnings(), \
                patch.object(cara, "_ffprobe_dur", return_value=10), \
                patch.object(cara, "_muestrear", return_value=samples):
            warnings.simplefilter("ignore")
            cara.analizar_video("video.mkv", outdir=folder, region=(0, 0, 100, 100), emociones=False)
            for path in Path(folder).glob("*.json"):
                with self.subTest(path.name):
                    json.loads(path.read_text(encoding="utf-8"), parse_constant=self.fail)


class ReasonTests(unittest.TestCase):
    """Lo que no se pudo hacer se explica en el informe con una frase que se entienda."""

    def test_a_file_without_image_has_no_face_to_analyse(self):
        self.assertEqual(pipeline._disp_cara(SimpleNamespace(info={"video": None})),
                         (False, "el archivo no tiene imagen"))

    def test_the_face_model_says_that_it_was_not_downloaded(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(cara, "MODEL_PATH", Path(folder) / "cara.task"), \
                patch("urllib.request.urlretrieve", side_effect=OSError("nodename nor servname provided")), \
                self.assertRaisesRegex(hardware.UserError, "No se pudo descargar el modelo de cara"):
            cara._ensure_model()

    def test_a_face_model_cut_halfway_is_downloaded_again(self):
        def cut(_url, path):
            Path(path).write_bytes(bytes(2_000_000))
            raise OSError("se cortó")

        with tempfile.TemporaryDirectory() as folder, patch.object(cara, "MODEL_PATH", Path(folder) / "cara.task"):
            with patch("urllib.request.urlretrieve", cut), self.assertRaises(hardware.UserError):
                cara._ensure_model()
            with patch("urllib.request.urlretrieve", lambda _url, path: Path(path).write_bytes(bytes(3_000_000))):
                self.assertEqual(cara._ensure_model().stat().st_size, 3_000_000)

    @unittest.skipUnless(find_spec("transformers"), "transformers")
    def test_the_sound_model_too(self):
        import escena_audio
        with tempfile.TemporaryDirectory() as folder, patch.object(escena_audio, "_MODEL", None), \
                patch("huggingface_hub.constants.HF_HUB_CACHE", folder), \
                patch("transformers.ASTFeatureExtractor.from_pretrained", side_effect=OSError("Can't load")), \
                self.assertRaisesRegex(hardware.UserError, "No se pudo descargar el modelo de sonidos"):
            escena_audio._load()


class CommandLineTests(unittest.TestCase):
    def test_render_says_what_is_missing(self):
        import edl
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "corte.json"
            document = {"source": {"path": "video.mkv"}, "sequence": []}
            document["validacion"] = {"resultado": "OK", "edl_hash": edl._hash_editorial(document)}
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "cortar_clip.py, que no viene con la app"):
                edl.render(path, "video.mkv", Path(folder) / "corte.mp4")

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg")
    def test_a_wrong_file_is_said_in_one_line(self):
        with tempfile.TemporaryDirectory() as folder:
            sound, broken, missing = (str(Path(folder) / name) for name in ("voz.wav", "cortado.json", "no.json"))
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", sound], check=True)
            Path(broken).write_text('{"streams": {', encoding="utf-8")
            for command, said in (
                    (("cara.py", "--video", sound), "«voz.wav» no tiene imagen"),
                    (("cara.py", "--video", broken), "No se pudo leer «cortado.json»"),
                    (("vistas.py", "generar", missing), "No se encuentra «no.json»"),
                    (("vistas.py", "generar", broken), "JSON está dañado"),
                    (("ava.py", missing), "No se encuentra «no.json»"),
                    (("edl.py", "validar", broken, "--master", missing, "--words", missing), "JSON está dañado")):
                run = subprocess.run([sys.executable, *command], cwd=Path(cara.__file__).parent, capture_output=True,
                                     encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                self.assertEqual((run.returncode, len(run.stderr.splitlines())), (1, 1), run.stderr)
                self.assertIn(said, run.stderr)


if __name__ == "__main__":
    unittest.main()
