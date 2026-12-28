"""The PLANOS lane and the camera of the monitor, without a display."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import angles_lane
from angle_director import direct
from angles_control import color
from angles_lane import AnglesLane, correction, moved, shade
from editor_medios import EditorMedios
from editorial_angles import Shot, Track

G = (4, 1000)


class Menu:
    """What a Tk menu receives, in order."""

    def __init__(self, parent=None, **_):
        self.rows = []

    def add_command(self, label, command=None, state="normal"):
        self.rows.append((label, command))

    def add_cascade(self, label, menu):
        self.rows.append((label, menu))

    def add_separator(self):
        pass

    def __getitem__(self, label):
        return dict(self.rows)[label]

    @property
    def labels(self):
        return [label for label, _ in self.rows]


class LaneTests(unittest.TestCase):
    def setUp(self):
        editor = self.editor = Mock(view=[0.0, 100.0], loop=None)
        editor._t2x = lambda t, g: g[0] + (t - editor.view[0]) / editor.view[1] * g[1]
        editor._x2t = lambda x, g: editor.view[0] + (x - g[0]) / g[1] * editor.view[1]
        editor._tl_geo.return_value = G
        editor._carril_en.side_effect = lambda y: ({"nombre": "angles"}, 20) if y >= 20 else ({"nombre": "autor"}, 0)
        editor.tl.bbox.return_value, editor.tl.winfo_width.return_value = (10, 10, 60, 30), 1008
        layers = SimpleNamespace(selected=None, clear_selection=Mock(), leave=Mock(), _set_cursor=Mock(),
                                 draft=SimpleNamespace(selected=None), sync_detail=Mock())
        self.a = SimpleNamespace(
            w=SimpleNamespace(editor=editor, layers=layers, voices=SimpleNamespace(selection=None)),
            track=Track([Shot(0, 20, 0, "voice"), Shot(20, 50, 1, "voice"), Shot(50, 60, 2, "together"),
                         Shot(60, 100, 0, "quiet")]),
            cuts=[(10.0, 15.0), (45.0, 55.0)], doc={"cameras": [["A"], ["B"], ["A", "B"]], "fixes": [], "pace": "balanced"},
            voices=[{"id": "A", "label": "Gabe"}, {"id": "B", "label": "Mami"}],
            cameras=[{"label": "C1"}, {"label": "C2"}, {"label": "C3 · 2 archivos", "parts": [{"label": "C3"}]}],
            speaking=lambda t: ["A"] * (t < 20 or t >= 50) + ["B"] * (20 <= t < 60),
            follow=True, fix=Mock(), open=Mock(), set_follow=Mock())
        self.lane = AnglesLane(self.a)

    def event(self, t, y=30, dx=0):
        return SimpleNamespace(x=self.editor._t2x(t, G) + dx, y=y)

    def drag(self, start, end, *, release=True):
        for phase, t in (("press", start), ("motion", (start + end) / 2), ("motion", end)):
            self.assertTrue(self.lane.gesture(phase, self.event(t), G, 20))
        if release:
            self.lane.gesture("release", self.event(end), G, 20)

    def test_the_lane_exists_only_with_shots(self):
        (row,) = self.lane.lanes()
        self.assertEqual((row["nombre"], row["title"], row["alto"]), ("angles", "PLANOS", angles_lane.HEIGHT))
        self.a.track = Track([])
        self.assertEqual(self.lane.lanes(), [])

    def test_runs_follow_shots_and_cuts(self):
        self.assertEqual(self.lane.runs(G), [
            (4, 104, 0, False), (104, 154, 0, True), (154, 204, 0, False), (204, 454, 1, False), (454, 504, 1, True),
            (504, 554, 2, True), (554, 604, 2, False), (604, 1004, 3, False)])
        self.assertEqual(self.lane.on_air(0, G), [(4, 104), (154, 204), (604, 1004)])
        self.assertEqual(self.lane.on_air(2, G), [(554, 604)])
        self.editor.view = [90.0, 40.0]  # Past the end of the episode there is nothing.
        self.assertEqual(self.lane.runs(G), [(4, 254, 3, False)])

    def test_thousands_of_shots_never_draw_more_than_the_pixels(self):
        self.a.track = Track([Shot(i / 100, (i + 1) / 100, i % 3, "voice") for i in range(10_000)])
        self.a.cuts = [(i / 10, i / 10 + 0.05) for i in range(1000)]
        rows = self.lane.runs(G)
        self.assertLessEqual(len(rows), G[1])
        self.assertEqual((rows[0][0], rows[-1][1]), (4, 1004))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(rows, rows[1:])))
        canvas = Mock()
        self.lane.draw(canvas, G, 20)
        self.assertLessEqual(canvas.create_rectangle.call_count, G[1] + 1)

    def test_drawing_dims_cuts_and_marks_corrections_and_selection(self):
        self.a.doc["fixes"] = [{"t_ini": 20, "t_fin": 30, "camera": 1}]
        self.lane.selected = 25
        canvas = Mock()
        self.lane.draw(canvas, G, 20)
        found = {}
        for call in canvas.create_rectangle.call_args_list:
            found.setdefault(call.kwargs.get("tags"), []).append((call.args[0], call.args[2], call.kwargs.get("fill")))
        self.assertIn((4, 104, color(0)), found["angles-shot"])
        self.assertIn((104, 154, shade(color(0), 0.28)), found["angles-shot"])
        self.assertEqual([r[:2] for r in found["angles-fix"]], [(204, 304)])
        self.assertEqual([r[:2] for r in found["angles-selected"]], [(205, 503)])
        self.assertEqual([c.kwargs["text"] for c in canvas.create_text.call_args_list],
                         ["V1 · Gabe", "V2 · Mami", "V3", "V1 · Gabe"])
        self.a.w.voices.selection = {"voice": "A"}  # A phrase selected later takes the outline away.
        self.assertIsNone(self.lane.chosen())

    def test_borders_are_grabbed_only_where_there_is_room(self):
        at = self.editor._t2x(20, G)
        self.assertEqual([self.lane.border(at + d, G) for d in (-5, 0, 5)], [1, 1, 1])
        self.assertEqual([self.lane.border(at + d, G) for d in (-7, 7)], [None, None])
        self.assertIsNone(self.lane.border(4, G))
        self.a.track = Track([Shot(0, 20, 0, "voice"), Shot(20, 20.5, 1, "voice"), Shot(20.5, 100, 0, "voice")])
        self.assertIsNone(self.lane.border(at, G))

    def test_dragging_a_border_gives_the_stretch_to_the_camera_that_grows(self):
        self.drag(20, 15)
        self.a.fix.assert_called_once_with([(12.5, 15, 0), (15, 20, 1)], "mover el cambio")
        self.a.fix.reset_mock()
        self.drag(20, 26)
        self.a.fix.assert_called_once_with([(20, 26, 0), (26, 28.5, 1)], "mover el cambio")
        self.editor._scrub.assert_not_called()

    def test_the_preview_moves_with_the_pointer_and_writes_once(self):
        self.drag(50, 40, release=False)
        self.a.fix.assert_not_called()
        self.assertEqual([(s.t_ini, s.t_fin) for s in self.lane.track().shots],
                         [(0, 20), (20, 40), (40, 60), (60, 100)])
        self.assertEqual(self.a.track.shots[1].t_fin, 50)
        self.lane.gesture("release", self.event(40), G, 20)
        self.a.fix.assert_called_once_with([(37.5, 40, 1), (40, 50, 2)], "mover el cambio")
        self.assertIs(self.lane.track(), self.a.track)

    def test_escape_and_new_shots_cancel_the_drag(self):
        self.drag(20, 30, release=False)
        escape = self.editor.tl.bind.call_args.args
        self.assertEqual((escape[0], escape[1](None)), ("<Escape>", "break"))
        self.assertIsNone(escape[1](None))  # Without a drag the key keeps its usual meaning.
        self.lane.gesture("motion", self.event(35), G, 20)
        self.lane.gesture("release", self.event(35), G, 20)
        self.drag(20, 30, release=False)
        self.a.track = Track(self.a.track.shots)
        self.lane.gesture("release", self.event(30), G, 20)
        self.a.fix.assert_not_called()

    def test_moves_stop_at_the_neighbours_and_leave_nothing_too_short(self):
        before, after = Shot(10, 20, 0, "voice"), Shot(20, 30, 1, "voice")
        self.assertEqual([moved(before, after, t) for t in (15, 5, 10.1, 40, 29.9, 20.1, 19.95)],
                         [15, 10, 10, 30, 30, 20, 20])
        self.assertEqual(correction(before, after, 15, 2), [(13, 15, 0), (15, 20, 1)])
        self.assertEqual(correction(before, after, 22, 3), [(19, 22, 0), (22, 25, 1)])
        self.assertEqual(correction(before, after, 29, 3), [(20, 29, 0), (29, 30, 1)])
        self.assertEqual(correction(before, after, 10, 3), [(10, 20, 1)])  # The shot disappears.

    def test_a_variety_shot_keeps_the_border_that_is_not_dragged(self):
        def shots(fixes=()):
            return direct({"A": [(t, t + 4.0) for t in range(0, 60, 5)]}, [{"A"}, {"A", "B"}], [(0, 60)], 60, fixes=fixes)

        before, aside, after = shots()
        self.assertEqual(aside, (24.8, 29.8, 1, "variety"))
        for t in (26, 28.3, 33):
            self.assertEqual(shots(correction(aside, after, t, 2.5))[1], (24.8, t, 1, "manual"))
        for t in (22, 26.3, 28):
            self.assertEqual(shots(correction(before, aside, t, 2.5))[1], (t, 29.8, 1, "manual"))

    def test_the_commands_of_the_editor_do_not_act_behind_a_selected_shot(self):
        self.a.active = True
        self.assertFalse(self.lane.action("edit.delete"))
        self.lane.gesture("press", self.event(30), G, 20)
        self.lane.gesture("release", self.event(30), G, 20)
        self.assertFalse(self.lane.action("transport.play_pause"))
        self.assertTrue(self.lane.action("edit.delete"))
        self.assertIn("no se borran", self.editor.status.call_args.args[0])
        self.assertTrue(self.lane.action("edit.deselect"))
        self.assertIsNone(self.lane.chosen())
        self.assertFalse(self.lane.action("edit.deselect"))

    def test_a_click_selects_and_moves_the_playhead(self):
        for t in (30, 20):  # On a border without moving it is also a click.
            self.lane.gesture("press", self.event(t), G, 20)
            self.lane.gesture("release", self.event(t), G, 20)
            self.assertEqual(self.a.track.shots[self.lane.chosen()].camera, 1)
            self.editor._scrub.assert_called_once()
            self.editor._scrub.reset_mock()
        self.lane.gesture("doble", self.event(30), G, 20)
        self.a.open.assert_called_once_with()
        self.a.fix.assert_not_called()

    def test_menu_changes_the_shot_the_range_and_the_monitor(self):
        menu = Menu()
        self.assertFalse(self.lane.menu(self.event(30, y=5), menu))
        self.assertFalse(self.lane.menu(None, menu))
        self.assertEqual(menu.rows, [])
        self.assertTrue(self.lane.menu(self.event(30), menu))
        self.assertEqual(menu.labels[1:], ["Usar V1 · Gabe", "✓ Usar V2 · Mami", "Usar V3 · C3", "Cámaras y voces…",
                                           "✓ Ver los planos en el monitor"])
        menu["Usar V3 · C3"]()
        self.a.fix.assert_called_once_with([(20, 50, 2)], "usar V3")
        menu["✓ Ver los planos en el monitor"]()
        self.a.set_follow.assert_called_once_with(False)
        self.a.doc["fixes"] = [{"t_ini": 40, "t_fin": 60, "camera": 2}]
        self.editor.loop = (0.0, 12.0)
        menu = Menu()
        with patch.object(angles_lane.tk, "Menu", Menu):
            self.lane.menu(self.event(30), menu)
        menu["Volver al automático"]()
        self.assertEqual(self.a.fix.call_args.args, ([(20, 50, None)], "volver al automático"))
        marked = menu["Usar en el rango marcado"]
        self.assertNotIn("Volver al automático", marked.labels)  # Nothing was corrected there.
        marked["Usar V2 · Mami"]()
        self.assertEqual(self.a.fix.call_args.args, ([(0.0, 12.0, 1)], "usar V2"))

    def test_an_impossible_correction_is_explained(self):
        self.a.fix.side_effect = ValueError("El tramo es demasiado corto para cambiar de cámara.")
        self.drag(20, 15)
        self.editor.status.assert_called_with("El tramo es demasiado corto para cambiar de cámara.")

    def test_reasons_name_the_people(self):
        why = [self.lane.why(shot) for shot in self.a.track.shots]
        self.assertEqual(why, ["Habla Gabe", "Habla Mami", "Gabe y Mami hablan a la vez", "Pausa"])
        self.a.voices.append({"id": "C", "label": "Leo"})
        self.a.speaking = lambda t: ["C"]
        self.assertEqual(self.lane.why(self.a.track.shots[3]), "Habla Leo, que no sale en ninguna cámara")
        self.a.speaking = lambda t: []
        self.assertEqual(self.lane.why(self.a.track.shots[0]), "Habla alguien de esta cámara")
        for reason in ("exchange", "turns", "quiet", "variety", "manual", "picture", "hold"):
            self.assertTrue(self.lane.why(Shot(0, 1, 0, reason)))

    def test_the_tooltip_belongs_to_the_lane(self):
        layers = self.a.w.layers
        self.assertTrue(self.lane.hover(self.event(12)))
        self.assertTrue(self.lane.hover(self.event(20)))
        layers.leave.assert_called_once_with()
        self.assertEqual([c.args[0] for c in layers._set_cursor.call_args_list], ["hand2", "sb_h_double_arrow"])
        self.assertIn("Este tramo está recortado", self.editor.tl.create_text.call_args_list[0].kwargs["text"])
        self.assertFalse(self.lane.hover(self.event(12, y=5)))
        self.editor.tl.delete.assert_called_with(angles_lane.TOOLTIP)
        self.editor.tl.delete.reset_mock()
        self.lane.leave()
        self.editor.tl.delete.assert_not_called()


class MonitorTests(unittest.TestCase):
    """Which camera and file the monitor asks for."""

    def setUp(self):
        def camera(*files):
            parts = [{"path": path, "video": {"width": 16, "height": 9}, "offset": a, "duration": b - a, "scale": 1.0}
                     for path, a, b in files]
            return dict(parts[0], parts=parts)

        ed = self.ed = object.__new__(EditorMedios)
        ed.info = {"videos": [camera(("a", 0, 90)), camera(("b", 0, 90)), camera(("c1", 0, 40), ("c2", 40, 90))],
                   "sequence": {"camera": 0}, "video": {}, "video_path": "a"}
        ed._program = ed._piece = ed._vses = ed._vnext = ed.loop = ed.angle_at = ed.angle_next = None
        ed._frame_pil = ed._kept = None
        ed._preview_epoch, ed._fcache, ed._exact_frames, ed.rate = 0, {}, Mock(), 1.0
        ed._frames, ed._prefetch, ed.status, ed._clear_picture = Mock(), Mock(), Mock(), Mock()
        ed._video_session = lambda monitor, src: Mock(file=monitor["video_path"], start=src)

    def shown(self, piece, src):
        self.ed._program_camera(piece, src)
        return (self.ed._program or self.ed.info)["video_path"]

    def test_the_clip_then_the_shots_then_the_sequence(self):
        self.assertEqual(self.shown(None, 10), "a")
        self.ed.angle_at = lambda t, clip=None: None
        self.assertEqual([self.shown(None, 10), self.shown({"camera": 1}, 10)], ["a", "b"])
        self.ed._clear_picture.assert_called_once_with()
        self.ed.angle_at = lambda t, clip=None: 2
        self.assertEqual([self.shown(None, 10), self.shown(None, 50), self.shown({}, 50)], ["c1", "c2", "c2"])
        self.assertEqual(self.shown({"camera": 1}, 50), "b")
        self.assertEqual(self.shown({"camera": 0}, 50), "a")
        self.assertIsNone(self.ed._program)

    def test_missing_cameras_and_gaps_fall_back_to_the_sequence(self):
        self.ed.angle_at = lambda t, clip=None: 7
        self.assertEqual(self.shown(None, 10), "a")
        self.ed.status.assert_not_called()
        self.assertEqual(self.shown({"camera": 9}, 10), "a")
        self.ed.status.assert_called_once()
        self.ed.angle_at = Mock(return_value=1)
        self.assertEqual(self.shown(None, None), "a")
        self.ed.angle_at.assert_not_called()

    def test_between_shots_the_last_frame_stays(self):
        self.ed.angle_at = lambda t, clip=None: int(t > 20)
        self.shown(None, 30)
        self.shown(None, 10)
        self.ed._clear_picture.assert_not_called()

    def test_the_last_frame_goes_if_the_next_camera_has_none(self):
        self.ed.angle_at = lambda t, clip=None: int(t > 20)
        self.ed._frame_pil = "last of V1"
        self.ed._redibujar, self.ed._frame_rev, self.ed._t_pedido = Mock(), 0, 30
        self.shown(None, 30)
        self.ed._drop_kept()
        self.assertEqual((self.ed._frame_pil, self.ed._t_pedido), (None, 30))  # What was asked may still arrive.
        self.ed._frame_pil = "first of V2"  # Afterwards, a frame that fails does not blank the monitor.
        self.ed._drop_kept()
        self.assertEqual(self.ed._frame_pil, "first of V2")

    def play(self, *times):
        for t in times:
            self.ed._follow_monitor(t)
        return self.ed._vses.file

    def test_playback_prepares_one_decoder_and_swaps_at_the_change(self):
        self.ed.angle_at = lambda t, clip=None: int(t >= 20)
        self.ed.angle_next = lambda t, clip=None: 20 if t < 20 else None
        first = self.ed._vses = Mock(file="a")
        self.play(10, 17.9)
        self.assertIsNone(self.ed._vnext)
        self.play(18.1, 19)
        change, path, ready = self.ed._vnext
        self.assertEqual((change, path, ready.start), (20, "b", 20))
        self.assertEqual(self.play(19.99), "a")
        self.assertEqual(self.play(20.01), "b")
        self.assertIs(self.ed._vses, ready)
        first.parar.assert_called_once_with()
        ready.parar.assert_not_called()
        self.assertIsNone(self.ed._vnext)

    def test_new_shots_discard_the_decoder_that_waits(self):
        self.ed.angle_at, self.ed.angle_next = lambda t, clip=None: int(t >= 20), lambda t, clip=None: 20
        self.ed._vses = Mock(file="a")
        self.play(19)
        waiting = self.ed._vnext[2]
        self.ed.angle_at, self.ed.angle_next = lambda t, clip=None: 2, lambda t, clip=None: None
        self.ed._playback_activo = lambda: True
        self.ed.angles_changed()
        waiting.parar.assert_called_once_with()
        self.assertEqual(self.play(19.1), "c1")  # Not foreseen, so it opens now.
        self.assertEqual(self.play(38.5, 40), "c2")  # The next file of the same camera.

    def test_nothing_is_prepared_beyond_the_clip_or_the_range(self):
        self.ed.angle_at, self.ed.angle_next = lambda t, clip=None: int(t >= 20), lambda t, clip=None: 20
        self.ed._vses = Mock(file="a")
        self.ed.loop = (5, 19.5)
        self.play(19)
        self.assertIsNone(self.ed._vnext)
        self.ed.loop, self.ed._piece = None, {"source_ini": 0.0, "source_fin": 20.0}
        self.play(19)
        self.assertIsNone(self.ed._vnext)
        self.ed._piece = {"source_ini": 0.0, "source_fin": 30.0, "camera": 0}  # The clip has its own camera.
        self.play(19)
        self.assertIsNone(self.ed._vnext)

    def test_a_playback_that_stops_no_longer_says_it_plays(self):
        ed = self.ed
        ed.repro, ed.btn_play, ed.lbl_status, ed.lbl_t, ed.nav, ed.f = Mock(), Mock(), Mock(), Mock(), Mock(), Mock()
        ed._reverse = ed._prefetch_after = ed.mapa_tiempo = None
        ed._missing = lambda: None  # Los originales están en su sitio.
        ed._ready, ed.t_play, ed.info["duracion"] = (), 5.0, 90
        for said, stop, back in (("Reproduciendo", ed._stop_preview, 1), ("Deshecho: mover clip", ed._stop_preview, 0),
                                 ("Retroceso visual ×1 · K pausa", ed._stop_preview, 1),
                                 ("Reproduciendo", lambda: ed._play(reiniciar=True, desde=20), 0)):  # Salta y sigue.
            ed.lbl_status.cget.return_value, ed._refrescar_status = said, Mock()
            stop()
            self.assertEqual(ed._refrescar_status.call_count, back, said)

    def test_an_original_that_is_gone_stops_the_playback_and_says_so(self):
        ed, gone = self.ed, ValueError("No se encuentra un original válido en Cam B.mov")
        ed._warmup = ed._gap_until = None
        ed.info["path"], ed.t_play, ed._activas, ed._src_of = "Episode.tseq", 0.0, lambda: [0], lambda t: (t, None)
        for chain in (None, [{}, {}]):  # Los tramos de Con cortes y del Montaje suenan desde otro hilo, que no avisa.
            ed.repro, ed.btn_play, ed.status, ed._stop_preview, ed._chain = Mock(), Mock(), Mock(), Mock(), chain
            ed.repro.play.side_effect, ed.repro.play_pieces.return_value = gone, None
            with patch("editor_medios.media_sequence.read", side_effect=gone):
                ed._restart_audio()
            ed._stop_preview.assert_called_once_with()
            ed.btn_play.configure.assert_called_once_with(text="▶")
            ed.status.assert_called_once_with("⚠ No puedo reproducir: No se encuentra un original válido en Cam B.mov")


class StillTests(unittest.TestCase):
    def test_a_missing_picture_is_told_and_a_cancelled_one_is_not(self):
        import queue

        import medios

        told, held, go = queue.Queue(), threading.Event(), threading.Event()

        class Decoder:
            returncode = 1

            def __init__(self, cmd, **_):
                self.first = "first" in cmd

            def poll(self):
                return 1

            def terminate(self):
                pass

            def communicate(self, timeout):
                if self.first:
                    held.set()
                    go.wait(5)
                return b"", None

        with patch.object(medios, "_popen", Decoder):
            worker = medios.FrameWorker()
            worker.pedir("first", 1, None, "a", lambda *row: told.put(row))
            self.assertTrue(held.wait(5))
            worker.pedir("second", 2, None, "b", lambda *row: told.put(row))
            go.set()
            self.assertEqual(told.get(timeout=5)[:3], ("b", 2, None))
            self.assertTrue(told.empty())


if __name__ == "__main__":
    unittest.main()
