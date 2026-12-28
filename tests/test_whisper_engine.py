"""Whisper en la GPU del Mac: motor, respaldo, huella y pesos. Sin modelo, sin GPU y con un proceso de mentira."""
import errno
import importlib.util
import json
import os
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import core
import editorial_io
import editorial_pipeline
import hardware
import pipeline
import torch_worker
import whisper_weights

# Hace de torch_worker: avisa, y falla en la GPU, espera o explica el error según el nombre del modelo.
CHILD = '''
import json, os, sys, time
request, result, events = sys.argv[1:]
device, mode = os.environ["TRANSCRIPTOR_TORCH_WORKER_DEVICE"], json.load(open(request))["params"]["model_name"]
def emit(kind, *args):
    with open(events, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"kind": kind, "args": args}) + "\\n")
def finish(**output):
    with open(result, "w", encoding="utf-8") as stream:
        json.dump(output, stream)
    sys.exit(not output["ok"])
emit("progress", .1, None)
if mode == "wait":
    emit("log", "esperando")
    time.sleep(60)
if mode == "explain":
    finish(ok=False, error_type="UserError", message="Falta el modelo.")
emit("progress", .6, 9)
if mode == "die" and device == "mps":
    os._exit(9)
if mode == "nan" and device == "mps":
    finish(ok=False, error_type="FloatingPointError")
word = {"word": device, "start": 1.0, "end": 1.5, "prob": .9}
emit("progress", 1.0, 0)
emit("log", "último aviso")
finish(ok=True, value={"segments": [{"id": 1, "start": 1.0, "end": 1.5, "text": device, "words": [word]}],
                       "duration": 2.0, "language": "es", "language_probability": 1.0, "device": device})
'''


class WordTests(unittest.TestCase):
    def heard(self, *spoken):
        """Lo que guarda `run_whisper` si faster-whisper da estas palabras en una frase."""
        words = [SimpleNamespace(word=w, start=i, end=i + 1, probability=.9) for i, w in enumerate(spoken)]
        segment = SimpleNamespace(id=1, start=0, end=len(words), text="".join(spoken), words=words)
        info = SimpleNamespace(duration=len(words), language="es", language_probability=1)
        model = mock.Mock(return_value=mock.Mock(transcribe=lambda *a, **k: (iter([segment]), info)))
        with mock.patch.dict("sys.modules", faster_whisper=mock.Mock(WhisperModel=model)):
            return core.run_whisper("voz.wav", model_name="falso", lang="es", device="cpu")["segments"][0]["words"]

    def test_the_pieces_of_a_written_word_are_marked_and_keep_their_times(self):
        words = self.heard(" Cobraba", " 2", ".400", " euros,", " un", " 3", ",5", "%.", " info", "@mi", "-web", ".com")
        self.assertEqual([w["word"] for w in words if w.get("glued")], [".400", ",5", "%.", "@mi", "-web", ".com"])
        self.assertEqual([(w["start"], w["end"]) for w in words], [(i, i + 1) for i in range(12)])
        # Un guion de diálogo o unos grados bajo cero llevan su espacio, y en japonés ninguna palabra lo lleva.
        for spoken in ((" Sí.", " -Hola.", " -5", " (risas)"), ("元", "気", "で")):
            self.assertFalse([w for w in self.heard(*spoken) if "glued" in w])


class EngineChoiceTests(unittest.TestCase):
    def choose(self, device="auto", *, prefer=True, mps=False, cuda=0):
        with mock.patch.object(hardware, "load", return_value={"gpu_prefer": prefer}), \
                mock.patch.object(hardware, "mps_available", return_value=mps), \
                mock.patch.object(hardware, "ct2_cuda_count", return_value=cuda):
            return core.resolve_device(device)

    def test_auto_uses_the_gpu_only_when_preferred_and_present(self):
        self.assertEqual(self.choose(mps=True), "mps")
        self.assertEqual(self.choose(mps=True, prefer=False), "cpu")
        self.assertEqual(self.choose("cpu", mps=True), "cpu")
        self.assertEqual(self.choose(cuda=1), "cuda")
        self.assertEqual(self.choose(cuda=1, prefer=False), "cpu")
        self.assertEqual(self.choose(), "cpu")

    def test_only_the_worker_process_sees_metal(self):
        with mock.patch.object(hardware, "load", return_value={"gpu_prefer": True}), \
                mock.patch.object(hardware, "mps_available", return_value=True), \
                mock.patch.object(torch_worker.sys, "platform", "darwin"), \
                mock.patch.dict(os.environ):
            os.environ.pop(torch_worker.DEVICE_ENV, None)
            self.assertEqual(hardware.torch_device(), "cpu")
            self.assertTrue(torch_worker.should_isolate("laughter.detect"))
            self.assertTrue(torch_worker.should_isolate("metadata.extract"))
            self.assertFalse(torch_worker.should_isolate("diarization._community"))
            os.environ[torch_worker.DEVICE_ENV] = "mps"
            self.assertEqual(hardware.torch_device(), "mps")
            self.assertFalse(torch_worker.should_isolate("laughter.detect"))


class WorkerProcessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        child = self.folder / "child.py"
        child.write_text(CHILD, encoding="utf-8")
        self.logs, self.steps, self.processes = [], [], []

        def start(*args, **kwargs):
            self.processes.append(popen(*args, **kwargs))
            return self.processes[-1]

        popen = subprocess.Popen
        for patch in (mock.patch.object(torch_worker, "__file__", str(child)),
                      mock.patch.object(torch_worker, "GPU", "mps"),
                      mock.patch.object(torch_worker.subprocess, "Popen", start),
                      mock.patch.object(core, "resolve_device", return_value="mps")):
            patch.start()
            self.addCleanup(patch.stop)

    def transcribe(self, mode, **kwargs):
        return core.transcribe("voz.wav", self.folder, model_name=mode, output_stem="",
                               progress_cb=lambda fraction, eta=None: self.steps.append(fraction),
                               **{"log_cb": self.logs.append, **kwargs})

    def test_gpu_runs_in_one_process_and_keeps_the_last_messages(self):
        result = self.transcribe("ok")
        self.assertEqual((result["device"], len(self.processes)), ("mps", 1))
        self.assertIn("último aviso", self.logs)
        self.assertEqual(self.steps, [.1, .6, 1.0, 1.0])
        self.assertIn("GPU (Metal)", (self.folder / "cues.md").read_text(encoding="utf-8"))

    def test_gpu_failure_repeats_the_whole_track_on_the_cpu_and_says_so(self):
        for mode in ("nan", "die"):
            with self.subTest(mode):
                self.logs.clear(), self.steps.clear(), self.processes.clear()
                result = self.transcribe(mode)
                self.assertEqual((result["device"], len(self.processes)), ("cpu", 2))
                self.assertEqual([w["word"] for w in editorial_io.read_json(self.folder / "words.json")], ["cpu"])
                self.assertTrue(any("Se repite entero en la CPU" in line for line in self.logs))
                self.assertEqual(self.steps, sorted(self.steps))
                self.assertGreater(self.steps[2], .6)

    def test_explained_errors_reach_the_user_without_a_second_attempt(self):
        with self.assertRaisesRegex(RuntimeError, "^Falta el modelo.$"):
            self.transcribe("explain")
        self.assertEqual(len(self.processes), 1)

    def test_unreadable_files_are_explained_and_not_blamed_on_the_gpu(self):
        def explained(reading, error):
            with self.assertRaises(hardware.UserError) as caught, reading:
                raise error
            self.assertNotIn("secreto", str(caught.exception))
            return str(caught.exception)

        def model(source=self.folder):
            return hardware.reading_model("de risa", source)

        self.assertIn("«voz.wav»", explained(hardware.reading_audio("/x/voz.wav"), ValueError("secreto")))
        self.assertIn("dañado", explained(model(), ValueError("secreto")))
        offline = OSError("secreto")
        offline.__cause__ = ConnectionError("secreto")
        for reading, error in ((model(), offline), (model(None), ValueError("secreto")),
                               (model(self.folder / "no"), ValueError("secreto"))):
            self.assertIn("No se pudo descargar", explained(reading, error))
        self.assertIn("espacio", explained(model(), OSError(errno.ENOSPC, "secreto")))
        # Lo que sí es de la GPU sigue su camino y se repite en la CPU.
        with self.assertRaisesRegex(RuntimeError, "^MPS backend out of memory$"), model():
            raise RuntimeError("MPS backend out of memory")

    def test_a_downloaded_model_opens_from_its_folder_without_asking_the_network(self):
        hub = mock.Mock(try_to_load_from_cache=lambda repo, name: {"config.json": "/hub/x/config.json"}.get(name))
        with mock.patch.dict("sys.modules", huggingface_hub=hub):
            self.assertEqual(hardware.downloaded("a/b", "config.json"), "/hub/x")
            self.assertEqual(hardware.downloaded("a/b", "config.json", "model.safetensors"), "a/b")

    def test_a_model_that_is_missing_is_announced_before_downloading_it(self):
        said, model = [], self.folder / "model.pt"
        hub = mock.Mock(try_to_load_from_cache=lambda repo, name: "/hub/x/config.json" if repo == "a/ya" else None)
        with mock.patch.dict("sys.modules", huggingface_hub=hub):
            hardware.tell_download(said.append, "de risa", "1,3 GB", "a/ya", "config.json")
            hardware.tell_download(None, "de risa", "1,3 GB", "a/falta", "config.json")
            self.assertEqual(said, [])
            hardware.tell_download(said.append, "de risa", "1,3 GB", "a/falta", "config.json")
            hardware.tell_download(said.append, "de voz", "2 GB", model)
        model.touch()
        hardware.tell_download(said.append, "de voz", "2 GB", model)
        self.assertEqual(said, ["Descargando el modelo de risa (1,3 GB, solo la primera vez)",
                                "Descargando el modelo de voz (2 GB, solo la primera vez)"])

    def test_cancelling_midway_ends_the_process(self):
        cancel = threading.Event()

        def log(line):
            if line == "esperando":
                cancel.set()

        self.assertIsNone(self.transcribe("wait", cancel=cancel, log_cb=log))
        self.assertIsNotNone(self.processes[0].returncode)
        self.assertFalse((self.folder / "words.json").exists())
        self.assertTrue(torch_worker._TURN.acquire(blocking=False))
        torch_worker._TURN.release()


class FingerprintTests(unittest.TestCase):
    def test_changing_the_engine_never_repeats_whisper(self):
        engine, runs = ["cpu"], []

        def extract(_source, _track, destination, **_kwargs):
            Path(destination).parent.mkdir(parents=True, exist_ok=True)
            Path(destination).write_bytes(b"flac")

        def transcribe(_audio, destination, **_kwargs):
            runs.append(engine[0])
            word = {"word": "hola", "start": 1.0, "end": 1.4, "prob": .9}
            editorial_io.atomic_write_json(Path(destination) / "words.json", [word])
            editorial_io.atomic_write_json(Path(destination) / "segments.json",
                                           [{"start": 1.0, "end": 1.4, "text": "hola", "words": [word]}])
            return {"device": engine[0]}

        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch("medios.fingerprint", return_value={"hash": "x"}), \
                mock.patch("medios.extraer_pista", side_effect=extract), \
                mock.patch("medios.decodifica_ventanas", return_value=True), \
                mock.patch("medios.inspeccionar", return_value={
                    "path": "voz.wav", "duracion": 9.0, "pistas": [{"idx": 0, "delta": 0.0}]}), \
                mock.patch("editorial_pipeline._preflight"), \
                mock.patch("core.transcribe", side_effect=transcribe), \
                mock.patch("core.align_transcription", return_value=True) as align:
            source = Path(temporary) / "source.wav"
            source.write_bytes(b"audio")

            def run(device, project, **steps):
                editorial_pipeline.run({
                    "source": str(source), "project_dir": str(Path(temporary) / project),
                    "tracks": [{"stream_index": 0}],
                    "transcription": {"model": "small", "device": device},
                    "steps": {"prosody": False, "laughter": False, **steps}})
                return Path(temporary) / project / "editorial/.work/manifests"

            for saved in ("cpu", "auto", "cuda"):
                engine[0] = "cpu"
                manifests = run(saved, saved)
                engine[0] = "mps"
                self.assertEqual(run("auto", saved), manifests)
            self.assertEqual((runs, align.call_count), (["cpu"] * 3, 3))
            # Sin alinear, y alineado después con otro motor.
            run("cpu", "late", align=False)
            run("auto", "late")
            self.assertEqual((len(runs), align.call_count), (4, 4))

            manifests = run("auto", "new")
            whisper = editorial_io.read_json(manifests / "whisper_A.json")
            self.assertEqual(whisper["extra"]["device"], "mps")
            extract_digest = editorial_io.read_json(manifests / "extract_A.json")["result_digest"]
            self.assertEqual(whisper["key"], editorial_io.digest_json({
                "pipeline": editorial_pipeline.PIPELINE_VERSION, "source": {"hash": "x"},
                "params": {"model": "small", "language": "es", "device": "auto"},
                "dependencies": {"extract_A": extract_digest}}))

    def test_manual_pipeline_reuses_the_transcription_of_another_engine(self):
        def params(device, model="small"):
            return {"params": lambda _ctx: {"modelo": model, "device": device}}

        saved = pipeline._params_hash(None, params("cpu"))
        self.assertTrue(pipeline._params_iguales(None, params("auto"), saved))
        self.assertFalse(pipeline._params_iguales(None, params("auto", "medium"), saved))


def tiny_model(path, *, state=8, mels=4, vocab=51865, dtype=np.float16):
    """Un model.bin inventado con una capa por lado. Devuelve sus variables."""
    rng = np.random.default_rng(3)
    raw = {"encoder/num_heads": np.array(2, np.int16)}

    def put(name, *shape):
        raw[name] = rng.normal(0, .3, shape).astype(dtype)

    def linear(name, rows, columns, *kernel):
        put(name + "/weight", rows, columns, *kernel)
        put(name + "/bias", rows)

    def norm(name):
        raw[name + "/gamma"], raw[name + "/beta"] = np.ones(state, dtype), np.zeros(state, dtype)

    linear("encoder/conv1", state, mels, 3)
    linear("encoder/conv2", state, state, 3)
    put("encoder/position_encodings/encodings", 1500, state)
    put("decoder/position_encodings/encodings", 448, state)
    put("decoder/embeddings/weight", vocab, state)
    for side in ("encoder", "decoder"):
        layer = f"{side}/layer_0"
        linear(layer + "/self_attention/linear_0", 3 * state, state)
        linear(layer + "/self_attention/linear_1", state, state)
        linear(layer + "/ffn/linear_0", 4 * state, state)
        linear(layer + "/ffn/linear_1", state, 4 * state)
        for name in (side, layer + "/self_attention", layer + "/ffn"):
            norm(name + "/layer_norm")
    linear("decoder/layer_0/attention/linear_0", state, state)
    linear("decoder/layer_0/attention/linear_1", 2 * state, state)
    linear("decoder/layer_0/attention/linear_2", state, state)
    norm("decoder/layer_0/attention/layer_norm")

    def text(value):
        return struct.pack("<H", len(value) + 1) + value.encode() + b"\0"

    kinds = {np.dtype(kind): number for number, kind in whisper_weights.DTYPES.items()}
    with open(path, "wb") as stream:
        stream.write(struct.pack("<I", 6) + text("WhisperSpec") + struct.pack("<II", 3, len(raw)))
        for name, value in raw.items():
            stream.write(text(name) + struct.pack(f"<B{value.ndim}I", value.ndim, *value.shape))
            stream.write(struct.pack("<BI", kinds[value.dtype], value.nbytes) + value.tobytes())
        stream.write(struct.pack("<I", 1) + text("decoder/projection/weight") + text("decoder/embeddings/weight"))
    return raw


class WeightTests(unittest.TestCase):
    def test_names_and_shapes_of_a_minimal_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "model.bin"
            raw = tiny_model(path, vocab=20)
            read = whisper_weights.read(path)
            self.assertEqual(set(read), {*raw, "decoder/projection/weight"})
            for name, value in raw.items():
                np.testing.assert_array_equal(read[name], value)
            named = {name: np.array(value) for name, value in whisper_weights.named(read).items()}
            tiny_model(path, vocab=20, dtype=np.int8)
            with self.assertRaisesRegex(ValueError, "cuantizado"):
                whisper_weights.read(path)
            path.write_bytes(b"\6\0\0\0\6\0Otro!\0")
            with self.assertRaises(ValueError):
                whisper_weights.read(path)
        self.assertEqual(named["encoder.conv1.weight"].shape, (8, 4, 3))
        self.assertEqual(named["decoder.token_embedding.weight"].shape, (20, 8))
        self.assertEqual(sum(name.startswith("decoder.blocks.0.") for name in named), 26)
        own, cross = (raw[f"decoder/layer_0/{part}/weight"] for part in ("self_attention/linear_0", "attention/linear_1"))
        for number, part in enumerate(("query", "key", "value")):
            np.testing.assert_array_equal(named[f"decoder.blocks.0.attn.{part}.weight"], own[8 * number:8 * number + 8])
        for number, part in enumerate(("key", "value")):
            np.testing.assert_array_equal(named[f"decoder.blocks.0.cross_attn.{part}.weight"],
                                          cross[8 * number:8 * number + 8])

    @unittest.skipUnless(importlib.util.find_spec("torch") and importlib.util.find_spec("faster_whisper"), "torch")
    def test_decoder_follows_whisper_rules_and_refuses_nan(self):
        from whisper_metal import MetalWhisper, dtw
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            tiny_model(folder / "model.bin")
            model = MetalWhisper(whisper_weights.read(folder / "model.bin"), {"alignment_heads": [[0, 1]]},
                                 None, device="cpu")
        encoded = model.encode(np.zeros((1, 4, 3000), np.float32))
        prompt = [model.sot, 50262, 50359]
        found = [*model.generate(encoded, [prompt], suppress_tokens=[7], max_length=40)[0].sequences_ids,
                 *model.generate(encoded, [prompt], suppress_tokens=[7], max_length=40, beam_size=1,
                                 num_hypotheses=5, sampling_topk=0, sampling_temperature=.6)[0].sequences_ids]
        self.assertEqual(len(found), 6)
        for tokens in found:
            self.assertTrue(0 <= tokens[0] - model.first_mark <= 50)
            marks = [token for token in tokens if token >= model.first_mark]
            self.assertEqual(marks, sorted(marks))
            self.assertFalse({7, model.no_marks} & set(tokens))
        aligned, empty = model.align(encoded, prompt, [[10, 11, 12], []], 3000)
        self.assertEqual((len(aligned.text_token_probs), empty.alignments), (3, []))
        self.assertEqual(aligned.alignments[-1], (3, 1499))
        self.assertEqual(dtw(np.array([[0., 9, 9], [9, 0, 0]])), [(0, 0), (1, 1), (1, 2)])
        model.w["decoder.ln.bias"][0] = float("nan")
        with self.assertRaises(FloatingPointError):
            model.generate(encoded, [prompt], max_length=40)


if __name__ == "__main__":
    unittest.main()
