"""Deshacer/rehacer (editorial_history.py), aritmética de edición (editorial_edits.py),
`accepted` en los recortes, `Registro.reemplazar` y los documentos de verdad que se
deshacen — todo sin Tk."""
import copy
import errno
import json
import os
import random
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_review
from test_editorial_shorts import short
from test_trims import FINGERPRINT, master_fixture, plan_fixture

import editor_medios
import editorial_edits as edits
import editorial_history as history
import editorial_layers as layers
import editorial_montaje
import editorial_shorts
import editorial_trims
import marcas
import podcast_export
import shorts_ui
from editorial_io import atomic_write_json, forget_project, read_json, watch_project
from editorial_montaje_ui import MontageController
from voice_review import REJECT, Review


class HistoryStackTests(unittest.TestCase):
    def test_undo_redo_restore_snapshots_and_new_action_discards_redo(self):
        stack = history.HistoryStack(depth=3)
        self.assertFalse(stack.can_undo())
        self.assertIsNone(stack.record("nada", {"trims": {"revision": 1}}, {"trims": {"revision": 1}},
                                       {"trims": 1}))
        one = stack.record("mover", {"trims": {"cuts": [1]}}, {"trims": {"cuts": [2]}}, {"trims": 2})
        self.assertEqual(one.expect, {"trims": 2})
        stack.record("borrar", {"trims": {"cuts": [2]}}, {"trims": {"cuts": []}}, {"trims": 3})
        self.assertEqual(len(stack), 2)
        entry = stack.undo({"trims": 3})
        self.assertEqual((entry.label, entry.before), ("borrar", {"trims": {"cuts": [2]}}))
        stack.settle(entry, {"trims": 4})
        self.assertTrue(stack.can_redo())
        again = stack.redo({"trims": 4})
        self.assertIs(again, entry)
        self.assertEqual(again.after, {"trims": {"cuts": []}})
        stack.settle(again, {"trims": 5})
        stack.undo({"trims": 5}); stack.settle(entry, {"trims": 6})
        stack.record("crear", {"trims": {"cuts": [2]}}, {"trims": {"cuts": [2, 3]}}, {"trims": 7})
        self.assertFalse(stack.can_redo())                    # la rama de redo se descarta
        with self.assertRaises(LookupError):
            stack.redo({})
        # snapshots profundos: mutar lo que se pasó no toca la entrada
        before = {"layer:x": {"items": [{"a": 1}]}}
        entry = stack.record("editar", before, {"layer:x": {"items": []}}, {"layer:x": 1})
        before["layer:x"]["items"][0]["a"] = 99
        self.assertEqual(entry.before["layer:x"]["items"][0]["a"], 1)
        # profundidad: quedan las 3 últimas
        for i in range(5):
            stack.record(f"op{i}", {"trims": {"n": i}}, {"trims": {"n": i + 1}}, {"trims": 10 + i})
        self.assertEqual(len(stack), 3)
        self.assertEqual(stack.peek_undo().label, "op4")

    def test_entry_is_discarded_when_a_document_changed_outside(self):
        stack = history.HistoryStack()
        stack.record("mover", {"trims": {"n": 1}, "lanes": ["a"]}, {"trims": {"n": 2}, "lanes": ["b"]},
                     {"trims": 2, "lanes": "abc"})
        with self.assertRaisesRegex(history.Stale, "cambió por fuera"):
            stack.undo({"trims": 9, "lanes": "abc"})            # la AI escribió trims.json
        self.assertFalse(stack.can_undo())
        self.assertFalse(stack.can_redo())
        with self.assertRaises(ValueError):
            stack.record("mal", {"a": 1}, {"b": 2}, {})
        stack.record("multi", {"trims": {"n": 1}, "lanes": ["a"]}, {"trims": {"n": 2}, "lanes": ["b"]},
                     {"trims": 2, "lanes": "abc"})
        self.assertEqual(stack.peek_undo().docs, ("trims", "lanes"))   # una sola entrada
        stack.discard(stack.peek_undo())
        self.assertEqual(len(stack), 0)

    def test_a_restoration_that_failed_can_be_repeated(self):
        stack = history.HistoryStack()
        stack.record("uno", {"trims": 0}, {"trims": 1}, {"trims": 1})
        stack.record("dos", {"trims": 1}, {"trims": 2}, {"trims": 2})
        stack.give_back(stack.undo({"trims": 2}))
        self.assertEqual((stack.peek_undo().label, stack.can_redo()), ("dos", False))
        stack.settle(stack.undo({"trims": 2}), {"trims": 1})
        stack.give_back(stack.redo({"trims": 1}))
        self.assertEqual((stack.peek_undo().label, stack.peek_redo().label), ("uno", "dos"))


class DocumentTests(test_review.Workspace):
    """Lo que se deshace, sobre los documentos de verdad y en disco."""

    FULL = "No se pudo deshacer «{}». No queda espacio en el disco. {}"

    def setUp(self):
        super().setUp()
        w = self.w
        w.listeners, w.montage_changed = {}, w.angles.edited
        w.montage = MontageController(w)
        w.montage.load(self.root / "master.json", w.layers.store.master)
        w.set_mode = w.montage.set_mode
        w.shorts = shorts_ui.Shorts(w)
        document = editorial_shorts.new_document(self.cuts["media"], self.total, [], limits={
            "min_seconds": 1, "max_seconds": 60, "minimum": 1})
        document["shorts"] = [short((1, 9, "Gancho")), short((12, 20, "Cierre"), short_id="short-002")]
        editorial_shorts.save(w.shorts.path or self.root / "views" / editorial_shorts.FILE, document)
        w.shorts.load()
        cameras = w.angles.ensure()
        cameras["cameras"] = [["A1"], ["B1"]]
        w.angles.save(cameras)

    @property
    def said(self):
        return self.w.editor.said[-1]

    def cut(self, a, b):
        self.w.layers.persist("trims:main", {"item_id": "nuevo", "label": "x", "comment": "", "state": "proposed",
                                             "ranges": [{"t_ini": a, "t_fin": b}]}, create=True)

    def documents(self):
        """Lo que se ve de cada documento. Comprueba que en disco está lo mismo."""
        w, views = self.w, self.root / "views"
        seen = {"trims": w.trims, "angles": w.angles.doc, "montaje": w.montage.own, "shorts": w.shorts.document,
                "draft-edits": w.codex.review.edits}

        def clean(doc):
            if not doc or doc.get("clips") == []:  # Un montaje vacío es como no tenerlo.
                return None
            return {k: v for k, v in json.loads(json.dumps(doc)).items() if k not in ("revision", "updated_at")}

        seen = {name: clean(doc) for name, doc in seen.items()}
        for name, doc in seen.items():
            path = views / f"{name}.json"
            if path.is_file() or name not in ("trims", "draft-edits"):  # Estos dos no se escriben hasta que se tocan.
                self.assertEqual(clean(read_json(path)) if path.is_file() else None, doc, name)
        draft = w.codex.archive().active()
        return {**seen, "voces": copy.deepcopy(w.voices.review.edits), "borrador": draft and draft["id"],
                "capas": [(row["layer_id"], row["items"]) for row in copy.deepcopy(w.layers.all())]}

    def full_disk(self, first, last=float("inf")):
        """No queda espacio desde la escritura `first` hasta la `last`."""
        count, replace = iter(range(1, 1000)), os.replace

        def write(*args, **options):
            if first <= next(count) <= last:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return replace(*args, **options)

        return patch("os.replace", write)

    def test_a_corrected_voice_and_a_shot_are_undone_one_by_one(self):
        w, states = self.w, [self.documents()]
        w.voices.change(["b1"], "A1")
        states.append(self.documents())
        w.angles.fix([(2.0, 6.0, 1)], "plano")
        states.append(self.documents())
        for redo, expected in ((False, states[1]), (False, states[0]), (True, states[1]), (True, states[2])):
            w.layers.undo(redo=redo)
            self.assertEqual(self.documents(), expected)

    def test_naming_a_voice_keeps_its_camera_after_correcting_part_of_it(self):
        """Lo corregido a mano conserva la voz de antes, y el nombre va a todo lo demás."""
        w = self.w
        for ids in ([], ["3", "4"], ["b1"]):  # Nada, un tramo suyo confirmado y uno de otro micro que era suyo.
            with self.subTest(ids=ids):
                w.voices.change(ids, "A1")
                shots, before = list(w.angles.track.shots), self.documents()
                with patch("project_ui.Prompt", lambda *_, read: Mock(ask=lambda: read("Eva"))):
                    w.voices.rename("A1")
                names = {row["id"]: row["label"] for row in w.angles.voices}
                self.assertEqual([[names[voice] for voice in seen] for seen in w.angles.doc["cameras"]],
                                 [["Ana", "Eva"] if ids else ["Eva"], ["Bruno"]])
                self.assertEqual(list(w.angles.track.shots), shots)
                after = self.documents()
                w.layers.undo()
                self.assertEqual(self.documents(), before)
                w.layers.undo(redo=True)
                self.assertEqual(self.documents(), after)
                while w.layers.history.can_undo():
                    w.layers.undo()

    def test_cameras_keep_their_people_when_another_transcript_swaps_the_letters(self):
        w, master = self.w, copy.deepcopy(self.w.layers.store.master)
        w.info["pistas"] = [{"source_fp": {"size": n, "hash_muestreado": f"m{n}", "duracion": 1.0,
                                           "inventario_sha256": f"i{n}"}, "source_index": 0} for n in range(2)]
        for index, tid in enumerate("AB"):
            master["tracks"][tid]["stream_index"] = index
        again, other = copy.deepcopy(master), {"A": "B", "B": "A"}
        again["tracks"] = {tid: copy.deepcopy(master["tracks"][other[tid]]) for tid in "AB"}
        again["speakers"] = {tid + "1": {**master["speakers"][other[tid] + "1"], "speaker_id": tid + "1", "track_id": tid}
                             for tid in "AB"}
        for tid, track in again["tracks"].items():
            for row in track["words"]:
                row.update(track_id=tid, speaker_id=tid + "1")
        for row in again["conversation"]["utterances"]:
            tid = other[row["track_id"]]
            row.update(track_id=tid, speaker_id=tid + "1")

        def open_with(transcript):
            w.layers.store = layers.LayerStore(self.root, transcript)
            w.layers.history.clear()
            w.angles.load(self.root, w.info)
            w.voices.load(Review(self.root, transcript))

        def people():
            names = {row["id"]: row["label"] for row in w.angles.voices}
            return [[names[voice] for voice in seen] for seen in w.angles.doc["cameras"]]

        def shot():
            w.angles.fix([(2.0, 6.0, 1)], "plano")
            w.layers.undo()

        for action in (shot, lambda: w.voices.change(["b1"], "B1"), lambda: w.voices.load(w.voices.review)):
            open_with(master)
            w.angles.save({**w.angles.ensure(), "cameras": [["A1"], ["B1"]]})
            open_with(again)
            action()
            self.assertEqual((people(), w.angles.doc["cameras"]), ([["Ana"], ["Bruno"]], [["B1"], ["A1"]]))
            open_with(again)
            self.assertEqual(people(), [["Ana"], ["Bruno"]])

    def test_export_follows_a_voice_that_hides_the_draft(self):
        self.propose()
        seen = []
        self.w._refresh_plan_buttons = lambda: seen.append(self.review.pending)
        self.w.voices.change(["7"], REJECT)
        self.assertEqual((self.review.pending, seen[-1:]), (False, [False]))
        self.w.layers.undo()
        self.assertEqual((self.review.pending, seen[-1]), (True, True))

    def test_an_undo_that_cannot_be_saved_leaves_everything_and_says_so(self):
        draft, _ = self.propose()
        self.review.set_keep("w24-26", True)
        before = self.documents()
        self.review.accept(ask=False)
        label, after = self.w.layers.history.peek_undo().label, self.documents()
        for write in (1, 2, 3):
            with self.subTest(write=write), self.full_disk(write, write):
                self.w.layers.undo()
                self.assertIn(self.FULL.format(label, "Todo sigue como estaba."), self.said)
                self.assertEqual(self.documents(), after)
        self.w.layers.undo()
        self.assertEqual(self.documents(), before)
        with self.full_disk(1, 1):
            self.w.layers.undo(redo=True)
        self.assertEqual(self.documents(), before)
        self.w.layers.undo(redo=True)
        self.assertEqual(self.documents(), after)

    def test_an_undo_half_done_is_finished_later(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        before = self.documents()
        self.review.accept(ask=False)
        label, after = self.w.layers.history.peek_undo().label, self.documents()
        with self.full_disk(3):
            self.w.layers.undo()
            self.assertIn(self.FULL.format(label, "Quedó a medias"), self.said)
        self.w.layers.undo()
        self.assertEqual(self.documents(), before)
        self.w.layers.undo(redo=True)
        self.assertEqual(self.documents(), after)

    def test_without_the_project_folder_nothing_is_lost(self):
        """La carpeta de un disco que se desconectó. Cada ⌘Z tiraba una entrada."""
        w = self.w
        self.propose()
        self.review.set_keep("w24-26", True)
        before = self.documents()
        self.review.accept(ask=False)
        after, steps = self.documents(), len(w.layers.history)
        w.projects.current = SimpleNamespace(root=self.root, gone=True)
        for _ in range(2):
            w.layers.undo()
            self.assertEqual(self.said, "✗ No se pudo deshacer «Claude · General». No se encuentra la carpeta del "
                                        f"proyecto «{self.root.name}». Todo sigue como estaba.")
        self.assertEqual((self.documents(), len(w.layers.history)), (after, steps))
        w.projects.current = None
        w.layers.undo()
        self.assertEqual(self.documents(), before)
        w.projects.current = SimpleNamespace(root=self.root, gone=True)
        w.layers.undo(redo=True)
        self.assertIn("No se pudo rehacer", self.said)
        w.projects.current = None
        w.layers.undo(redo=True)
        self.assertEqual(self.documents(), after)

    def test_the_title_follows_the_draft_when_it_is_undone(self):
        self.propose()
        self.review.accept(ask=False)
        for redo, title in ((False, "Podcast · Borrador pendiente"), (True, "Podcast · Borrador aplicado")):
            self.w.layers.undo(redo=redo)
            self.assertEqual(self.w.pipeline_title.configure.call_args.kwargs["text"], title)

    def drag(self, tool, lane, a, *to, state=0):
        """Un arrastre sobre el hueco de un carril."""
        layers, g = self.w.layers, (4, 1000)
        layers.tool, self.w.editor.f_marca = tool, Mock()
        for phase, t in (("press", a), *(("motion", t) for t in to), ("release", to[-1])):
            layers.gesture(lane, phase, SimpleNamespace(x=self.w.editor._t2x(t, g), y=20, state=state), g, 10)

    def test_a_drag_says_how_it_ended(self):
        self.drag("select", "trims:main", 2, 6)
        self.assertEqual(self.said, "No hay nada en ese tramo. Para crear un recorte usa Corte (C).")
        self.drag("select", "autor", 2, 6, state=1)  # Con Mayúsculas selecciona, no crea una zona.
        self.assertEqual(self.said, "No hay nada en ese tramo.")
        self.drag("cut", "trims:main", 2, 6)
        self.assertEqual(len(self.w.trims["cuts"]), 1)
        self.assertEqual(self.said, "00:00:02.000 → 00:00:06.000 · Añadido a «Recortes»")

    def test_a_click_that_trembles_does_not_ask_to_let_go(self):
        self.w.editor._refrescar_status = back = Mock()
        self.drag("cut", "trims:main", 2, 2.05)  # Menos de lo que cuenta como un arrastre.
        self.assertEqual((self.w.editor.said, back.call_count), ([], 0))
        self.drag("cut", "trims:main", 2, 6, 2)  # Va y vuelve.
        self.assertIn("suelta para crear", self.said)
        back.assert_called_once_with()
        self.assertEqual(self.w.trims["cuts"], [])

    def test_moving_a_cut_says_how_it_ended(self):
        self.w.editor._refrescar_status = back = Mock()
        self.cut(2, 6)
        self.drag("select", "trims:main", 4, 4.05)
        self.assertEqual((self.w.editor.said, back.call_count), ([], 0))
        self.drag("select", "trims:main", 4, 8, 4)  # Va y vuelve.
        self.assertIn("suelta para guardar", self.said)
        back.assert_called_once_with()
        self.drag("select", "trims:main", 4, 7)
        cut, = self.w.trims["cuts"]
        self.assertEqual((cut["t_ini"], cut["t_fin"], self.said), (5, 9, "Movido +3.00 s · Deshacer lo recupera"))

    def test_drawing_over_a_cut_that_is_off_cuts_only_what_is_drawn(self):
        layers = self.w.layers
        for kept, cut, box, after in (((2, 4), (6, 8), (3, 7), [(2, 4, False), (3, 8, True)]),
                                      ((6, 8), (2, 4), (3, 7), [(2, 7, True), (6, 8, False)]),
                                      ((2, 8), (10, 12), (3, 7), [(2, 8, False), (3, 7, True), (10, 12, True)])):
            with self.subTest(kept=kept, box=box):
                document = editorial_trims.new_document(self.cuts["media"], self.total)
                editorial_trims.add_cut(document, *kept, enabled=False)
                editorial_trims.add_cut(document, *cut)
                self.w.codex.write_cuts(document)
                rows = lambda: [(c["t_ini"], c["t_fin"], c["enabled"]) for c in self.w.trims["cuts"]]
                before = rows()
                layers.apply_box("trims:main", *box)
                self.assertEqual(rows(), after)
                layers.undo()
                self.assertEqual(rows(), before)

    def test_a_clip_turned_off_in_a_short_says_it_will_not_be_there(self):
        w = self.w
        w.shorts.show("short-001")
        first = w.montage.doc["clips"][0]
        w.montage.save(editorial_montaje.split(w.montage.doc, first["clip_id"], 4.0)[0])
        clips = lambda: [(c["source_ini"], c["source_fin"], c["state"]) for c in w.montage.doc["clips"]]
        whole = clips()
        w.montage.select([w.montage.doc["clips"][1]["clip_id"]])
        w.montage.action("edit.toggle")
        self.assertEqual((clips()[1][2], self.said), ("disabled", "Fuera del short. Al cerrarlo ya no estará · Deshacer lo recupera"))
        w.shorts.leave()
        w.shorts.show("short-001")
        self.assertEqual(clips(), whole[:1])
        w.layers.undo()
        self.assertEqual(clips(), whole)
        w.shorts.leave()
        w.montage.add_range(2.0, 6.0)
        w.set_mode("montage")
        w.montage.select([w.montage.own["clips"][0]["clip_id"]])
        w.editor.said.clear()
        w.montage.action("edit.toggle")
        self.assertNotIn("Fuera del short", " ".join(w.editor.said))

    def test_an_edit_that_cannot_be_saved_leaves_no_trace(self):
        self.propose()
        self.review.set_keep("w24-26", True)
        before, steps = self.documents(), len(self.w.layers.history)
        with self.full_disk(2, 2), self.assertRaises((OSError, ValueError)):
            self.review.discard(ask=False)
        self.assertEqual((self.documents(), len(self.w.layers.history)), (before, steps))
        with patch.object(self.w.layers, "snapshot", side_effect=OSError(errno.ENOSPC, "")):  # Solo es la copia para la IA.
            self.cut(1.0, 2.0)
        self.assertEqual((len(self.w.trims["cuts"]), len(self.w.layers.history)), (1, steps + 1))

    def test_a_full_disk_is_explained_the_same_in_every_gesture(self):
        w = self.w
        w.projects.flush = lambda: True
        self.cut(1.0, 2.0)
        w.layers.select([("trims:main", w.trims["cuts"][0]["cut_id"], 0)])
        before, steps = self.documents(), len(w.layers.history)
        for name, gesture in (("capas", lambda: w.layers.action("edit.accept")),
                              ("planos", lambda: w.angles.lane._fix([(2.0, 6.0, 1)], "plano")),
                              ("montaje", w.montage.build_from_cuts),
                              ("voces", lambda: w.voices.change(["b1"], "A1"))):
            with self.subTest(name), self.full_disk(1, 1):
                w.editor.said.clear()
                gesture()
                self.assertRegex(self.said, "^([^/]* )?No queda espacio en el disco.$")
                self.assertEqual((self.documents(), len(w.layers.history)), (before, steps))

    def test_no_job_writes_where_a_moved_project_was(self):
        w = self.w
        project = self.root / "master.json"
        watch_project(project)
        self.addCleanup(forget_project, project)
        moved, exports = self.root.with_name(self.root.name + "-movido"), self.root / "Exports"
        master, document = w.layers.store.master, w.shorts.document
        cuts = editorial_trims.new_document(self.cuts["media"], self.total)
        editorial_trims.add_cut(cuts, 1.0, 3.0)
        clips = editorial_montaje.from_cuts(editorial_montaje.new_document(self.cuts["media"], self.total), cuts)
        w.sources = SimpleNamespace(loading=False)
        atomic_write_json(project, {**master, "project": {"name": "Ensayo"}})
        self.root.rename(moved)
        self.addCleanup(lambda: moved.rename(self.root))
        done = []

        def propose():
            w.codex.propose({"target_seconds": 5}, **test_review.CHOICE, on_done=lambda *result: done.append(result))
            self.pump()
            draft, error = done.pop()
            self.assertIsNone(draft)
            raise ValueError(error)

        jobs = {
            "recortes": lambda: podcast_export.export_plan(moved / "master.json", None, "x.tseq", exports, trims=cuts),
            "montaje": lambda: podcast_export.export_montage(moved / "master.json", clips, "x.tseq", exports),
            "shorts": lambda: shorts_ui.write_export(exports / "Shorts", document, master, w.info),
            "búsqueda": lambda: w.shorts.request(choice=test_review.CHOICE, again=True),
            "podcast": propose,
        }
        with patch("medios.inspeccionar", return_value={**w.info, "video": None}), \
                patch("podcast_export.source_matches", return_value=True), patch("shorts_ui.exchange"):
            for name, job in jobs.items():
                with self.subTest(name):
                    with self.assertRaisesRegex((OSError, ValueError), "No se encuentra la carpeta del proyecto"):
                        job()
                    self.assertFalse(self.root.exists())
        self.ask.assert_not_called()

    def test_an_edit_during_a_job_says_when_it_will_be_possible(self):
        self.w.worker = SimpleNamespace(is_alive=lambda: True)
        for phase in ("press", "motion", "release"):
            self.assertTrue(self.w.layers.gesture("trims:main", phase, None, test_review.G, 0))
        self.assertEqual(self.w.editor.said, ["Podrás editar cuando termine la operación en curso."])
        with patch.object(self.w.layers, "_selected_item") as cut, self.assertRaisesRegex(ValueError, "espera"):
            self.w.layers.split()  # Los bloques siguen a la vista mientras se procesan otra vez las pistas.
        cut.assert_not_called()

    def test_nothing_is_accepted_while_the_tracks_change(self):
        """La sesión nueva ya copió las ediciones. Lo que se hiciera ahora desaparecería al abrirse."""
        w = self.w
        w.projects.flush = lambda: True
        before, steps = self.documents(), len(w.layers.history)
        w.sources.loading = True
        for edit in (lambda: w.layers.transact("marca puntual", ["autor"], self.fail),
                     lambda: w.layers.apply_box("trims:main", 2.0, 6.0, subtract=False),
                     lambda: w.montage.add_range(2.0, 6.0), lambda: w.angles.fix([(2.0, 6.0, 1)], "plano")):
            with self.assertRaisesRegex(ValueError, "Espera a que termine la operación del proyecto"):
                edit()
        self.assertEqual((self.documents(), len(w.layers.history)), (before, steps))
        w.sources.loading = False
        w.montage.add_range(2.0, 6.0)
        self.assertEqual(len(w.montage.own["clips"]), 1)

    def test_a_zone_marked_from_the_editor_changes_the_draft_at_once(self):
        self.propose()
        w, ed = self.w, self.w.editor
        ed.reg = marcas.Registro(self.root / "ensayo.tseq", self.cuts["media"], self.total, local=True)
        ed.transaccion = w.layers.transact_marks
        seen = lambda: [(c["t_ini"], c["t_fin"]) for c in self.review.proposal["cuts"] if c["enabled"]]
        before = seen()
        start, end = before[0]
        zone = ed._tx("región IN/OUT", lambda: ed.reg.agregar_region(start, end))
        self.assertEqual(seen(), before)  # Una nota no decide nada.
        ed._tx("decisión de la marca", lambda: ed.reg.editar(zone, decision="incluir"))
        self.assertNotIn((start, end), seen())
        self.assertEqual([*w.program.cuts], seen())  # Es lo que enseña «Con cortes».
        ed._tx("borrar marca", lambda: ed.reg.borrar(zone))
        self.assertEqual(seen(), before)

    def test_cameras_of_a_newer_version_are_kept_aside(self):
        w, path = self.w, self.root / "views/angles.json"
        newer = json.dumps({**read_json(path), "schema": "editorial-angles/9"})
        path.write_text(newer, encoding="utf-8")
        with self.assertRaises(ValueError):
            w.angles.load(self.root, w.info)
        self.assertEqual(path.read_text(encoding="utf-8"), newer)  # Abrir no cambia nada.
        w.voices.load(w.voices.review)  # Con la transcripción abierta ya se puede decir.
        self.assertIn("Si eliges otras, ese archivo se conserva aparte", self.later())
        with patch("editorial_angles.save_document", side_effect=OSError(errno.ENOSPC, "x")), self.assertRaises(OSError):
            w.angles.fix([(2.0, 6.0, 1)], "plano")
        self.assertEqual((path.read_text(encoding="utf-8"), w.angles.damaged), (newer, True))  # Sigue en su sitio.
        for number in (1, 2):
            w.angles.fix([(2.0, 6.0, number % 2)], "plano")
        kept, = path.parent.glob("angles-dañado-*.json")
        self.assertEqual((kept.read_text(encoding="utf-8"), len(w.angles.doc["fixes"])), (newer, 1))
        self.assertIn(f"se conserva aparte · {kept.name}", self.later())

    def test_the_last_copy_knows_that_an_undone_file_no_longer_exists(self):
        w = self.w
        w.angles.restore(None)
        w.projects.flush = Mock()
        w.angles.fix([(2.0, 6.0, 1)], "plano")
        w.layers.undo()
        self.assertFalse((self.root / "views/angles.json").exists())
        w.projects.flush.assert_called_once_with(automatic=True)
        w.layers.undo(redo=True)
        self.assertTrue((self.root / "views/angles.json").exists())
        w.projects.flush.assert_called_once()

    def test_a_dialog_closed_without_changes_is_not_an_edit(self):
        class Field:
            """Un control de la ventana que recuerda lo que lleva escrito."""

            def __init__(self, *_, values=(), **__):
                self.text, self.values = "", values

            def insert(self, _, text):
                self.text = text

            set = lambda self, text: self.insert(0, text)
            get = lambda self, *_: self.text
            cget = lambda self, _: self.values
            pack = title = geometry = transient = lambda *_, **__: None

        self.cut(1.0, 2.0)
        cut, steps, w = copy.deepcopy(self.w.trims["cuts"][0]), len(self.w.layers.history), self.w
        cut["edited"] = w.trims["cuts"][0]["edited"] = False  # Como los que propone la IA.
        store = w.layers.store
        zones = layers.new_layer(store.master, "Zonas", kind="ai", layer_id="codex-zonas", master_digest=store.source_digest)
        zones["items"] = [{"item_id": "cx-1", "label": "Idea", "comment": "", "state": "proposed", "edited": False,
                           "ranges": [{"t_ini": 1.123456, "t_fin": 2.654321}]}]  # Un micro movido deja más decimales.
        store.save(zones)
        with patch.multiple("editorial_layers_ui.ctk", CTkToplevel=Field, CTkLabel=Field, CTkEntry=Field,
                            CTkTextbox=Field, CTkOptionMenu=Field), \
                patch("toolbar_ui.edit_buttons"), patch("toolbar_ui.close_editor_dialog") as closed:
            for lane, item in (("trims:main", cut["cut_id"]), ("codex-zonas", "cx-1")):
                w.layers.select([(lane, item, 0)])
                w.layers.edit_dialog()
                w.layers._dialog_save()
        self.assertEqual(closed.call_count, 2)
        self.assertEqual((w.trims["cuts"], len(w.layers.history)), ([cut], steps))

    def step(self, rnd):
        """Una acción cualquiera de la persona."""
        w = self.w
        a = round(rnd.uniform(0, self.total - 4), 3)
        b = round(a + rnd.uniform(0.3, 3), 3)
        cuts = [(row["layer_id"], item) for row in w.layers.all() if row["kind"] == "recortes" for item in row["items"]]
        piece = rnd.choice([*self.review.report.pieces, *self.review.report.pauses]) if self.review.pending else None
        which = rnd.choice(w.shorts.document["shorts"])["short_id"]

        def change(delete=False):
            lane, row = rnd.choice(cuts)
            w.layers.persist(lane, {**row, "state": "proposed" if row["state"] == "disabled" else "disabled"}, delete=delete)

        def pace():
            document = w.angles.ensure()
            document["pace"] = rnd.choice(["calm", "balanced", "lively"])
            w.angles.change("ritmo", document)

        actions = [lambda: self.cut(a, b), lambda: self.cut(a, b), pace,
                   lambda: w.voices.change([rnd.choice(["b0", "b1", "b2", "7", "30"])], rnd.choice([None, "A1", "B1"])),
                   lambda: w.angles.fix([(a, b, rnd.choice([0, 1, None]))], "plano"),
                   lambda: w.montage.add_range(a, b),
                   lambda: w.shorts.set_state(which, rnd.choice(["accepted", "disabled", "proposed"])),
                   lambda: w.shorts.set_segments(which, [{"t_ini": a, "t_fin": b}]),
                   lambda: w.shorts.set_vertical(rnd.random() < 0.5),
                   lambda: w.shorts.show(which), w.shorts.leave, w.shorts.update]
        if cuts:
            actions += [change, lambda: change(delete=True)]
        if piece:
            actions += [lambda: self.review.set_keep(piece["key"], rnd.choice([True, False, None])),
                        lambda: self.review.set_range(piece["key"], piece["t_ini"] + rnd.uniform(-0.5, 0.5), piece["t_fin"]),
                        lambda: self.review.accept(ask=False), lambda: self.review.discard(ask=False)]
        rnd.choice(actions)()

    def test_undo_and_redo_always_return_to_the_same_point(self):
        self.propose()
        for seed in (3, 11, 29):
            with self.subTest(seed=seed):
                self.sweep(random.Random(seed), 60)

    def sweep(self, rnd, steps):
        stack = self.w.layers.history
        stack.clear()
        seen, at = [self.documents()], 0
        for number in range(steps):
            top, roll = stack.peek_undo(), rnd.random()
            if roll < 0.6:
                try:
                    self.step(rnd)
                except ValueError:
                    pass  # Lo que no se puede hacer tampoco deja nada.
                if stack.peek_undo() is not top:
                    at += 1
                    seen[at:] = [self.documents()]
            elif roll < 0.85 and at:
                self.w.layers.undo()
                at -= 1
            elif at + 1 < len(seen):
                self.w.layers.undo(redo=True)
                at += 1
            self.assertEqual(self.documents(), seen[at], number)
        for redo, target in ((False, 0), (True, len(seen) - 1), (False, 0)):
            while at != target:
                self.w.layers.undo(redo=redo)
                at += 1 if redo else -1
                self.assertEqual(self.documents(), seen[at], self.said)


class EditArithmeticTests(unittest.TestCase):
    def test_split_trim_and_shift_ranges(self):
        left, right = edits.split_range(dict(t_ini=10, t_fin=20), 14.5)
        self.assertEqual((left["t_ini"], left["t_fin"], right["t_ini"], right["t_fin"]), (10, 14.5, 14.5, 20))
        for bad in (10, 20, 10.01, 25):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edits.split_range(dict(t_ini=10, t_fin=20), bad)
        self.assertEqual(edits.trim_range(dict(t_ini=10, t_fin=20), "start", 12)["t_ini"], 12)
        self.assertEqual(edits.trim_range(dict(t_ini=10, t_fin=20), "end", 15)["t_fin"], 15)
        with self.assertRaises(ValueError):
            edits.trim_range(dict(t_ini=10, t_fin=20), "start", 19.99)
        with self.assertRaises(ValueError):
            edits.trim_range(dict(t_ini=10, t_fin=20), "end", 10)
        moved = edits.shift_ranges([dict(t_ini=1, t_fin=2), dict(t_ini=5, t_fin=8)], 3, 10)
        self.assertEqual([(r["t_ini"], r["t_fin"]) for r in moved], [(3, 4), (7, 10)])   # acotado
        back = edits.shift_ranges(moved, -100, 10)
        self.assertEqual([(r["t_ini"], r["t_fin"]) for r in back], [(0, 1), (4, 7)])
        self.assertEqual(edits.range_at([dict(t_ini=1, t_fin=2), dict(t_ini=2, t_fin=4)], 2, preferred=1), 1)
        self.assertEqual(edits.range_at([dict(t_ini=1, t_fin=2), dict(t_ini=2, t_fin=4)], 2), 0)
        self.assertIsNone(edits.range_at([dict(t_ini=1, t_fin=2)], 5))

    def test_state_actions_are_explicit_not_toggles(self):
        self.assertEqual(edits.state_for("edit.accept"), "accepted")
        self.assertEqual(edits.state_for("edit.toggle"), "disabled")
        self.assertEqual(edits.state_for("edit.activate"), "proposed")
        with self.assertRaises(ValueError):
            edits.state_for("edit.split")

    def test_split_layer_item_keeps_metadata_and_orders_next_item(self):
        layer = layers.new_layer(master_fixture(), "Pedidos")
        item = layers.new_item(10, 20, "Tema", "pedido")
        item["ranges"].append(dict(t_ini=30, t_fin=40))
        item["state"] = "accepted"
        layer["items"] = [item]
        updated, twin = edits.split_layer_item(layer, item["item_id"], 15)
        self.assertEqual([(r["t_ini"], r["t_fin"]) for r in updated["items"][0]["ranges"]], [(10, 15), (30, 40)])
        self.assertEqual(twin["ranges"], [dict(t_ini=15, t_fin=20)])
        self.assertEqual((twin["label"], twin["comment"], twin["state"]), ("Tema", "pedido", "accepted"))
        self.assertNotEqual(twin["item_id"], item["item_id"])
        self.assertEqual(len(layers.validate_items(updated["items"], 60)), 2)
        self.assertEqual(layer["items"][0]["ranges"][0]["t_fin"], 20)     # el original no se toca
        with self.assertRaises(ValueError):
            edits.split_layer_item(layer, item["item_id"], 25)
        ordered = updated["items"]
        self.assertEqual(edits.next_item(ordered, item["item_id"], +1)["item_id"], twin["item_id"])
        self.assertIsNone(edits.next_item(ordered, twin["item_id"], +1))
        self.assertEqual(edits.next_item(ordered, None, +1)["item_id"], item["item_id"])
        self.assertEqual(edits.next_item(ordered, None, -1)["item_id"], twin["item_id"])

    def test_split_cut_and_chunk(self):
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        cut = editorial_trims.add_cut(document, 10, 20, origin="silence", reason="hueco", accepted=True)
        updated, twin = edits.split_cut(document, cut["cut_id"], 12.5)
        by_id = {c["cut_id"]: c for c in updated["cuts"]}
        self.assertEqual((by_id[cut["cut_id"]]["t_ini"], by_id[cut["cut_id"]]["t_fin"]), (10, 12.5))
        self.assertEqual((twin["t_ini"], twin["t_fin"], twin["origin"], twin["accepted"]), (12.5, 20, "silence", True))
        self.assertTrue(by_id[cut["cut_id"]]["edited"] and twin["edited"])
        self.assertEqual(document["cuts"][0]["t_fin"], 20)                 # copia
        self.assertEqual(editorial_trims.enabled_intervals(updated), [(10.0, 20.0)])   # la unión no cambia
        plan = plan_fixture(master_fixture(), [0, 30, 60])
        new_plan, chunk = edits.split_chunk(plan, "chunk-001", 12)
        self.assertEqual([(c["chunk_id"], c["t_ini"], c["t_fin"]) for c in new_plan["chunks"]],
                         [("chunk-001", 0, 12), ("chunk-003", 12, 30), ("chunk-002", 30, 60)])
        self.assertEqual(chunk["title"], "Tema 1 (2)")
        self.assertEqual(edits.next_chunk_id(new_plan), "chunk-004")


class AcceptedTests(unittest.TestCase):
    def test_accepted_is_additive_and_export_ignores_it(self):
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        cut = editorial_trims.add_cut(document, 10, 20)
        self.assertFalse(cut["accepted"])
        legacy = editorial_trims.validate_document({**document, "cuts": [
            {"cut_id": "cut-000009", "t_ini": 1.0, "t_fin": 2.0, "origin": "user"}]})
        self.assertFalse(legacy["cuts"][0]["accepted"])            # archivos viejos cargan igual
        cut["accepted"] = True
        self.assertEqual(layers.cut_state(cut), "accepted")
        cut["enabled"] = False
        self.assertEqual(layers.cut_state(cut), "disabled")
        cut["enabled"] = True
        self.assertEqual(editorial_trims.enabled_intervals(document), [(10.0, 20.0)])
        view = layers.adapters(master_fixture(), trims=document)[0]
        self.assertEqual(view["items"][0]["state"], "accepted")
        cut["accepted"] = False
        self.assertEqual(layers.adapters(master_fixture(), trims=document)[0]["items"][0]["state"], "proposed")

    def test_reanalysis_and_split_keep_accepted(self):
        master = master_fixture()
        document = editorial_trims.new_document(FINGERPRINT, 60.0)
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master))
        document["cuts"][1]["accepted"] = True
        ids = [c["cut_id"] for c in document["cuts"]]
        editorial_trims.apply_silence_analysis(document, editorial_trims.analyze_silences(master))
        cuts = {c["cut_id"]: c for c in document["cuts"]}
        self.assertTrue(cuts[ids[1]]["accepted"])
        self.assertFalse(cuts[ids[0]]["accepted"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trims.json"
            editorial_trims.save_document(path, document)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(next(c for c in raw["cuts"] if c["cut_id"] == ids[1])["accepted"])
            paths = editorial_trims.write_review_package(tmp, master, None, document)
            review = paths["completo"].read_text(encoding="utf-8")
            self.assertIn(f"⟂ RECORTE `{ids[1]}` · silencio · aceptado por el editor", review)


class RegistroReemplazarTests(unittest.TestCase):
    def test_replace_revalidates_saves_keeps_identity_and_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "clip.mp4"
            video.write_bytes(b"x")
            fp = dict(size=1, hash_muestreado="a", inventario_sha256="b")
            reg = marcas.Registro(video, fp, 60.0)
            first = reg.agregar_region(1, 3, decision="incluir", prompt="uno")
            reg.agregar_punto(10)
            snapshot = copy.deepcopy(reg.marcas)
            revision = reg.revision
            reg.editar(first, t_ini=2, prompt="cambiado")
            reg.borrar(reg.marcas[-1])
            events = []
            reg.suscribir(lambda: events.append(1))
            self.assertEqual(reg.reemplazar(snapshot), 2)
            self.assertEqual(reg.marcas, snapshot)
            self.assertIs(reg.marcas[0], first)                        # misma identidad de objeto
            self.assertEqual(first["prompt"], "uno")
            self.assertGreater(reg.revision, revision)
            self.assertEqual(events, [1])
            self.assertEqual(json.loads(marcas.sidecar_path(video).read_text(encoding="utf-8"))["revision"],
                             reg.revision)
            self.assertGreaterEqual(reg.next_id, 3)
            with self.assertRaisesRegex(ValueError, "inválida"):
                reg.reemplazar([dict(id="m0001", tipo="region", t_ini=5, t_fin=1)])
            self.assertEqual(reg.marcas, snapshot)                     # la transacción restauró

    def test_a_damaged_file_says_whether_the_copy_of_the_app_was_used(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(marcas, "STORE_DIR", Path(tmp, "store")):
            video, fp = Path(tmp) / "clip.mp4", dict(size=1, hash_muestreado="a", inventario_sha256="b")
            side, store = marcas.sidecar_path(video), marcas.store_path(fp)
            marcas.Registro(video, fp, 60.0).agregar_punto(3)
            for copied, said, apart in ((True, "su archivo no se pudo leer y se usa la copia que guarda la app.", ""),
                                        (False, "no se pudieron leer.", "clip")):
                with self.subTest(copied=copied):
                    if copied:
                        marcas._escribir_atomico(store, side.read_text(encoding="utf-8"))
                    else:
                        store.unlink()
                    side.write_text("{roto", encoding="utf-8")
                    reg = marcas.Registro(video, fp, 60.0)
                    self.assertEqual(([m["t"] for m in reg.marcas], len(reg.avisos)), ([3] if copied else [], 1))
                    self.assertTrue(reg.avisos[0].startswith(said), reg.avisos)
                    reg.agregar_punto(7)
                    self.assertEqual(reg.apartado[:4], apart)  # Al guardar, solo se avisa de lo que se perdió.
                    self.assertEqual([p.read_text(encoding="utf-8") for p in Path(tmp).glob("*dañado*")], ["{roto"])
                    self.assertEqual([m["t"] for m in marcas.Registro(video, fp, 60.0).marcas], [3, 7] if copied else [7])
                    for path in Path(tmp).glob("*dañado*"):
                        path.unlink()


class NoteTests(unittest.TestCase):
    """La nota de una zona, que se escribe en el panel del editor."""

    def setUp(self):
        video = Path(self.enterContext(tempfile.TemporaryDirectory())) / "clip.mp4"
        ed = self.ed = object.__new__(editor_medios.EditorMedios)
        ed.reg = marcas.Registro(video, dict(size=1, hash_muestreado="a", inventario_sha256="b"), 60.0, local=True)
        ed.reg.suscribir(ed._on_reg_cambio)
        ed.info = ed.sel_marca = ed._nota = None
        ed.f, ed.status = Mock(), Mock()
        ed.transaccion, ed._dibujar_timeline, self.text = Mock(side_effect=lambda label, docs, fn: fn()), Mock(), ""
        ed.f_marca, ed.lbl_marca, ed.seg_marca = Mock(), Mock(), Mock()
        ed.e_prompt = Mock(get=lambda: self.text, insert=lambda _, text: self.write(text), delete=lambda *_: self.write(""))
        self.zones = [ed.reg.agregar_region(1, 3), ed.reg.agregar_region(5, 7)]

    def write(self, text):
        self.text = text

    def test_choosing_something_else_keeps_what_was_written(self):
        ed, (one, two) = self.ed, self.zones
        for target, text in ((two, "quita esto"), (None, "otra cosa")):
            ed._seleccionar(one)
            self.write(text)
            ed._seleccionar(target)
            self.assertEqual((one["prompt"], two.get("prompt")), (text, None))
        ed._seleccionar(two)
        self.write("nota de una zona que se borra")
        ed.reg.borrar(two)
        self.assertEqual((ed.sel_marca, ed.reg.marcas), (None, [one]))

    def test_a_note_that_could_not_be_saved_is_tried_again(self):
        ed, (one, _) = self.ed, self.zones
        ed._seleccionar(one)
        self.write("quita esto")
        with patch("marcas.os.replace", side_effect=OSError(errno.ENOSPC, "x")), self.assertRaises(OSError):
            ed._seleccionar(None)
        self.assertEqual((ed.sel_marca, self.text, one.get("prompt")), (one, "quita esto", None))
        ed._marca_prompt()
        self.assertEqual(one["prompt"], "quita esto")

    def test_the_hint_of_a_field_that_was_locked_is_not_taken_for_a_note(self):
        """El foco vuelve al campo mientras cambian las pistas, por ejemplo al cerrar el selector de archivos."""
        import customtkinter as ctk

        try:
            app = ctk.CTk()
        except tk.TclError as error:
            self.skipTest(f"No hay pantalla: {error}")
        app.withdraw()
        self.addCleanup(app.destroy)
        ed, (one, _) = self.ed, self.zones
        field = ed.e_prompt = ctk.CTkEntry(app, placeholder_text="Prompt para la AI")
        ed._seleccionar(one)
        for back in (True, False):  # Con el foco otra vez dentro, o no.
            field._entry_focus_out()  # Lo que hace CTkEntry al salir y al volver.
            ed.bloquear_nota(True)
            if back:
                field._entry_focus_in()
            ed._marca_prompt()
            ed.bloquear_nota(False)
            ed._marca_prompt()
            self.assertIsNone(one.get("prompt"))
            field.insert("end", "quita esto")
            ed.bloquear_nota(True)
            ed.bloquear_nota(False)
            ed._marca_prompt()
            self.assertEqual(one["prompt"], "quita esto")
            field.delete(0, "end")
            ed._marca_prompt()

    def test_a_mark_that_is_not_accepted_now_is_said_and_changes_nothing(self):
        ed, (one, two) = self.ed, self.zones
        ed._seleccionar(one)
        ed.t_play, ed._pend_in, before = 9.0, 8.0, copy.deepcopy(ed.reg.marcas)
        ed.transaccion.side_effect = ValueError("Espera a que termine la operación del proyecto.")
        for action in (ed._marca_punto, ed._marca_out, ed._marca_borrar, lambda: ed._marca_decision("incluir")):
            ed.status.reset_mock()
            action()
            ed.status.assert_called_once_with("⚠ Espera a que termine la operación del proyecto.")
            self.assertEqual((ed.sel_marca, ed.reg.marcas, ed._pend_in), (one, before, 8.0))
        ed.seg_marca.set.assert_called_with("nota")  # El botón vuelve a lo que hay.
        ed.transaccion.side_effect = lambda label, docs, fn: fn()
        ed._marca_out()
        self.assertEqual((len(ed.reg.marcas), ed._pend_in), (3, None))

    def test_an_undone_note_leaves_the_field_and_does_not_come_back(self):
        ed, (one, _) = self.ed, self.zones
        before = copy.deepcopy(ed.reg.marcas)
        ed._seleccionar(one)
        self.write("quita esto")
        ed._marca_prompt()
        ed.reg.reemplazar(before)
        self.assertEqual(self.text, "")
        ed._marca_prompt()  # Entrar y salir del campo.
        self.assertEqual((one.get("prompt"), ed.transaccion.call_count), (None, 1))
        self.write("a medio escribir")
        ed.reg.agregar_punto(9)
        self.assertEqual(self.text, "a medio escribir")

    def test_marks_that_cannot_be_read_are_kept_aside_before_writing_others(self):
        old, path = self.ed.reg, marcas.sidecar_path(self.ed.reg.video)
        for newer in ('{"schema": 2, "marcas": [{"id": "m0001"}]}', "[]", '{"schema'):
            path.write_text(newer, encoding="utf-8")
            reg = self.ed.reg = marcas.Registro(old.video, old.fp, 60.0, local=True)
            reg.suscribir(self.ed._on_reg_cambio)
            self.assertEqual((reg.marcas, reg.ilegible, len(reg.avisos)), ([], True, 1))
            with patch("marcas.os.replace", side_effect=OSError(errno.ENOSPC, "x")), self.assertRaises(OSError):
                reg.agregar_punto(1)
            self.assertEqual((path.read_text(encoding="utf-8"), reg.ilegible), (newer, True))
            self.ed.f.after.reset_mock()
            reg.agregar_punto(1)
            reg.agregar_punto(2)
            kept, = path.parent.glob("*dañado*")
            self.assertEqual((kept.read_text(encoding="utf-8"), len(json.loads(path.read_text(encoding="utf-8"))["marcas"])), (newer, 2))
            self.ed.f.after.assert_called_once()
            self.assertIn(f"se conserva aparte · {kept.name}", self.ed.f.after.call_args.args[2])
            kept.unlink()
        self.assertFalse(marcas.Registro(old.video, old.fp, 60.0, local=True).ilegible)


if __name__ == "__main__":
    unittest.main()
