import queue
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import automatico_ui
import project_store as ps
import project_ui
from editorial_io import atomic_write_json, forget_project, read_json


class Rescue(unittest.TestCase):
    """Cerrar, abrir y guardar cuando el proyecto no se puede escribir."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        project = ps.Project(self.root / "Episodio")
        project.create()
        self.addCleanup(forget_project, project.file)
        self.said = []
        w = SimpleNamespace(
            f=Mock(), info=None, listeners={}, flow=Mock(running=False), agent=Mock(working=False),
            timing=Mock(busy=lambda: False),
            codex=Mock(busy=False), sources=Mock(loading=False), editor=Mock(status=self.said.append),
            review_list=Mock(), _append_log=self.said.append)
        with patch("app_paths.STATE_DIR", self.root / "estado"):
            self.p = project_ui.Projects(w)
        self.p.activate(project)
        self.project, self.moved = project, self.root / "Movido"
        self.p.capture = lambda: ps.snapshot(editor={"position": 7})
        self.asked, self.answers = [], []

        def ask(dialog_parent, title, heading, text, answers):
            self.asked.append((heading, text, [value for _, value in answers]))
            return Mock(ask=lambda: self.answer())

        for name, value in (("Question", ask), ("messagebox", Mock()), ("filedialog", Mock())):
            patcher = patch.object(project_ui, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self):
        value = self.answers.pop(0)
        return value() if callable(value) else value

    def test_a_missing_folder_never_traps_the_person(self):
        self.project.root.rename(self.moved)
        self.assertFalse(self.p.flush(automatic=True))
        self.assertEqual(self.asked, [])
        self.assertIn("No se encuentra la carpeta del proyecto", self.said[-1])
        self.answers = [None]
        self.assertFalse(self.p.flush(leave="Cerrar sin guardar"))
        if sys.platform == "darwin":
            self.assertIn(f"Ahora está en {self.moved}.", self.asked[-1][1])
        self.assertEqual(self.asked[-1][2], ["find", "retry", "leave"])
        self.answers = ["retry", "leave"]
        self.assertTrue(self.p.flush(leave="Cerrar sin guardar"))
        self.assertFalse(self.project.root.exists())

        def comes_back():
            self.moved.rename(self.project.root)
            return "retry"

        self.answers = [comes_back]
        self.assertTrue(self.p.flush())
        self.assertEqual(self.asked[-1][2], ["find", "retry"])
        self.assertEqual(read_json(self.project.file)["editor"], {"position": 7})

    def test_the_agent_leaves_one_project_and_opens_the_other(self):
        seen, w = [], self.p.w
        w.agent.reset.side_effect = lambda: seen.append(("suelta", self.p.current))
        w.agent.load.side_effect = lambda: seen.append(("abre", self.p.current))
        w.flow.reset.side_effect = lambda: seen.append(("prepara", self.p.current))
        other = ps.Project(self.root / "Otro")
        other.create()
        self.addCleanup(forget_project, other.file)
        self.p.activate(other)
        self.assertEqual(seen, [("suelta", self.project), ("prepara", self.project), ("abre", other)])
        self.p.activate(other)  # Guardar otra vez el mismo no lo suelta.
        self.assertEqual(len(seen), 3)

    def test_a_folder_with_things_asks_only_for_another_folder(self):
        busy = self.root / "Grabaciones"
        busy.mkdir()
        (busy / "Micro.wav").touch()
        self.p.empty = Mock()
        pick, error = project_ui.filedialog.askdirectory, project_ui.messagebox.showerror
        pick.side_effect = [str(busy), str(self.root / "Nuevo")]
        self.assertTrue(self.p.new())  # «Preparar episodio» sigue con los archivos que ya se eligieron.
        self.assertIn("carpeta vacía", error.call_args.args[1])
        self.assertEqual(self.p.empty.call_args.args[0].root, self.root / "Nuevo")
        pick.side_effect = [str(busy), ""]
        self.assertFalse(self.p.new())
        self.assertFalse(self.p.new(busy))  # Sin selector no se vuelve a pedir.
        self.assertEqual((self.p.empty.call_count, error.call_count), (1, 3))
        self.assertEqual([path.name for path in busy.iterdir()], ["Micro.wav"])

    def test_saving_includes_the_note_being_written(self):
        note = self.p.w.editor._marca_prompt
        self.assertTrue(self.p.flush(automatic=True))  # Este no parte en varios cambios lo que se escribe.
        note.assert_not_called()
        self.assertTrue(self.p.flush())
        note.assert_called_once_with()

    def test_a_copy_includes_the_note_or_says_that_it_could_not_be_saved(self):
        note, self.p.open_data = self.p.w.editor._marca_prompt, Mock()
        note.side_effect = lambda: self.said.append("nota")
        project_ui.filedialog.askdirectory.side_effect = lambda **_: self.said.append("carpeta") or "Copia"
        self.p.save_as()
        self.assertEqual(self.said, ["nota", "carpeta"])
        note.side_effect = OSError("Disco de solo lectura")
        self.p.save_as()
        self.assertIn("No se ha guardado la nota", self.said[2])
        self.assertEqual(self.p.open_data.call_count, 2)

    def test_the_copy_that_was_not_opened_stays_as_a_version(self):
        self.p.flush()
        self.p.open_data, last = Mock(), {"copia": "lo que solo estaba aquí"}
        atomic_write_json(self.project.recovery, last)
        with patch.object(ps.Project, "open_state", lambda project, path: (project.load(), "Faltan archivos.")):
            for answer, fails in ((True, None), (False, OSError("Disco de solo lectura")), (False, None)):
                project_ui.messagebox.askyesno.return_value = answer
                with patch("project_ui.os.replace", side_effect=fails) if fails else nullcontext():
                    self.p.open(self.project.file)
                self.assertEqual(self.project.recovery.exists(), bool(answer or fails))
        self.assertEqual(read_json(self.project.versions()[0]), last)
        self.assertEqual(self.p.open_data.call_count, 3)

    def test_the_question_about_the_last_copy_says_what_each_answer_does(self):
        opened, ask = [], project_ui.messagebox.askyesno
        self.p.open_data = lambda project, data, recovered: opened.append((data["editor"], recovered))
        copy, now = {"position": 1}, {"position": 2}
        state = {"last": now, "warning": "Faltan archivos."}

        def open_state(project, path):
            project.last = state["last"] and {"editor": state["last"]}
            return {"editor": copy}, state["warning"]

        with patch.object(ps.Project, "open_state", open_state), patch.object(ps.Project, "load", lambda p: p.last):
            for last, path, no in ((now, self.project.file, now), (None, self.project.file, None),
                                   (now, self.project.recovery, None)):
                state["last"] = last
                for answer, expected in ((True, copy), (False, no)):
                    opened.clear()
                    ask.return_value = answer
                    self.p.open(path)
                    self.assertEqual(opened, [(expected, answer)] if expected else [])
                self.assertIn("No: abrir el proyecto como está" if no else "No: no abrir nada", ask.call_args.args[1])
            state["warning"] = None
            ask.reset_mock()
            opened.clear()
            self.p.open(self.project.file)
            ask.assert_not_called()
            self.assertEqual(opened, [(copy, False)])

    def test_opening_says_that_the_marks_could_not_be_read(self):
        w = self.p.w = MagicMock()
        w.editor._dur.return_value = 10
        for unreadable in (False, True):
            w.editor.reg.ilegible, self.p.pending = unreadable, {"mode": "source"}
            self.p.restore()
            self.assertEqual((w._append_log.call_count, w.f.after.call_count), (unreadable, unreadable))
        self.assertIn("zonas y las notas", w.f.after.call_args.args[2])

    def test_an_open_project_is_watched_from_the_start(self):
        self.project.root.rename(self.moved)
        with self.assertRaisesRegex(OSError, "carpeta del proyecto «Episodio»"):
            atomic_write_json(self.project.root / "AI/flujo.json", {})
        self.assertFalse(self.project.root.exists())

    def test_another_project_starts_with_the_whole_review_list(self):
        show = self.p.w.review_list.show
        show.reset_mock()
        self.p.activate(self.project)
        show.assert_not_called()  # Volver a leer el mismo no toca lo que se estaba mirando.
        self.p.activate(None)
        show.assert_called_once_with()

    def test_what_is_saved_notes_the_originals_it_came_from(self):
        w, folder = MagicMock(), self.project.new_folder()
        w.info = {"path": str(folder / "Secuencia.tseq"), "sequence": {}, "_sources": {"/A.wav": (1.0, {"size": 5})}}
        self.p.w = w
        with patch.object(ps, "snapshot") as snapshot:
            project_ui.Projects.capture(self.p)
        self.assertEqual(snapshot.call_args.args[-1], {"/A.wav": {"size": 5}})

    def test_the_moved_folder_receives_what_was_not_saved(self):
        other = ps.Project(self.root / "Otro")
        other.create()
        other.save(ps.snapshot(editor={"position": 1}))
        other.release()
        self.project.root.rename(self.moved)
        # Sin rastro de dónde está, por ejemplo con el disco vuelto a conectar en otro sitio, se busca a mano.
        project_ui.filedialog.askdirectory.side_effect = [str(other.root), str(self.moved)]
        self.answers = ["find", "find"]
        with patch.object(ps.Project, "moved", None):
            self.assertTrue(self.p.flush(leave="Cerrar sin guardar"))
        self.assertIn("no es la de este proyecto", project_ui.messagebox.showerror.call_args.args[1])
        self.assertEqual(read_json(self.moved / ps.NAME)["editor"], {"position": 7})
        self.assertEqual(read_json(other.file)["editor"], {"position": 1})
        self.assertFalse(self.project.root.exists())
        # Al final no se fue. Guardar la vuelve a pedir y continúa allí.
        if sys.platform != "darwin":  # macOS ya sabe cuál es.
            project_ui.filedialog.askdirectory.side_effect = [str(self.moved)]
        self.answers = ["find"]
        self.p.open_data = Mock()
        self.assertFalse(self.p.save())
        self.assertEqual(self.p.open_data.call_args.args[0].root, self.moved)

    def test_a_full_disk_can_be_left_or_copied_elsewhere(self):
        self.p.choose = lambda: str(self.root / "Copia")
        self.p.open_data = Mock()
        with patch("project_store.atomic_write_json", side_effect=OSError(28, "No space left on device", "x")):
            self.assertFalse(self.p.save())
            project_ui.messagebox.showerror.assert_called_with("Guardar proyecto", "No queda espacio en el disco.")
            self.answers = ["leave"]
            self.assertTrue(self.p.flush(leave="Cerrar sin guardar"))
            self.assertEqual(self.asked[-1][2], ["retry", "leave"])
            self.p.save_as()
        self.assertEqual(self.p.open_data.call_args.kwargs, {"destination": str(self.root / "Copia")})

    def test_a_new_project_can_be_started_without_saving(self):
        self.project.root.rename(self.moved)
        self.p.empty = self.p.activate
        self.answers = ["leave"]
        self.assertTrue(self.p.new(self.root / "Nuevo"))
        self.assertEqual(self.p.current.root, self.root / "Nuevo")
        # El anterior quedó libre: se puede abrir desde donde está ahora.
        ps.Project(self.moved).reserve()

    def test_a_changed_original_is_asked_for_like_a_missing_one(self):
        paths = {name: self.root / name for name in ("A.wav", "B.wav", "C.wav")}
        paths["A.wav"].touch()
        paths["B.wav"].touch()
        data = {"active": "0" * 32, "editor": {}, "sequence": {"tracks": [{"path": str(p)} for p in paths.values()]}}
        found = [str(self.root / "malo.wav"), str(self.root / "bueno.wav"), ""]
        for path in found[:2]:
            Path(path).touch()
        project_ui.filedialog.askopenfilename.side_effect = found
        project, w = Mock(), self.p.w
        w._background = lambda work, label: work()
        w.events, w.worker = queue.Queue(), Mock()
        w.f.after = lambda _ms, fn: fn()
        w._set_processing = w.pipeline_title = Mock()
        project.prepare.side_effect = [ps.ChangedMedia([str(paths["B.wav"])]), ps.ChangedMedia([str(paths["C.wav"])])]
        self.p.open_data(project, data)
        for _ in range(2):
            w.listeners["project"](w.events.get_nowait())
        titles = [call.kwargs["title"] for call in project_ui.filedialog.askopenfilename.call_args_list]
        self.assertRegex(titles[0], "No se encuentra «C.wav»")
        self.assertRegex(titles[1], "«B.wav» ya no es el archivo")
        self.assertRegex(titles[2], "no es el original de «C.wav»")
        self.assertEqual(project.prepare.call_args.args[1],
                         {str(paths["C.wav"]): found[0], str(paths["B.wav"]): found[1]})
        self.assertEqual(self.said[-1], "No se ha abierto el proyecto. Falta el original de «C.wav».")
        self.assertFalse(w.sources.loading)


class Output(unittest.TestCase):
    def test_a_short_keeps_its_name_when_exported_from_output(self):
        lent = SimpleNamespace(doc={"short_id": "short-002"}, title="¿Pan: sí o no?")
        w = SimpleNamespace(f=Mock(), info={"path": "/x/Secuencia.tseq"}, listeners={},
                            montage=SimpleNamespace(mode="montage", lent=lent, doc=lent.doc))
        p = project_ui.Projects(w)
        p.ready = p.flush = lambda: True
        with patch.object(project_ui.filedialog, "asksaveasfilename", return_value="") as ask:
            p.export_timeline(".fcpxml")
            w.montage.lent = None
            p.export_timeline()
        self.assertEqual([c.kwargs["initialfile"] for c in ask.call_args_list],
                         ["02 ¿Pan sí o no.fcpxml", "Montaje.xml"])

    def test_the_questions_come_up_over_the_window_that_exports(self):
        w = MagicMock(info={"path": "/x/Secuencia.tseq"}, listeners={}, trims=None)
        w.montage.mode, w.montage.lent, w.codex.review.pending = "source", None, True
        p, main, cameras = project_ui.Projects(w), w.f.winfo_toplevel(), Mock()
        p.ready = p.flush = lambda: True
        with patch.object(project_ui, "DraftDialog") as draft, \
                patch.object(project_ui.filedialog, "asksaveasfilename", return_value="") as ask:
            p.export_timeline(parent=cameras)  # «Cámaras y voces» no se queda detrás de la principal.
            p.export_timeline()
        self.assertEqual([call.args[0] for call in draft.call_args_list], [cameras, main])
        self.assertEqual([call.kwargs["parent"] for call in ask.call_args_list], [cameras, main])

    def test_the_timeline_tells_which_originals_are_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder) / "a.wav"
            here.touch()
            rows = [{"path": path} for path in (str(here), f"{folder}/b.mov", f"{folder}/b.mov")]
            w = MagicMock(info={"path": f"{folder}/Secuencia.tseq", "sequence": {"tracks": rows}}, trims=None,
                          events=queue.Queue(), _skip_intervals=[])
            w.timing.busy.return_value = w.codex.busy = w.codex.review.pending = False
            w.editor.reg, w.angles.frozen.return_value = None, None
            w._background = lambda work, label: work()
            w.montage.doc = {"clips": [1]}
            for mode, program in (("source", True), ("montage", False)):  # Un short abierto también es un montaje.
                w.montage.mode = mode
                with patch("timeline_exchange.write", return_value=Path("/x/u9.xml")):
                    project_ui.Projects(w).write_timeline("/x/u9.xml")
                event = w.events.get_nowait()
                self.assertEqual((event["missing"], event["program"]), (["b.mov"], program))
                self.assertIs(event["edition"], w.flow._signature.return_value)

    def test_the_draft_is_asked_before_rendering_with_trims(self):
        def cuts(*enabled):
            return {"cuts": [{"t_ini": i, "t_fin": i + 1, "enabled": on, "origin": "ai"} for i, on in enumerate(enabled)]}

        w = Mock(processing=False, trims=cuts(True, False), info={"path": "/x/Secuencia.tseq"})
        w._export_format = lambda: "h264"
        w.projects.exports = lambda _: None
        accept = w.codex.review.accept
        accept.side_effect = lambda ask: setattr(w, "trims", cuts(True, True))
        export = lambda: automatico_ui.AutomaticWorkspace._export_trims(w)
        with patch.object(automatico_ui, "dialogs") as dialogs, patch.object(automatico_ui, "messagebox") as box:
            dialogs.open_dir.return_value = None
            w.projects.ask_draft.return_value = None
            export()
            dialogs.open_dir.assert_not_called()
            w.projects.ask_draft.return_value = "ignore"
            export()
            accept.assert_not_called()
            self.assertEqual(dialogs.open_dir.call_count, 1)
            w.trims = cuts()  # Solo hay propuestos: la pregunta va antes que el aviso.
            w.projects.ask_draft.return_value = "apply"
            export()
            accept.assert_called_once_with(ask=False)
            self.assertEqual(dialogs.open_dir.call_count, 2)
            box.showinfo.assert_not_called()

    def test_the_external_review_is_only_outdated_if_it_was_asked_for(self):
        with tempfile.TemporaryDirectory() as folder:
            w = Mock(trims=None, trims_path=Path(folder) / "trims.json", _review_stale=True)
            show = lambda: (automatico_ui.AutomaticWorkspace._refresh_trims_status(w),
                            w.inspector.editing.show_trims.call_args.args[1])[1]
            self.assertFalse(show())
            (Path(folder) / "trim-agent-request.md").touch()
            self.assertTrue(show())
            w._review_stale = False
            self.assertFalse(show())

    def test_new_silences_respect_the_protected_zones(self):
        def zone(state, a, b):
            return {"item_id": state, "state": state, "ranges": [{"t_ini": a, "t_fin": b}]}

        with tempfile.TemporaryDirectory() as folder:
            master = Path(folder) / "m.json"
            master.write_text('{"media": {"duration": 9.0}, "tracks": {}}')
            w = Mock(plan=None, info={"path": "x"}, events=queue.Queue())
            w._master_path = lambda: master
            w._silence_params = lambda: {"min_gap": 1.0, "keep_before": .1, "keep_after": .1}
            w._selected_tracks = lambda: [{"stream_index": 0, "label": "Ana"}]
            w._background = lambda work, label: work()
            w.layers.all.return_value = [{"layer_id": "autor", "items": [zone("accepted", 1.0, 2.0), zone("proposed", 5.0, 6.0)]}]
            apply, request = Mock(), Mock()
            with patch.multiple(automatico_ui.editorial_trims, analyze_silences=Mock(return_value={"stats": {}}),
                                apply_silence_analysis=apply, write_review_package=request, BoundaryIndex=Mock()):
                automatico_ui.AutomaticWorkspace._analyze_silences(w)
            self.assertEqual(apply.call_args.args[2], [(1.0, 2.0)])
            request.assert_not_called()  # Nadie ha pedido que otro agente los revise.
            while (event := w.events.get())["tipo"] != "trims_loaded":
                pass
            self.assertIn("Sin contar Ana: falta transcribir.", event["message"])

    def test_a_montage_from_the_ai_does_not_replace_one_that_could_not_be_read(self):
        with tempfile.TemporaryDirectory() as folder:
            path, proposal = Path(folder) / "montaje.json", Path(folder) / "montaje.proposed.json"
            path.write_text("{otra versión")
            proposal.write_text("{}")
            w = Mock(events=queue.Queue(), _background=lambda work, label: work())
            w.montage = Mock(path=path, damaged=True, own=None)

            def write(*_, **__):
                path.write_text("{}")
                return {}, {}, "Montaje importado."

            with patch("editorial_montaje.import_proposal", write), patch("editorial_montaje.topics_layer_of"):
                automatico_ui.AutomaticWorkspace._import_montage(w, proposal)
            kept, = Path(folder).glob("montaje-dañado-*.json")
            self.assertEqual((path.read_text(), kept.read_text()), ("{}", "{otra versión"))
            self.assertIn(kept.name, w.events.get()["message"])

    def test_a_damaged_transcript_says_how_to_redo_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.json"
            path.write_text('{"tracks": [')
            w = Mock(info={"path": "x"}, _background=lambda work, label: work())
            w.projects.current = None
            with self.assertRaisesRegex(ValueError, "Procesar pistas"):
                automatico_ui.AutomaticWorkspace._load_project(w, path)

    def test_a_microphone_left_alone_is_not_compared(self):
        app, w = automatico_ui.AutomaticWorkspace, Mock(info={}, layers=Mock(store=None))
        w.mics.options = lambda i: {"focus": True, "sample": None, "protected": []}  # Se activó al llegar el segundo.
        w._selected_tracks = lambda: app._selected_tracks(w)
        for voices, focus in (([True, True], [True, True]), ([True, False], [False]), ([True], [False])):
            w.track_widgets = [{"idx": i, "selected": Mock(**{"get.return_value": on}),
                                "label": Mock(**{"get.return_value": f"Mic {i}"})} for i, on in enumerate(voices)]
            w.info = {"pistas": voices}
            self.assertEqual([track["focus"] for track in app._voices_to_process(w)], focus)

    def test_a_change_of_tracks_keeps_its_own_message(self):
        said = "Cambio de pistas deshecho · se quita V3"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "editorial/m.json"
            atomic_write_json(path, {"schema": "editorial-master/1", "tracks": {}})
            for pending, recovered, title in ((Mock(), False, "Proyecto abierto"), (Mock(), True, "Proyecto recuperado"),
                                              (None, True, said)):
                w = Mock(info={"path": str(path.parents[1] / "Secuencia.tseq")}, events=queue.Queue(),
                         _background=lambda work, label: work())
                w.projects.pending, w.projects.recovered = pending, recovered
                w.pipeline_title.cget.return_value = said
                w._opening = automatico_ui.AutomaticWorkspace._opening.fget(w)
                with patch("podcast_export.source_matches"), patch("medios.inspeccionar"):
                    automatico_ui.AutomaticWorkspace._load_project(w, path)
                self.assertEqual(w.events.get()["title"], title)

    def drain(self, *events, **fields):
        """El workspace que recibe esos avisos. Su último mensaje está en `editor.status`."""
        w = Mock(**{"events": queue.Queue(), "listeners": {}, "result": None, "stage_labels": {}, "_poll_counter": 0, **fields})
        w.codex.busy = False
        for name in ("_say", "_on_trims_loaded"):
            setattr(w, name, getattr(automatico_ui.AutomaticWorkspace, name).__get__(w))
        w._master_path = lambda: Path("/x/m.json")
        for event in events:
            w.events.put(event)
        automatico_ui.AutomaticWorkspace._drain(w)
        return w

    def test_every_job_that_ends_tells_it_in_the_status(self):
        rows = [
            ({"tipo": "ui_done", "result": {"master": "/x/m.json"}}, "Transcripción lista."),
            ({"tipo": "plan_loaded", "plan": {"chunks": [1, 2]}}, "Propuesta lista: 2 bloques."),
            ({"tipo": "montage_imported", "message": "Montaje importado."}, "Montaje importado."),
            ({"tipo": "review_written", "request": "x.md", "hint": "Pide a la AI la Tarea 4."}, "Pide a la AI la Tarea 4."),
            ({"tipo": "export_done", "path": "/x/podcast-1"}, "Archivos exportados · podcast-1"),
            ({"tipo": "export_done", "path": "/x/podcast-2", "montage": True}, "Montaje exportado · podcast-2"),
            ({"tipo": "trims_loaded", "master": "/x/m.json", "path": "/x/trims.json", "doc": {"cuts": [], "revision": 1},
              "message": "Silencios: 7 recortes."}, "Silencios: 7 recortes."),
        ]
        for event, said in rows:
            with self.subTest(said):
                w = self.drain(event, trims=None)
                self.assertTrue(w.editor.status.call_args.args[0].startswith(said), w.editor.status.call_args)

    def test_a_timeline_with_originals_that_are_gone_says_which(self):
        def say(*missing):
            event = {"tipo": "timeline_done", "path": Path("/x/u9.xml"), "program": True, "missing": list(missing)}
            return self.drain(event).editor.status.call_args.args[0]

        self.assertEqual(say(), "Timeline exportado · u9.xml")
        self.assertEqual(say("a.mov"), "Timeline exportado · u9.xml. Falta el original «a.mov».")
        self.assertEqual(say(*"abcde"), "Timeline exportado · u9.xml. Faltan los originales «a», «b», «c» y 2 más.")

    def test_analyzing_silences_twice_is_one_step_of_the_history(self):
        """Un doble clic. El segundo análisis empieza cuando el primero ya acabó."""
        media = {"fingerprint": {"size": 1, "hash_muestreado": "m", "inventario_sha256": "i"}, "duration": 60.0}
        with tempfile.TemporaryDirectory() as folder:
            master = Path(folder) / "master.json"
            atomic_write_json(master, {"media": media, "tracks": {}})
            w = Mock(info={"path": "/x/a.mov"}, events=queue.Queue())
            w._master_path = lambda: master
            w._silence_params = lambda: {"min_gap": gap, "keep_before": .1, "keep_after": .1}
            w.layers.all.return_value = []
            w._background = lambda work, label: work()
            w._selected_tracks = list
            found = {"version": 1, "analyzed_at": "", "tracks_measured": [], "stats": {}, "cuts": [
                {"t_ini": 5.0, "t_fin": 9.0, "reason": "Silencio", "enabled": True}]}
            changed = []
            for gap in (1.0, 1.0, 2.0):
                analysis = dict(found, params={"min_gap": gap, "min_cut": 0.1})
                with patch.object(automatico_ui.editorial_trims, "analyze_silences", return_value=analysis), \
                        patch.object(automatico_ui.editorial_trims, "BoundaryIndex"):
                    automatico_ui.AutomaticWorkspace._analyze_silences(w)
                event = w.events.get_nowait()
                changed.append((event["trims_before"] != event["doc"], "⌘Z los deshace" in event["message"]))
        self.assertEqual(changed, [(True, True), (False, False), (True, True)])

    def test_neither_the_title_nor_the_cycle_keep_an_earlier_result(self):
        w = self.drain({"tipo": "edits_load_failed", "master": "/x/m.json", "error": "No vale."})
        w.activity.error.assert_called_once_with(False)  # Si no, seguiría diciendo «Proyecto recuperado».
        w = self.drain({"tipo": "plan_loaded", "plan": {"chunks": [1]}}, trims=None, _last_import_error="No vale.")
        self.assertIsNone(w._last_import_error)

    def test_a_job_that_stops_leaves_no_step_in_progress(self):
        for cancelled, said, step in ((True, "Operación cancelada.", "Cancelado"), (False, "No hay espacio.", "Error")):
            with self.subTest(step):
                labels = {name: Mock() for name in ("extract", "whisper", "align")}
                for label, text in zip(labels.values(), ("Listo", "En curso", "—")):
                    label.cget.return_value = text
                w = self.drain({"tipo": "ui_error", "error": "No hay espacio."}, stage_labels=labels,
                               cancel=Mock(is_set=lambda: cancelled))
                w.editor.status.assert_called_once_with(said)
                self.assertEqual(labels["whisper"].configure.call_args.kwargs["text"], step)
                labels["extract"].configure.assert_not_called()
                labels["align"].configure.assert_not_called()

    def test_what_was_open_stays_until_there_is_something_else(self):
        """Cancelar o fallar deja la transcripción y los bloques de antes. Sin ellos, el siguiente cambio los perdía."""
        def run(action):
            w = Mock(processing=False, worker=None, result={"master": "/x/m.json"}, plan={"chunks": [1]}, stage_labels={},
                     events=queue.Queue(), info={"path": "/x/Secuencia.tseq"})
            w._run_options = lambda: {"model": "m", "steps": {}, "num_speakers": None}
            w._session_dir = lambda: "/x"
            w._background = lambda work, label: self.assertRaises(ValueError, work)
            with patch.multiple(automatico_ui.editorial_pipeline, completed_work=Mock(return_value=[]),
                                run=Mock(side_effect=OSError(28, "No space left on device", "/x/m.json")),
                                apply_agent_chunks=Mock(side_effect=ValueError("No vale."))):
                action(w)
            self.assertEqual((w.result, w.plan), ({"master": "/x/m.json"}, {"chunks": [1]}))
            return w

        w = run(automatico_ui.AutomaticWorkspace.process)
        self.assertEqual(w.events.get(timeout=5), {"tipo": "ui_error", "error": "No queda espacio en el disco."})
        run(lambda w: automatico_ui.AutomaticWorkspace._import_plan(w, Path("/x/cuts.proposed.json")))

    def test_an_answer_for_layers_that_were_reloaded_frees_the_app(self):
        for kind in ("layers_imported", "topics_imported"):
            w = self.drain({"tipo": kind, "original": object(), "updated": None})
            w._background_done.assert_called_once_with()
            self.assertIn("Importa la respuesta otra vez", w.editor.status.call_args.args[0])

    def test_the_exported_file_is_not_opened_during_a_job(self):
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "Episodio.mov"
            video.touch()
            w = Mock(_export_child=(video, Path(folder) / "master.json"))
            for ready in (False, True):
                w.projects.ready.return_value = ready
                automatico_ui.AutomaticWorkspace._open_exported_child(w)
                self.assertEqual(w.editor.cargar.called, ready)

    def test_a_final_file_opens_outside_and_the_project_stays(self):
        with tempfile.TemporaryDirectory() as folder:
            (video := Path(folder) / "001.mp4").touch()
            w = Mock(_export_child=(video, None))
            for opened in (True, False):
                with patch.object(automatico_ui.dialogs, "launch", return_value=opened) as launch:
                    automatico_ui.AutomaticWorkspace._open_exported_child(w)
                launch.assert_called_once_with(video)
                self.assertEqual(w.editor.status.called, not opened)
            w.editor.cargar.assert_not_called()
            w.inspector.export.show_result.assert_not_called()

    def test_the_review_is_not_up_to_date_until_it_is_written(self):
        w = Mock(_review_stale=True, trims={"cuts": []})
        w.layers.snapshot.return_value = {"source_layers_digest": "d"}
        with patch("editorial_topics.prepare"):
            automatico_ui.AutomaticWorkspace._prepare_editorial(w)
        self.assertTrue(w._review_stale)
        self.assertFalse(self.drain({"tipo": "review_written", "request": "x.md"}, _review_stale=True)._review_stale)

    def test_one_failed_answer_does_not_stop_the_events(self):
        w = Mock()
        w._drain.side_effect = OSError(28, "No space left on device")
        with self.assertRaises(OSError):
            automatico_ui.AutomaticWorkspace._pump(w)
        w.f.after.assert_called_once_with(100, w._pump)


if __name__ == "__main__":
    unittest.main()
