"""The programme with its cuts made: its clock, its cameras, its sound and the switch, without a display."""

import io
import os
import random
import shutil
import struct
import tempfile
import threading
import time
import unittest
import wave
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import editor_medios
import editorial_angles as angles
import editorial_trims as trims
import medios
import podcast_export as export
import program_view
import timeline_exchange as xml
from program_view import ProgramMap, ProgramPlayer, ProgramView
from test_angles_export import changes, disabled, episode, on_screen

G = (4, 1000)


class Editor(editor_medios.EditorMedios):
    """The real editor without its window. What it would draw or play is only counted."""

    def __init__(self, info):
        self.info, self.vista, self.mapa_tiempo, self._piece = info, None, None, None
        self.t_play, self.view, self.loop, self.rate = 0.0, [0.0, float(info["duracion"])], None, 1.0
        self.playing = self._reverse = False
        self.nav, self.btn_play, self.tl, self.said, self.plays = Mock(previous={}), Mock(), Mock(), [], []
        self.carriles_extra = lambda: [{"nombre": "autor", "alto": 200}]
        self.acciones_extra, self.acciones_soportadas, self._handlers = Mock(return_value=True), None, {"edit.cut_in": None}
        self._marks_height, self.lane_height = 0, 46
        self.refrescar_layout = self._dibujar_timeline = self.angles_changed = Mock()

    def _playback_activo(self):
        return self.playing

    def _stop_preview(self):
        self.playing = False

    def _play(self, reiniciar=False, desde=None):
        self.playing = True
        self.t_play = desde
        self.plays.append(desde)

    def _set_playhead(self, t, frame=True):
        self.t_play = min(max(0.0, t), self._dur())
        self.view[0] = -1.0  # The real one may turn the page.

    _mover_playhead = _set_playhead

    def status(self, message):
        self.said.append(message)


def workspace(info, cuts=None, shots=()):
    """What the view reads of the workspace, with a director that always gives the same shots."""
    editor = Editor(info)
    director = SimpleNamespace(doc={"revision": 1} if shots else None, master=None, cuts=[], pinned=None,
                               track=angles.Track(list(shots)), shots=lambda doc, cuts: list(shots),
                               lane=SimpleNamespace(name=lambda n: f"C{n + 1}"))
    w = SimpleNamespace(editor=editor, trims=cuts, angles=director, voices=None, layers=Mock(),
                        montage=SimpleNamespace(mode="source"), set_mode=Mock())
    w.program = ProgramView(w)
    return w


def cut(*ranges):
    return dict(disabled(*ranges), revision=1)


def scattered(rnd, length, count=12):
    """Cuts that touch, overlap, start at zero and leave less than a frame, as pauses and content do."""
    found = [(0.0, .4), (length - .3, length)]
    for _ in range(count):
        a = rnd.uniform(0, length - 4)
        found.append((round(a, 3), round(a + rnd.choice((.02, .3, .7, 3.5)), 3)))
    found += [(found[4][1], found[4][1] + .2), (found[5][1] + .01, found[5][1] + .5)]
    return sorted((a, min(length, b)) for a, b in found)


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.info = episode()

    def test_cuts_join_and_keep_their_identity(self):
        w = workspace(self.info, cut((10, 20), (15, 25), (40, 41)))
        first = w.program.cuts
        self.assertEqual(first, ((10, 25), (40, 41)))
        self.assertIs(w.program.cuts, first)
        w.trims = dict(w.trims, cuts=[dict(c) for c in w.trims["cuts"]], revision=2)  # Saved without changes.
        self.assertIs(w.program.cuts, first)
        w.trims["cuts"][2]["enabled"] = False
        w.trims["revision"] = 3
        self.assertEqual(w.program.cuts, ((10, 25),))
        w.trims = None
        self.assertEqual(w.program.cuts, ())

    def test_the_draft_under_review_comes_before_the_active_cuts(self):
        w = workspace(self.info, cut((10, 20)))
        w.codex = SimpleNamespace(review=SimpleNamespace(proposal=None))
        self.assertIs(w.program.document, w.trims)
        w.codex.review.proposal = draft = cut((30, 32))
        self.assertIs(w.program.document, draft)
        self.assertEqual(w.program.cuts, ((30, 32),))
        w.codex.review.proposal = cut()  # A draft that cuts nothing is still the draft.
        self.assertEqual(w.program.cuts, ())

    def test_both_clocks(self):
        w = workspace(self.info, cut((0, 2), (10, 20), (30, 31)))
        view = w.program
        for source, line in ((0, 0), (2, 0), (5, 3), (10, 8), (15, 8), (20, 8), (30.5, 18), (90, 77)):
            self.assertAlmostEqual(view.to_program(source), line)
        for line, source in ((0, 2), (3, 5), (8, 20), (18, 31), (77, 90)):
            self.assertAlmostEqual(view.to_source(line), source)
        self.assertEqual(view.map.joints, [(0, 0, 2), (8, 10, 20), (18, 30, 31)])
        self.assertTrue(all(piece["program"] for piece in view.map.pieces))
        piece = view.map.to_source(9)
        self.assertEqual((piece["index"], piece["source_t"]), (1, 21))
        self.assertIsNone(view.map.to_source(77))
        self.assertEqual(view.map.siguiente(piece)["source_ini"], 31)
        self.assertIsNone(view.map.siguiente(70))

    def test_the_editor_answers_in_fuente_on_any_clock(self):
        w = workspace(self.info, cut((10, 20)))
        ed = w.editor
        self.assertEqual((ed.source_time(12), ed.line_time(12)), (12, 12))
        w.program.set(True)
        self.assertEqual([ed.source_time(t) for t in (5, 10, 80)], [5, 20, 90])
        self.assertEqual(ed.line_time(15), 10)


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.info = episode()
        self.w = workspace(self.info, cut((10, 20), (40, 44)))
        self.view, self.ed = self.w.program, self.w.editor

    def test_the_instant_the_zoom_and_the_range_survive_both_ways(self):
        for t, view, loop in ((25.0, [20.0, 30.0], (22, 50)), (12.3, [0.0, 90.0], None), (90.0, [70.0, 20.0], (41, 43)),
                              (5.0, [50.0, 20.0], (5, 9))):
            self.ed.t_play, self.ed.view, self.ed.loop = t, list(view), loop
            self.view.set(True)
            self.assertAlmostEqual(self.ed.t_play, self.view.to_program(t))
            self.assertLessEqual(self.ed.view[1], view[1])
            if view[1] < 76 and view[0] <= t <= sum(view) and t < 80:
                self.assertAlmostEqual(self.ed.t_play - self.ed.view[0], t - view[0])  # Same place of the screen.
            if loop == (41, 43):
                self.assertIsNone(self.ed.loop)  # All of it was cut.
            self.view.set(False)
            self.assertEqual((self.ed.t_play, self.ed.view, self.ed.loop), (t, view, loop))

    def test_what_moved_in_the_view_moves_in_original(self):
        self.ed.t_play = 12.0
        self.view.set(True)
        self.ed.t_play, self.ed.loop = 35.0, (9.0, 12.0)
        self.view.set(False)
        self.assertEqual((self.ed.t_play, self.ed.loop), (49.0, (9.0, 22.0)))

    def test_it_keeps_playing_and_never_touches_the_montage(self):
        self.ed.t_play, self.ed.playing = 15.0, True
        self.view.toggle()
        self.view.toggle()
        self.assertEqual(self.ed.plays, [10.0, 15.0])
        self.assertTrue(self.ed.playing)
        self.assertEqual(self.w.montage.mode, "source")
        self.w.set_mode.assert_not_called()

    def test_a_change_of_cuts_redraws_only_what_is_on_screen(self):
        self.view.changed()
        self.assertIsNone(self.ed.mapa_tiempo)
        self.ed.t_play = 50.0
        self.view.set(True)
        before = self.view.map
        self.view.changed()
        self.assertIs(self.ed.mapa_tiempo, before)
        self.w.trims["cuts"].append({"enabled": True, "t_ini": 0, "t_fin": 5})  # Edited in place, same revision.
        self.view.changed()
        self.assertIsNot(self.ed.mapa_tiempo, before)
        self.assertEqual((self.ed.t_play, self.ed.source_time()), (31.0, 50.0))
        self.w.trims = cut((0, 90))
        self.view.changed()
        self.assertFalse(self.view.on)
        self.view.set(True)
        self.assertFalse(self.view.on)
        self.assertIn("quitan todo", self.ed.said[-1])

    def test_nothing_of_fuente_is_edited_or_drawn_on_the_other_clock(self):
        height = self.ed._alto_total()
        self.assertTrue(self.ed.ejecutar("edit.delete"))
        self.ed.acciones_extra.assert_called_once()
        self.view.set(True)
        for action in ("edit.delete", "edit.cut_in", "marks.add", "montage.add", "view.skip_trims"):
            self.ed.acciones_extra.reset_mock()
            self.assertTrue(self.ed.ejecutar(action))
            self.ed.acciones_extra.assert_not_called()
            self.assertIn("Original", self.ed.said[-1])
        self.assertNotIn("edit.cut_in", self.ed._acciones_disponibles())
        self.assertEqual([row["nombre"] for row in self.ed._carriles()], ["program:cuts"])
        self.assertEqual(self.ed._alto_total(), height)  # Laying out the window again is what takes long.
        self.view.set(False)
        self.assertEqual([row["nombre"] for row in self.ed._carriles()], ["autor"])

    def test_a_click_points_at_a_union_and_two_open_its_cut(self):
        self.view.set(True)
        x = self.ed._t2x(30, G)
        event = SimpleNamespace(x=x + 3, y=30)
        self.assertTrue(self.view.gesture("press", event, G, 20))
        self.assertEqual((self.view.selected, self.ed.t_play), (1, 30.0))
        self.assertIn("Quita 4.0 s", self.ed.said[-1])
        self.assertTrue(self.view.action("transport.play_from_item"))
        self.assertEqual(self.ed.plays, [28.0])
        self.ed.view = [20.0, 10.0]
        event.x = self.ed._t2x(30, G)
        self.assertTrue(self.view.gesture("doble", event, G, 20))
        self.assertFalse(self.view.on)
        self.assertEqual(self.ed.t_play, 40.0)
        self.assertTrue(self.ed.view[0] <= 40 and sum(self.ed.view) >= 44)

    def test_what_the_project_saves_is_always_in_fuente(self):
        self.assertEqual(self.view.captured(), {})
        self.ed.t_play, self.ed.view = 12.0, [8.0, 20.0]
        self.view.set(True)
        self.assertEqual(self.view.captured(), {"position": 12.0, "view": [8.0, 20.0], "loop": None, "program": True})
        self.ed.t_play, self.ed.view = 15.0, [5.0, 20.0]
        self.assertEqual(self.view.captured()["position"], 25.0)
        self.assertEqual(self.view.captured()["view"], [15.0, 20.0])

    def test_hundreds_of_cuts_switch_at_once(self):
        info, rnd = episode(length=5400.0), random.Random(3)
        cuts = [(t, t + rnd.uniform(.3, 1.2)) for t in (10 * i + rnd.uniform(1, 8) for i in range(500))]
        shots = changes(*((12.0 * i, i % 2) for i in range(450)), end=5400)
        w = workspace(info, cut(*cuts), shots)
        w.editor.t_play = 2700.0
        started = time.perf_counter()
        w.program.set(True)
        for row in w.program.lanes():
            row["dibujar"](Mock(), G, 20)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(w.program.map.joints), 500)
        self.assertLess(elapsed, .5)  # Around 40 ms. The margin is for a busy machine.


class TransportTests(unittest.TestCase):
    def test_the_clock_goes_back_to_zero_with_another_file(self):
        ed = Mock(t_play=72.5, rate=1.0, _reverse=None, _gen=0, _frame_rev=0, _tiles_ver=0)
        ed._texto_reloj = lambda: editor_medios.EditorMedios._texto_reloj(ed)
        editor_medios.EditorMedios.cargar(ed, None)
        ed.lbl_t.configure.assert_called_once_with(text="0:00.0")

    def test_a_narrow_row_gives_the_half_second_steps_to_the_clock_and_the_menu(self):
        ed = workspace(episode()).editor
        shown = []

        class Step:
            def winfo_manager(self):
                return "grid" if self in shown else ""

            def grid(self):
                shown.append(self)

            def grid_remove(self):
                shown.remove(self)

        ed.botones = {"nav.step_prev": Step(), "nav.step_next": Step()}
        shown += ed.botones.values()
        ed._transport_width, ed.fr_transporte = 0, Mock(**{"winfo_reqwidth.side_effect": lambda: 729 if shown else 653})
        for width, both in ((820, True), (729, True), (728, False), (660, False), (728, False), (729, True), (660, False)):
            ed.fr_transporte.winfo_width.return_value = width
            ed._fit_transport()
            self.assertEqual(len(shown), 2 if both else 0, width)


class SameProgramTests(unittest.TestCase):
    """What is seen is what the XML and the render receive."""

    def test_stretches_and_cameras_match_on_every_frame(self):
        rnd = random.Random(11)
        for rate in ("24000/1001", "24", "25", "30000/1001", "30", "50", "60"):
            fps = xml.rate(rate)
            for gap in (.0002, 0, .04, .1234567, .4, .9):
                info = episode(rate, gap=gap)
                times = sorted(rnd.uniform(0, 90) for _ in range(14))
                shots = changes((0, 0), *((t, rnd.randrange(3)) for t in times), end=90)
                document = cut(*scattered(rnd, 90.0))
                view = workspace(info, document, shots).program
                stretches = [(p["seq_ini"], p["source_ini"], p["source_fin"]) for p in view.map.pieces]
                self.assertEqual(stretches, [row[:3] for row in xml.spans(info, None, document)])
                kept = [(a, b) for _, a, b in stretches]
                self.assertEqual(kept, trims.kept_segments(view.cuts, 0, 90.0, min_keep=0))
                screen = on_screen(ET.fromstring(xml.xmeml(xml.plan(info, cuts=document, shots=shots), "Prueba")))
                rendered = {}
                for _, first, last, camera in export._picture(info, kept, shots, rate):
                    rendered.update(dict.fromkeys(range(first, last), camera))
                for f, on in enumerate(screen):
                    line = float((f + Fraction(1, 2)) / fps)
                    self.assertEqual(on, [rendered[f]] if f in rendered else [], (rate, gap, f))
                    if on and line < view.map.extent:
                        self.assertEqual(view.camera(view.to_source(line)), on[0], (rate, f))

    def test_the_monitor_asks_the_programme_only_while_it_is_on_screen(self):
        w = workspace(episode(), cut((10, 20)), changes((0, 0), (9.9, 1), (20.1, 0), (45, 2), end=90))
        w.editor.angle_at, w.editor.angle_next = lambda t, clip: 1, lambda t, clip: None
        self.assertEqual(w.editor._shot_camera(None, 25), 1)
        w.program.set(True)
        piece = w.editor.mapa_tiempo.to_source(15)
        self.assertEqual(w.editor._shot_camera(piece, piece["source_t"]), 0)
        self.assertAlmostEqual(w.program.next_change(25), 45, delta=.04)
        w.angles.pinned = 2  # The camera picked by hand to look at.
        self.assertEqual(w.editor._shot_camera(piece, piece["source_t"]), 2)

    def test_nothing_is_drawn_outside_the_programme(self):
        w = workspace(episode(), cut((10, 20), (40, 44)), changes((0, 0), (30, 1), end=90))
        w.program.set(True)
        w.editor.view = [5.0, 30.0]
        canvas = Mock()
        with patch("angles_control.color", lambda n: "#000000"):
            for row in w.program.lanes():
                row["dibujar"](canvas, G, 20)
        for call in canvas.create_rectangle.call_args_list:
            self.assertTrue(G[0] <= call.args[0] <= call.args[2] <= sum(G), call)
        tags = [call.kwargs.get("tags") for call in canvas.create_rectangle.call_args_list]
        self.assertEqual((tags.count("program-kept"), tags.count("program-shot")), (3, 2))


class Sink(io.BytesIO):
    """The input of the player, which keeps what it received."""

    def close(self):
        self.data = self.getvalue()
        super().close()


@unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
class SoundTests(unittest.TestCase):
    RATE = 8000

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "Reloj.wav"
        with wave.open(str(self.file), "wb") as sound:  # Each sample says at which 10 ms it belongs.
            sound.setparams((1, 2, self.RATE, 0, "NONE", ""))
            sound.writeframes(b"".join(struct.pack("<h", n // 80) for n in range(120 * self.RATE)))
        self.info = {"path": str(self.file), "video": None, "duracion": 120.0, "pistas": [{"delta": 0, "duracion": 120}]}

    def test_every_union_is_the_next_sample_of_the_same_sound(self):
        ranges = [(1 + i * .5, 1.2 + i * .5) for i in range(60)] + [(40, 40.013), (50, 75), (80, 80.5)]
        data = ProgramMap(self.info, cut(*ranges), ())
        for at in (0.0, 7.03):
            player, sink = ProgramPlayer(), Sink()
            pieces = data.pieces[data.to_source(at)["index"]:]
            with patch.object(program_view, "_Decoder", wraps=program_view._Decoder) as opened:
                player._feed(sink, str(self.file), [0], pieces, at, threading.Event())
            self.assertEqual(opened.call_count, 2)  # Only the long cut opens the file again.
            with wave.open(io.BytesIO(sink.data)) as sound:
                self.assertEqual((sound.getnchannels(), sound.getframerate()), (1, self.RATE))
            samples = struct.unpack(f"<{(len(sink.data) - sink.data.index(b'data') - 8) // 2}h",
                                    sink.data[sink.data.index(b"data") + 8:])
            self.assertEqual(len(samples), round((data.extent - at) * self.RATE))
            for i in range(0, len(samples), 37):
                t = at + i / self.RATE
                if min(abs(t - start) for start in data.starts) > 2 / self.RATE:
                    self.assertAlmostEqual(samples[i] / 100, data.second(t), delta=.0104, msg=t)
            self.assertEqual(player._decoders, [])

    def test_a_medium_that_ends_early_leaves_silence_and_not_a_shorter_programme(self):
        info = dict(self.info, duracion=130.0)
        data, player, sink = ProgramMap(info, cut((100, 119)), ()), ProgramPlayer(), Sink()
        player._feed(sink, str(self.file), [0], data.pieces, 0.0, threading.Event())
        self.assertEqual((len(sink.data) - sink.data.index(b"data") - 8) // 2, round(data.extent * self.RATE))
        self.assertEqual(sink.data[-2 * self.RATE:], bytes(2 * self.RATE))

    @unittest.skipUnless(medios.ffplay_disponible(), "requires FFplay")
    def test_one_player_crosses_the_unions_and_stop_leaves_nothing(self):
        data = ProgramMap(self.info, cut(*((1 + i * .5, 1.3 + i * .5) for i in range(20)), (30, 60)), ())
        player, seen, spawn = ProgramPlayer(), [], medios.popen_gestionado
        with patch.dict(os.environ, SDL_AUDIODRIVER="dummy"), \
                patch.object(medios, "popen_gestionado", side_effect=spawn) as opened:
            self.assertIsNone(player.play_pieces(str(self.file), [0], data.pieces, 0.0))
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and (not seen or seen[-1][0] < 2.0):
                if player.line() is not None:
                    seen.append((player.line(), player.position()))
                time.sleep(.01)
            player.stop()
        self.assertEqual([call.args[0][0] for call in opened.call_args_list].count("ffplay"), 1)
        self.assertGreaterEqual(seen[-1][0], 2.0)
        for one, two in zip(seen, seen[1:]):  # The clock of FFplay trembles a few milliseconds.
            self.assertGreater(two[0] - one[0], -.05)
        for line, source in seen:
            self.assertAlmostEqual(source, data.second(line), delta=.35)
        self.assertEqual((player._procs or None, player._decoders, player.line()), (None, [], None))
        self.assertIsNotNone(player.play_pieces(str(self.file), [], data.pieces, 0.0))


class ChainTests(unittest.TestCase):
    """The decoders of the picture that a run of stretches needs."""

    def editor(self, info, cuts, shots=()):
        w = workspace(info, cuts, shots)
        ed = w.editor
        ed._program = None
        w.program.set(True)
        first = ed.mapa_tiempo.to_source(0.0)
        ed._chain, ed._chain_first = ed._joined(first), 0
        ed._chain_starts = [p["seq_ini"] for p in ed._chain]
        return ed

    def test_a_gap_ends_the_run_and_a_lone_stretch_plays_as_always(self):
        ed = workspace(episode()).editor
        pieces = [dict(seq_ini=a, seq_fin=b, source_ini=0, source_fin=b - a) for a, b in ((0, 2), (2, 5), (7, 9))]
        ed.mapa_tiempo = SimpleNamespace(pieces=pieces)
        self.assertEqual(ed._joined({**pieces[0], "index": 0}), pieces[:2])
        self.assertIsNone(ed._joined({**pieces[2], "index": 2}))
        ed.mapa_tiempo = None
        self.assertIsNone(ed._joined(None))

    def test_the_position_goes_back_to_its_second_of_fuente(self):
        ed = self.editor(episode(), cut((10, 20), (40, 40.1)))
        for line, source, index in ((0, 0, 0), (9.99, 9.99, 0), (10, 20, 1), (31, 41.1, 2), (500, 90, 2)):
            t, piece = ed._at_chain(line)
            self.assertAlmostEqual(t, source)
            self.assertEqual(piece["index"], index)

    def test_short_cuts_reuse_the_decoder_and_long_ones_open_another(self):
        ed = self.editor(episode(), cut((5, 5.2), (10, 20), (30, 30.2)), changes((0, 0), (25, 1), end=90))
        with patch.object(ed, "_monitor_at", side_effect=lambda piece, src: dict(
                ed.info, video_path=("A", "B1", "C")[ed._shot_camera(piece, src) or 0])):
            points = [(round(at, 3), round(src, 3), monitor["video_path"]) for at, src, monitor, _ in ed._swap_points(0.0)]
        self.assertEqual([p for p in points if p[1] < 41], [(0, 0, "A"), (9.8, 20, "A"), (14.8, 25, "B1")])


if __name__ == "__main__":
    unittest.main()
