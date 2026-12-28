import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from timeline_sync import TimelineSync, blocked, group_indices, seconds


def typed(text):
    """La persona escribe `text` en el cuadro y pulsa Aceptar."""
    return patch("project_ui.Prompt", lambda *_, read: Mock(ask=lambda: read(text)))


class LinkedTracks(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"kind": "video", "label": "V1", "path": "camera.mov", "offset": 2},
            {"kind": "audio", "label": "A1", "path": "camera.mov", "offset": 2},
            {"kind": "audio", "label": "A2", "path": "mic.wav", "offset": 0},
        ]
        sources = Mock(loading=False)
        sources.snapshot.return_value = self.rows
        self.sync = TimelineSync(
            SimpleNamespace(sources=sources, worker=None, processing=False, editor=Mock(), info=True)
        )

    def test_dispatch_waits_until_tk_has_applied_the_result(self):
        self.sync.w.processing = True
        self.sync.auto()
        self.sync.precise(0)
        self.sync.w.sources.add.assert_not_called()


    def test_lock_option_and_unlink(self):
        self.assertEqual(group_indices(self.rows, 0), {0, 1})
        self.assertEqual(group_indices(self.rows, 1), {1})
        self.rows[1]["locked"] = True
        self.assertTrue(blocked(self.rows, group_indices(self.rows, 0)))
        self.assertEqual(group_indices(self.rows, 0, independent=True), {0})
        self.sync.auto()
        self.sync.precise(0)
        self.sync.w.sources.add.assert_not_called()
        self.rows[0]["linked"] = False
        self.assertEqual(group_indices(self.rows, 0), {0})

    def test_relink_preserves_relative_offset_on_numeric_edit(self):
        self.rows[0]["linked"] = self.rows[1]["linked"] = True
        self.rows[1]["offset"] = 3
        with typed("1,25"):
            self.sync.precise(1)
        self.assertEqual([r["offset"] for r in self.rows], [0.25, 1.25, 0])
        self.sync.w.sources.add.assert_called_once()


class EpisodeCameras(unittest.TestCase):
    """Cameras around a transcribed voice: only pictures move, and they may start before zero."""

    def setUp(self):
        self.rows = [
            {"kind": "audio", "label": "Voz", "path": "mic.wav"},
            {"kind": "video", "label": "A", "path": "a.mov", "offset": -9.4},
            {"kind": "video", "label": "B1", "path": "b1.mp4", "offset": -23.1, "group": "cam-b"},
            {"kind": "video", "label": "B2", "path": "b2.mp4", "offset": 1672.0, "group": "cam-b"},
        ]
        for row in self.rows:
            row["stream"] = 0
        videos = [{"duration": 4384}, {"duration": 3300}]
        info = {"sequence": {"tracks": self.rows, "program": 4347.8}, "videos": videos,
                "pistas": [{"duracion": 4347.8, "source_path": "mic.wav"}]}
        sources = Mock(loading=False, dialog=None)
        sources.snapshot.side_effect = lambda: copy.deepcopy(self.rows)
        sources.videos.return_value = videos
        editor = Mock(_gen=1, aqua=True, view=[0, 4000.0])
        editor._x2t.side_effect = lambda x, g: x
        self.sync = TimelineSync(SimpleNamespace(
            sources=sources, worker=None, processing=False, editor=editor, info=info, result=True,
            montage=SimpleNamespace(mode="source"), pipeline_title=Mock(), _append_log=Mock(),
            layers=SimpleNamespace(tool="select", store=Mock(), history=Mock())))
        voices = patch("sequence_retime.transcribed", return_value={"mic.wav"})
        voices.start()
        self.addCleanup(voices.stop)
        self.sync.w.layers.history.can_undo.return_value = False
        self.sync.w.layers.history.can_redo.return_value = False

    def moved(self):
        rows = self.sync.w.sources.add.call_args.kwargs["rows"]
        return [row.get("offset", 0) for row in rows]

    def drag(self, kind, index, start, end):
        g = (0, 4000)
        self.assertTrue(self.sync.press(kind, index, SimpleNamespace(x=start, state=0), g))
        self.sync.gesture("release", SimpleNamespace(x=end, state=0), g, 0)

    def test_dragging_a_split_camera_moves_all_its_files_and_nothing_else(self):
        self.drag("video", 1, 100, 90)
        self.assertEqual(self.moved(), [0, -9.4, -33.1, 1662.0])

    def test_a_transcribed_voice_cannot_lose_its_first_words(self):
        self.drag("audio", 0, 100, 50)
        self.sync.w.sources.add.assert_not_called()

    def test_dragging_before_the_start_pushes_the_others_with_their_edits(self):
        self.sync.w.info["sequence"].pop("program")
        self.sync.w.info["videos"], self.rows[1:] = [], [dict(self.rows[0], path="b.wav", offset=2.0)]
        self.sync.w.info["pistas"] *= 2
        self.drag("audio", 1, 100, 95.0004)
        self.assertEqual(self.moved(), [3.0, 0.0004])
        self.assertEqual(self.sync.w.sources.add.call_args.kwargs["lead"], 3.0)
        self.drag("audio", 1, 100, 110)
        self.assertEqual(self.sync.w.sources.add.call_args.kwargs["lead"], 0)

    def test_exact_position_accepts_a_start_before_the_episode(self):
        for text in ("-24,1", "-24.1"):
            with typed(text):
                self.sync.precise(2)
            self.assertEqual(self.moved(), [0, -9.4, -24.1, 1671.0])
        with typed("-10,4"):
            self.sync.precise(1)
        self.assertEqual(self.moved(), [0, -10.4, -23.1, 1672.0])
        self.sync.w.sources.add.reset_mock()
        with typed("-9.4"):  # Aceptar sin cambiar nada no la mueve.
            self.sync.precise(1)
        self.sync.w.sources.add.assert_not_called()

    def test_a_position_that_is_not_valid_is_explained_in_spanish(self):
        for text in ("", "tres", "nan", "1:20"):
            with self.assertRaisesRegex(ValueError, "Escribe los segundos"):
                seconds(text)
        with self.assertRaisesRegex(ValueError, r"antes de -9\.400 s"):
            seconds("-9,41", -9.4)
        self.assertEqual(seconds(" -9,4 ", -9.39999), -9.39999)  # Lo que se lee, con sus decimales.

    def test_undo_removes_the_cameras_and_redo_brings_them_back(self):
        before = copy.deepcopy(self.rows[:1])
        self.sync.loaded({"operation": "cameras", "before": before, "scroll": 0, "reused": True})
        self.sync.w.sources.snapshot.side_effect = lambda: copy.deepcopy(self.rows)
        self.assertTrue(self.sync.action("edit.undo"))
        call = self.sync.w.sources.add.call_args.kwargs
        self.assertEqual((call["operation"], [r["path"] for r in call["rows"]]), ("undo", ["mic.wav"]))
        self.sync.loaded({"operation": "undo", "before": copy.deepcopy(self.rows), "scroll": 0})
        self.sync.w.sources.snapshot.side_effect = lambda: before
        self.assertTrue(self.sync.action("edit.redo"))
        self.assertEqual(self.sync.w.sources.add.call_args.kwargs["rows"], self.rows)

    def test_undoing_tracks_asks_before_losing_something(self):
        before, w = copy.deepcopy(self.rows[:1]), self.sync.w
        w.f, w.info["sequence"]["tracks"] = Mock(), before
        self.sync.loaded({"operation": "cameras", "before": before, "before_program": 4347.8, "scroll": 0})
        history = w.layers.history
        history.can_redo.return_value, w.sources.light.return_value = True, False
        with patch("timeline_sync.messagebox.askokcancel", return_value=False) as ask:
            self.assertTrue(self.sync.action("edit.undo"))
            w.sources.add.assert_not_called()
            self.assertIn("rehacer", ask.call_args.args[1])
            history.can_redo.return_value = False
            before.append(dict(self.rows[0], path="b.wav", label="Micro B"))
            self.rows.append(dict(before[-1], path="c.wav", label="Micro C"))
            with patch("sequence_retime.transcribed", return_value={"mic.wav", "c.wav"}):
                self.sync.action("edit.undo")
            self.assertIn("Micro C", ask.call_args.args[1])
            self.assertIn("transcripción", ask.call_args.args[1])
            self.assertEqual(ask.call_count, 2)
            self.sync.action("edit.undo")
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(w.sources.add.call_args.kwargs["program"], 4347.8)
        self.sync.loaded({"operation": "undo", "before": copy.deepcopy(self.rows), "scroll": 0})
        self.assertIn("se quita", w.editor._info_line)

    def test_undoing_a_move_asks_only_if_it_opens_another_session(self):
        w, before = self.sync.w, copy.deepcopy(self.rows)
        w.f, w.layers.history.can_redo.return_value = Mock(), True
        before[0]["offset"] = 3
        self.sync.loaded({"operation": "move", "before": before, "before_program": 4347.8, "scroll": 0})
        with patch("timeline_sync.messagebox.askokcancel", return_value=False) as ask:
            w.sources.light.return_value = True
            self.sync.action("edit.undo")
            ask.assert_not_called()
            w.sources.add.assert_called_once()
            w.sources.light.return_value = False
            self.sync.action("edit.undo")
            w.sources.add.assert_called_once()
            self.assertIn("su posición anterior. Lo que acabas de deshacer", ask.call_args.args[1])
            w.layers.history.can_redo.return_value = False
            self.sync.action("edit.undo")
        ask.assert_called_once()
        self.assertEqual(w.sources.add.call_count, 2)

    def test_undoing_an_earlier_start_brings_everything_back(self):
        self.sync.loaded({"operation": "cameras", "before": self.rows[:1], "scroll": 0, "reused": True,
                          "early": "Micro C", "lead": 11.7})
        editor, add = self.sync.w.editor, self.sync.w.sources.add
        self.assertIn("El episodio empieza ahora 11,7 s antes, con Micro C", editor._info_line)
        self.assertIn("se han movido con las voces", self.sync.w._append_log.call_args.args[0])
        self.sync.action("edit.undo")
        self.assertEqual(add.call_args.kwargs["lead"], -11.7)
        self.sync.loaded({"operation": "undo", "before": self.rows, "scroll": 0, "lead": -11.7})
        self.sync.action("edit.redo")
        self.assertEqual(add.call_args.kwargs["lead"], 11.7)


class CameraSummary(unittest.TestCase):
    def test_result_names_joined_files_gaps_and_what_was_left_out(self):
        from cameras_ui import coverage, describe

        part = lambda path, offset, duration: dict(path=path, label=path, offset=offset, scale=1, duration=duration)
        whole = {"parts": [part("b1", -5, 55), part("b2", 50.02, 60)]}
        short = {"parts": [part("a", 10, 40)]}
        self.assertEqual(coverage(whole, 100), [])
        self.assertEqual(coverage(short, 100), [(0.0, 10), (50, 100)])
        ok = dict(status="ok", matches=29, error_ms=1.25)
        state = {"sync": [dict(ok, path="b1", label="b1"), dict(ok, path="b2", label="b2"),
                          dict(path="z", label="z", status="failed", reason="Sin sonido."),
                          dict(path="m", label="m", status="mismatch", offset=.2, drift=.3)]}
        joined, failed, mic = describe({"videos": [whole, short], "duracion": 100}, state)
        self.assertIn("b1  +  b2", joined["title"])
        self.assertIn("antes del episodio", joined["lines"][0])
        self.assertEqual((joined["warning"], failed["warning"], mic["warning"]), (False, True, True))
        self.assertIn("No se ha añadido", failed["lines"][0])
        self.assertIn("+0.200", mic["lines"][0])
        self.assertIn("se separa 0.30 s", mic["lines"][-1])
