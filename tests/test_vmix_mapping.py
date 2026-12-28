"""Five-mic studio, legacy presets and simulated vMix. No network or audio devices."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import vmix_director as vm
import vmix_mapping as mapping


def studio():
    # Channel numbers deliberately differ from both row positions and video inputs.
    mics = mapping.microphones({}, ["Ana", "Beto", "Cris", "Dani"])
    mapping.add_mic(mics)
    for i, (mic, video) in enumerate(zip(mics.values(), [1, 2, 4, 5, 6])):
        mic.update(channel=str(i + 10), camera=str(video))
    shared = [
        dict(camera="3", members=["mic0", "mic1"]),
        dict(camera="7", members=["mic1", "mic4"]),
    ]
    return dict(mics=mics, shared=shared, wide="8", confirm=".48", hold="2.4", quiet="2.5")


def track(director, frames):
    cuts = []
    tick = 0
    for duration, channels in frames:
        for _ in range(duration):
            active = [r.channel in channels for r in director.routes]
            target = director.step(tick * .032, active)
            if target is not None:
                cuts.append((tick, target))
            tick += 1
    return cuts


class CameraTests(unittest.TestCase):
    def test_individual_two_overlapping_pairs_uncovered_and_silence(self):
        d, _ = mapping.make_director(studio())
        cuts = track(d, [
            (100, {10}), (100, {10, 11}), (100, {11}), (100, {11, 14}),
            (100, {14}), (100, {10, 14}), (100, {12}), (100, set()),
        ])
        self.assertEqual([cam for _, cam in cuts], [1, 3, 2, 7, 6, 8, 4, 8])
        self.assertGreaterEqual((cuts[1][0] - 100) * .032, .72)
        self.assertTrue(all((b[0] - a[0]) * .032 >= 2.4 for a, b in zip(cuts, cuts[1:])))

    def test_exact_pair_before_larger_group_and_ties_prefer_current(self):
        cfg = studio()
        cfg["shared"].insert(0, dict(camera="9", members=["mic0", "mic1", "mic2"]))
        cfg["shared"].append(dict(camera="15", members=["mic0", "mic1"]))
        d, _ = mapping.make_director(cfg)
        self.assertEqual(d._target({10, 11}), (3, True))
        self.assertEqual(d._target({10, 11, 12}), (9, True))
        self.assertEqual(d._target({10, 12}), (9, True))
        self.assertEqual(d._target({10, 12, 14}), (8, True))
        d.live = 15
        self.assertEqual(d._target({10, 11}), (15, True))
        self.assertEqual(d._target({10}), (1, False))

    def test_finished_reply_does_not_trigger_a_cut_from_persistence(self):
        d, _ = mapping.make_director(studio())
        d.live = 1
        # 640 ms of overlap. At 736 ms only B remains.
        cuts = track(d, [(105, {10}), (20, {10, 11}), (100, {11})])
        self.assertEqual([cam for _, cam in cuts], [2])
        d, _ = mapping.make_director(studio())
        self.assertEqual(track(d, [(12, {10}), (15, set())]), [])

    def test_no_general_holds_when_uncovered_or_quiet(self):
        cfg = studio()
        cfg["wide"] = ""
        d, _ = mapping.make_director(cfg)
        self.assertEqual(d.cameras, set(range(1, 8)))
        cuts = track(d, [(120, set()), (110, {10, 11}), (110, {11, 12}), (110, set()), (110, {14})])
        self.assertEqual([cam for _, cam in cuts], [3, 6])

    def test_preexisting_mapping_and_repeated_primary(self):
        cfg = studio()
        cfg["mics"] = mapping.microphones(
            {"mic0": dict(camera="21", label="Primera"), "mic1": dict(camera="21")}, []
        )
        cfg["shared"] = []
        d, keys = mapping.make_director(cfg)
        self.assertEqual(len(keys), 4)
        self.assertEqual(d.routes[0].label, "Primera")
        self.assertEqual(track(d, [(20, {1, 2})]), [(15, 21)])

    def test_sixteen_rows_editing_and_json_round_trip(self):
        cfg = studio()
        mics = cfg["mics"]
        while len(mics) < 16:
            mapping.add_mic(mics)
            mics[f"mic{len(mics)-1}"]["camera"] = str(20 + len(mics))
        mapping.remove_mic(mics, cfg["shared"], "mic2")
        mapping.add_mic(mics)
        mics["mic16"]["camera"] = "40"
        mics["mic4"].update(channel="53", label="Nuevo nombre")
        d, keys = mapping.make_director(json.loads(json.dumps(cfg)))
        self.assertEqual(len(d.routes), 16)
        self.assertEqual(len(d.primary), 16)
        self.assertEqual(keys[3], "mic4")
        self.assertEqual(d._target({11, 53}), (7, True))
        self.assertIn("Beto + Nuevo nombre → V7", mapping.summary(d))

    def test_disabled_and_removed_mics_do_not_reassign_their_shots(self):
        cfg = studio()
        cfg["mics"]["mic1"]["enabled"] = False
        d, keys = mapping.make_director(cfg)
        self.assertEqual(d.cameras, {1, 4, 5, 6, 8})
        self.assertEqual(keys, ["mic0", "mic2", "mic3", "mic4"])
        cfg["mics"]["mic1"]["enabled"] = True
        self.assertIn(7, mapping.make_director(cfg)[0].cameras)
        mapping.remove_mic(cfg["mics"], cfg["shared"], "mic4")
        mapping.add_mic(cfg["mics"])
        cfg["mics"]["mic4"]["camera"] = "16"
        with self.assertRaisesRegex(ValueError, "dos personas"):
            mapping.make_director(cfg)

    def test_reject_invalid_shots(self):
        for camera, members in [
            ("", ["mic0", "mic1"]), ("0", ["mic0", "mic1"]), ("2", ["mic0", "mic1"]),
            ("8", ["mic0", "mic1"]), ("7", ["mic0", "mic1"]), ("3", ["mic0", "missing"]),
            ("3", ["mic0", "mic0"]),
        ]:
            with self.subTest(camera=camera, members=members), self.assertRaises(ValueError):
                cfg = studio()
                cfg["shared"][0] = dict(camera=camera, members=members)
                mapping.make_director(cfg)

    def test_a_time_that_is_not_a_number_names_its_field(self):
        for key, name in (("confirm", "Confirmar"), ("hold", "Plano mín"), ("quiet", "Silencio")):
            for value in ("", "dos"):
                with self.subTest(key=key, value=value), \
                        self.assertRaisesRegex(ValueError, f"{name}.*Escribe un número"):
                    mapping.make_director({**studio(), key: value})

    def test_a_studio_that_does_not_answer_says_what_to_check(self):
        class Web(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<p>Otra cosa")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Web) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            api = vm.VMix(f"127.0.0.1:{server.server_port}")
            with self.assertRaisesRegex(ValueError, "estado XML de vMix"):
                api.read()
        with self.assertRaisesRegex(ValueError, "Sin conexión con vMix.*Web Controller"):
            api.read()

    def test_monitor_and_explicitly_armed_mock(self):
        for armed in [False, True]:
            d, _ = mapping.make_director(studio())
            api = vm.VMix("example.invalid")
            inputs = {n: {"key": f"key-{n}"} for n in range(1, 9)}
            sent = threading.Event()

            def frames(*args):
                for _ in range(35):
                    yield [False, True, False, False, True], [-65, -20, -65, -65, -20]
                if armed:
                    self.assertTrue(sent.wait(2))

            with (
                patch.object(vm, "VMix", return_value=api),
                patch.object(vm, "HTTPConnection", side_effect=AssertionError("network")),
                patch.object(api, "read", return_value=(inputs, 1)),
                patch.object(api, "_request", side_effect=lambda q: sent.set()) as send,
                patch.object(vm, "time") as clock,
                patch.object(vm, "meters", frames),
            ):
                clock.monotonic.side_effect = [k * .032 for k in range(35)]
                vm.run(d, "example.invalid", threading.Event(), lambda *args: None, armed=armed)
                self.assertEqual(d.live, 7)
                if armed:
                    self.assertEqual(set(api.keys), set(inputs))
                    send.assert_called_once_with({"Function": "CutDirect", "Input": "key-7"})
                else:
                    send.assert_not_called()

    def test_missing_shared_input_prevents_arming(self):
        d, _ = mapping.make_director(studio())
        inputs = {n: {"key": f"key-{n}"} for n in d.cameras if n != 7}
        with (
            patch.object(vm.VMix, "read", return_value=(inputs, 1)),
            patch.object(vm.VMix, "_request") as send,
            self.assertRaisesRegex(ValueError, "Falta"),
        ):
            vm.run(d, "example.invalid", threading.Event(), lambda *a: None, armed=True)
        send.assert_not_called()
