import queue
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import automatico_ui
import podcast_export
from editor_medios import EditorMedios
from inspector.activity import Activity
from inspector.ai import AIView
from inspector.audio import AudioView
from inspector.export import ExportView
from inspector.state import DEFAULT_WIDTH, MIN_WIDTH, Availability, fitted_width


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.ready = Availability(
            busy=False,
            media=True,
            processed=True,
            child=False,
            plan=True,
            layers=True,
            conversation=True,
            trims_loaded=True,
            active_cuts=True,
            montage=True,
            montage_view=False,
            copy=False,
            synchronized=False,
        )

    def test_fitted_width(self):
        self.assertEqual(fitted_width(None, 1300), DEFAULT_WIDTH)
        self.assertEqual(fitted_width("invalid", 1300), DEFAULT_WIDTH)
        self.assertEqual(fitted_width(10, 1020), MIN_WIDTH)
        self.assertLess(fitted_width(430, 1006), 430)
        self.assertEqual(fitted_width(430, 1440), 430)

    def test_busy(self):
        busy = replace(self.ready, busy=True)
        for feature in (
            "codex",
            "markdown",
            "timeline",
            "blocks",
            "trimmed",
            "render_montage",
        ):
            self.assertTrue(getattr(self.ready, feature))
            self.assertFalse(getattr(busy, feature))

    def test_transcribing_is_not_blue_next_to_the_button_that_already_does_it(self):
        voice = {"idx": 0, "selected": MagicMock(), "label": MagicMock()}
        for project, prepared, transcribed, blue in ((True, None, None, False), (True, {}, None, True), (None, None, None, True),
                                                     (True, {}, "done", False)):
            w = MagicMock(track_widgets=[voice], result=None, processing=False, transcribed=transcribed)
            w.mics.enabled, w._is_child.return_value = (), False
            w.projects.current, w.flow.doc, w.agent.working = project, prepared, False
            view = SimpleNamespace(w=w, processed=False, title=MagicMock(), summary=MagicMock(), settings=MagicMock(),
                                   advanced=MagicMock(), stages=MagicMock())
            with patch("inspector.audio.lead") as lead:
                AudioView.refresh(view)
            lead.assert_called_once_with(w.run_button, blue)

    def test_derivative_and_manual_montage(self):
        child = replace(self.ready, child=True)
        self.assertFalse(child.blocks)
        self.assertTrue(child.trimmed)
        raw = replace(self.ready, processed=False)
        self.assertTrue(raw.render_montage and raw.timeline)
        self.assertFalse(raw.codex or raw.trimmed or raw.blocks)
        self.assertFalse(replace(raw, montage=False, montage_view=True).timeline)

    def test_copy_and_pending_edits(self):
        copy = replace(self.ready, copy=True)
        self.assertTrue(copy.blocks)
        self.assertFalse(copy.trimmed or copy.render_montage)
        self.assertFalse(replace(copy, synchronized=True).blocks)
        self.assertFalse(replace(self.ready, trims_loaded=False).codex)
        self.assertFalse(replace(self.ready, conversation=False).markdown)

    def export(self, state, *, pending=False, lent=None, vertical=False):
        """Lo que se lee en Salida y si «Exportar con recortes» está encendido, sin ventana."""
        view = object.__new__(ExportView)
        w = view.w = MagicMock(exchange_buttons={}, angles=SimpleNamespace(active=False))
        w.codex.review.pending, w.montage.lent, w.shorts.vertical = pending, lent, vertical
        w.montage.doc = {"keep_gaps": lent is None}
        w._export_format.return_value = "h264"
        view._view, view._render_format = None, MagicMock()
        for name in ("sequence", "render", "cuts", "clips", "blocks"):
            setattr(view, name, MagicMock())
        view.refresh(state)
        said = [label.configure.call_args.kwargs["text"] for label in (view.sequence, view.cuts, view.clips)]
        return *said, w.trim_export_button.configure.call_args.kwargs["state"]

    def test_a_file_with_several_microphones_says_that_only_one_may_be_heard(self):
        """Cada micro sale en su pista. El reproductor del sistema solo toca la primera."""
        view = ExportView.__new__(ExportView)
        w = view.w = MagicMock()
        view.destination = MagicMock()
        for fmt in ("h264", "share", "hevc", "prores"):
            for video in ({"codec": "h264"}, None):
                w._export_format.return_value = fmt
                for count, expected in ((1, False), (3, fmt != "share")):
                    w.info = {"path": "Episodio.tseq", "video": video, "pistas": [{}] * count}
                    w.format_help.cget.return_value = ""
                    view._render_format(self.ready)
                    said = w.format_help.configure.call_args.kwargs["text"]
                    self.assertEqual("suele sonar solo la primera" in said, expected, (fmt, video, count))
                    self.assertEqual("no crea un proyecto" in said, fmt == "share" and count > 1, (fmt, video, count))

    def test_exact_copy_announces_the_container_of_an_episode_with_one_file(self):
        view = ExportView.__new__(ExportView)
        w = view.w = MagicMock()
        view.destination = MagicMock()
        w._export_format.return_value = "copy"
        for files, container in ((["Coche.mp4"] * 2, "MP4"), (["Coche.mp4", "Micro.wav"], "MKV")):
            w.info = {"path": "Episodio.tseq", "video": {"codec": "h264"}, "pistas": [{}],
                      "sequence": {"tracks": [{"path": file} for file in files]}}
            view._render_format(replace(self.ready, copy=True))
            self.assertEqual(view.destination.configure.call_args.kwargs["text"].split(" · ")[0], container)

    def test_every_voice_goes_in_one_track_unless_somebody_chose_another_format(self):
        app, saved, w = automatico_ui.AutomaticWorkspace, {}, MagicMock()
        view = ExportView.__new__(ExportView)
        view.w, w._export_format = w, lambda **which: app._export_format(w, **which)
        labels = {key: spec["label"] for key, spec in podcast_export.FORMATS.items()}
        with patch("automatico_ui.hardware", load=lambda: saved, set_=lambda **new: saved.update(new)):
            for start in ({}, {"export_format": "h264"}):  # Lo guardaba cualquier otro ajuste sin que nadie lo eligiera.
                saved.clear()
                saved.update(start)
                for count, whole, blocks, said in ((1, "h264", "h264", "sin recortes."), (0, "h264", "h264", "sin recortes."),
                                                   (3, "share", "h264", "un proyecto para seguir editándolos.")):
                    w.info = {"pistas": [{}] * count}
                    self.assertEqual((w._export_format(), w._export_format(blocks=True)), (whole, blocks))
                    self.assertTrue(view._blocks().endswith(said), view._blocks())
            for fmt, label in labels.items():
                app._format_changed(w, label)
                self.assertEqual({w._export_format(), w._export_format(blocks=True)}, {fmt})
                self.assertEqual("no se crean proyectos" in view._blocks(), fmt == "share")

    def test_export_tells_a_pending_draft_and_an_open_short(self):
        sequence, cuts, _, button = self.export(replace(self.ready, active_cuts=False), pending=True)
        self.assertIn("Hay cortes propuestos sin aplicar", sequence)
        self.assertIn("Hay cortes propuestos sin aplicar", cuts)
        self.assertEqual(button, "normal")
        self.assertEqual(self.export(replace(self.ready, active_cuts=False))[3], "disabled")
        self.assertEqual(self.export(replace(self.ready, busy=True), pending=True)[3], "disabled")
        shown = replace(self.ready, montage_view=True)
        self.assertIn("Montaje · Clips activos", self.export(shown)[0])
        sequence, _, clips, _ = self.export(shown, lent=SimpleNamespace(title="Una idea"))
        self.assertIn("Short «Una idea» · Clips activos", sequence)
        self.assertEqual(clips, "Un archivo con el short, sin huecos.")
        for lent in (SimpleNamespace(title="Una idea"), None):
            for vertical in (True, False):
                self.assertEqual("el vertical se exporta desde la ventana de shorts"
                                 in self.export(shown, lent=lent, vertical=vertical)[0], bool(lent) and vertical)

    def test_the_shorts_button_opens_their_window(self):
        w, made = MagicMock(), {}
        with patch.multiple("inspector.ai", ctk=MagicMock(), Tooltip=MagicMock(), Disclosure=MagicMock(), note=MagicMock(),
                            heading=MagicMock(), hardware=MagicMock(load=dict),
                            button=lambda _, text, command, **__: made.setdefault(text, (command, MagicMock()))[1]):
            AIView(w, MagicMock())
        made["Shorts"][0]()
        w.shorts.open.assert_called_once_with()
        w.codex.open.assert_not_called()
        made["Podcast"][0]()
        w.codex.open.assert_called_once_with("Podcast")

    def test_transcribing_again_is_only_a_step_if_something_is_missing(self):
        workspace = automatico_ui.AutomaticWorkspace

        def state(result, words, voices=(0, 1)):
            tracks = {str(n): {"stream_index": n} for n in words}
            return workspace.transcribed.fget(SimpleNamespace(
                result=result, info={"path": "/x/Episodio.tseq"}, _session_dir=lambda: root,
                _master_path=lambda: None, layers=SimpleNamespace(store=SimpleNamespace(master={"tracks": tracks})),
                _selected_tracks=lambda: [{"stream_index": n} for n in voices]))

        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(state(None, ()))
            manifests = Path(root) / "editorial" / ".work" / "manifests"
            manifests.mkdir(parents=True)
            self.assertIsNone(state(None, ()))
            (manifests / "extract.json").write_text("{}")
            self.assertEqual(state(None, ()), "partial")  # Se cortó antes de acabar.
            done = {"master": "/x/m.json"}
            self.assertEqual(state(done, (0, 1)), "done")
            self.assertEqual(state(done, (0, 1), (0,)), "done")  # Desmarcar VOZ no deja nada por hacer.
            self.assertEqual(state(done, (0,)), "partial")  # Un micro marcado después.
            self.assertEqual(state(done, ()), "done")  # La transcripción aún se está abriendo.

    def test_after_transcribing_by_hand_it_says_what_preparing_does_not_do(self):
        def said(*rows, doc=None, working=False, project=True, **sequence):
            return automatico_ui.after_words(SimpleNamespace(
                flow=SimpleNamespace(doc=doc), agent=SimpleNamespace(working=working),
                projects=SimpleNamespace(current=project), info={"sequence": {"tracks": list(rows), **sequence}}))

        voice, camera = {"kind": "audio", "path": "/x/a.wav"}, {"kind": "video", "path": "/x/c.mov"}
        self.assertIn("pulsa Sincronizar", said(voice, camera))  # Preparar da por bueno el sitio de lo transcrito.
        for rows, sequence in (((voice,), {}), ((voice, {**camera, "offset": -3.4}), {}), ((voice, camera), {"program": 90}),
                               ((voice, {**voice, "path": "/x/b.wav"}), {})):
            self.assertEqual(said(*rows, **sequence), " Para proponer los cortes, pulsa Preparar episodio.")
        for state in ({"doc": {}}, {"working": True}, {"project": None}):  # Ese botón no es lo que toca.
            self.assertEqual(said(voice, camera, **state), "")

    def test_the_empty_monitor_tells_what_is_going_on(self):
        def heading(processing=False, working=False):
            return automatico_ui.AutomaticWorkspace._welcome(SimpleNamespace(
                processing=processing, agent=SimpleNamespace(working=working),
                pipeline_title=SimpleNamespace(cget=lambda _: "Abriendo proyecto…")))[0]

        self.assertEqual(heading(), "Empieza por Preparar episodio")
        self.assertEqual(heading(working=True), "El agente se ocupa del episodio")
        self.assertEqual(heading(processing=True, working=True), "Abriendo proyecto…")

    def test_the_header_is_quiet_while_a_strip_tells_the_same(self):
        shown = {}

        class Control:
            def __init__(self, name):
                self.name = name

            def winfo_manager(self):
                return "grid" if shown.get(self.name) else ""

            def grid(self, **_):
                shown[self.name] = True

            def grid_forget(self):
                shown[self.name] = False

            def configure(self, **_):
                pass

            set = configure

        view = Activity.__new__(Activity)
        view.hushed = view.stoppable = view.measured = False
        view.percent, view.cancel, view.codex = Control("percent"), Control("cancel"), Control("codex")
        view.w = SimpleNamespace(pipeline_title=Control("title"), progress=SimpleNamespace(
            **{n: getattr(Control("progress"), n) for n in ("winfo_manager", "grid", "grid_forget", "configure")},
            set=lambda _: None), codex=SimpleNamespace(busy=False, win=None), processing=True, _worker_label="pipeline")
        view.set_busy(True)
        view.update_progress(0.4)
        heard = {"title": True, "percent": True, "progress": True, "cancel": True}
        self.assertEqual({k: shown[k] for k in heard}, heard)
        view.hush(True)
        view.update_progress(0.5)
        self.assertFalse(any(shown[k] for k in heard))
        view.hush(False)
        self.assertEqual({k: shown[k] for k in heard}, heard)
        view.hush(True)
        view.set_busy(False)
        view.hush(False)  # Lo que acabó mientras tanto no vuelve.
        self.assertEqual({k: shown[k] for k in heard}, {**dict.fromkeys(heard, False), "title": True})

    def test_the_flow_learns_that_the_sequence_was_exported(self):
        w = MagicMock(events=queue.Queue(), listeners={}, _poll_counter=0)
        event = {"tipo": "timeline_done", "path": Path("/x/Episodio.xml"), "missing": ["A001.mov"], "program": True}
        w.events.put(event)
        automatico_ui.AutomaticWorkspace._drain(w)
        w.flow.observe.assert_called_once_with(event)
        self.assertIn("«A001.mov»", w.editor.status.call_args.args[0])

    def test_playing_without_the_disk_of_an_original_names_it(self):
        with tempfile.TemporaryDirectory() as root:
            files = [Path(root) / name for name in ("A001.mov", "A002.mov", "Micro.wav")]
            for path in files:
                path.write_bytes(b"x")
            ed = SimpleNamespace(_program=None, _activas=lambda: heard, info={
                "path": f"{root}/Episodio.tseq", "video_path": str(files[0]),
                "sequence": {"tracks": [{"path": str(path)} for path in files]}})
            heard = [0, 1]
            self.assertIsNone(EditorMedios._missing(ed))
            files[1].unlink()
            self.assertIn("«A002.mov»", EditorMedios._missing(ed))
            heard = []  # Sin sonido solo hace falta la cámara que se ve.
            self.assertIsNone(EditorMedios._missing(ed))
            files[0].unlink()
            self.assertIn("«A001.mov». Conecta el disco", EditorMedios._missing(ed))
