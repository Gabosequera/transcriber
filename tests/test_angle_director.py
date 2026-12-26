"""Automatic camera decisions: who is shown, when it changes and what is never allowed."""

import random
import unittest

from angle_director import PACES, direct

A, B, C = "ana", "beto", "cris"
CLOSE = [{A}, {B}]
SHARED = [{A}, {B}, {A, B}]


def turns(*rows, start=0.0, gap=0.4):
    """Phrases one after another: ("ana", 5) speaks for five seconds, (None, 5) is a silence."""
    activity, t = {}, start
    for voice, seconds in rows:
        if voice:
            activity.setdefault(voice, []).append((round(t, 3), round(t + seconds, 3)))
        t += seconds + (gap if voice else 0)
    return activity, round(t, 3)


def plan(activity, seen, length, *, kept=None, pace="balanced", variety=False, **more):
    return direct(activity, [frozenset(v) for v in seen], kept or [(0.0, length)], length,
                  pace=pace, variety=variety, **more)


def cameras(shots):
    return [s.camera for s in shots]


def at(shots, t):
    return next(s for s in shots if s.t_ini <= t < s.t_fin)


class VoiceTests(unittest.TestCase):
    def test_each_voice_gets_its_camera_just_before_it_speaks(self):
        activity, length = turns((A, 10), (B, 10), (A, 10))
        shots = plan(activity, CLOSE, length)
        self.assertEqual(cameras(shots), [0, 1, 0])
        self.assertEqual([s.reason for s in shots], ["voice"] * 3)
        # Half of a pause of 0.4 s.
        self.assertEqual([s.t_ini for s in shots], [0.0, 10.2, 20.6])

    def test_the_lead_is_short_in_a_longer_pause(self):
        shots = plan({A: [(0, 10)], B: [(12, 22)]}, CLOSE, 22.0)
        self.assertEqual(shots[1].t_ini, 11.8)

    def test_a_voice_that_comes_in_over_another_gets_the_camera_at_its_onset(self):
        shots = plan({A: [(0, 10)], B: [(9.4, 20)]}, CLOSE, 20.0)
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(0, 0.0), (1, 9.4)])

    def test_the_first_shot_is_already_on_the_first_voice(self):
        self.assertEqual(cameras(plan({B: [(2, 12)]}, CLOSE, 12.0)), [1])

    def test_short_interjections_never_change_the_camera(self):
        activity = {A: [(0, 30), (30.6, 60)], B: [(8, 8.5), (20, 20.7), (30.1, 30.5), (44, 44.8)]}
        for pace in PACES:
            for seen in (CLOSE, SHARED):
                self.assertEqual(cameras(plan(activity, seen, 60.0, pace=pace)), [0])

    def test_a_calm_pace_ignores_replies_that_a_lively_one_shows(self):
        activity, length = turns((A, 15), (B, 2.6), (A, 15))
        self.assertEqual(cameras(plan(activity, CLOSE, length, pace="calm")), [0])
        self.assertEqual(cameras(plan(activity, CLOSE, length, pace="lively")), [0, 1, 0])

    def test_a_voice_without_camera_changes_nothing(self):
        activity, length = turns((A, 10), (C, 8), (A, 10), (B, 8))
        self.assertEqual(cameras(plan(activity, CLOSE, length)), [0, 1])


class SharedTests(unittest.TestCase):
    def test_two_voices_together_get_the_camera_that_has_both(self):
        """The request that started this: A on one camera, B and C on another."""
        activity = {A: [(0, 10), (20, 30)], B: [(10.3, 19.8)], C: [(10.5, 19.6)]}
        shots = plan(activity, [{A}, {B}, {C}, {B, C}], 30.0)
        self.assertEqual(cameras(shots), [0, 3, 0])
        self.assertEqual(shots[1].reason, "together")

    def test_the_tightest_camera_with_everyone_wins(self):
        activity = {A: [(0, 10)], B: [(0, 10)]}
        self.assertEqual(cameras(plan(activity, [{A, B, C}, {A}, {A, B}, {B}], 10.0)), [2])
        self.assertEqual(cameras(plan(dict(activity, cris=[(0, 10)]), [{A, B}, {A, B, C}], 10.0)), [1])

    def test_a_voice_without_close_up_uses_the_wide_one(self):
        activity, length = turns((A, 12), (B, 12), (A, 12))
        shots = plan(activity, [{A}, {A, B}], length)
        self.assertEqual(cameras(shots), [0, 1, 0])
        self.assertEqual(shots[1].reason, "voice")

    def test_fast_exchange_goes_to_the_shared_camera(self):
        activity, length = turns((A, 15), *[(B, 1.5), (A, 1.5)] * 6, (B, 15))
        shots = plan(activity, SHARED, length)
        self.assertEqual(cameras(shots), [0, 2, 1])
        self.assertEqual(shots[1].reason, "exchange")

    def test_a_few_short_replies_open_the_shot_to_whoever_gives_them(self):
        activity, length = turns((B, 15), (A, 2), (B, 3), (A, 2), (B, 3), (B, 15))
        self.assertEqual(cameras(plan(activity, [{A, B}, {B}], length)), [1, 0, 1])

    def test_long_turns_on_one_camera_are_not_an_exchange(self):
        activity, length = turns((A, 60), (B, 60), (C, 5))
        self.assertEqual(plan(activity, [{A, B}, {C}], length, variety=False)[0].reason, "turns")

    def test_fast_exchange_without_shared_camera_does_not_ping_pong(self):
        activity, length = turns((A, 15), *[(B, 1.5), (A, 1.5)] * 6, (B, 15))
        self.assertEqual(cameras(plan(activity, CLOSE, length)), [0, 1])

    def test_overlap_without_shared_camera_stays_on_who_had_the_floor(self):
        activity = {A: [(0, 30)], B: [(10, 16)]}
        self.assertEqual(cameras(plan(activity, CLOSE, 30.0)), [0])
        self.assertEqual(cameras(plan(activity, SHARED, 30.0)), [0, 2, 0])


class SilenceTests(unittest.TestCase):
    def test_a_long_silence_goes_to_the_widest_camera(self):
        activity, length = turns((A, 10), (None, 14), (B, 10))
        shots = plan(activity, SHARED, length)
        self.assertEqual(cameras(shots), [0, 2, 1])
        self.assertEqual(shots[1].reason, "quiet")

    def test_a_silence_changes_nothing_when_no_camera_is_wider(self):
        activity, length = turns((A, 10), (None, 14), (A, 10))
        self.assertEqual(cameras(plan(activity, CLOSE, length)), [0])
        activity, length = turns((A, 10), (None, 14), (B, 10))
        self.assertEqual([s.t_ini for s in plan(activity, CLOSE, length)], [0.0, 24.2])

    def test_no_speech_at_all(self):
        shots = plan({A: [], B: []}, CLOSE, 50.0, variety=True)
        self.assertEqual([tuple(s) for s in shots], [(0.0, 50.0, 0, "hold")])
        self.assertEqual(cameras(plan({}, SHARED, 50.0)), [2])


class CutTests(unittest.TestCase):
    def test_a_change_lands_on_a_nearby_cut(self):
        activity = {A: [(0, 10)], B: [(20.2, 30)]}
        kept = [(0.0, 10.3), (20.0, 30.0)]
        self.assertEqual([s.t_ini for s in plan(activity, CLOSE, 30.0, kept=kept)], [0.0, 20.0])
        # Even if the voice needs a moment more to finish.
        activity = {A: [(0, 10), (20, 20.2)], B: [(20.2, 30)]}
        self.assertEqual([s.t_ini for s in plan(activity, CLOSE, 30.0, kept=kept)], [0.0, 20.0])

    def test_no_change_right_after_or_before_a_cut(self):
        """Two jumps in a row look like a mistake: the change is on the cut or clearly away from it."""
        rng, cuts = random.Random(3), 0
        for _ in range(60):
            activity, length = turns(*[(v, rng.uniform(1, 9)) for v in (A, B) * 20], gap=.3)
            a = round(rng.uniform(5, length - 20), 3)
            kept = [(0.0, a), (a + 5, length)]
            for shot in plan(activity, SHARED, length, kept=kept, variety=True)[1:]:
                near = min(abs(shot.t_ini - a), abs(shot.t_ini - a - 5))
                self.assertTrue(near < 1e-6 or near > .29, near)
                cuts += near < 1e-6
        self.assertGreater(cuts, 10)

    def test_rhythm_is_measured_after_cutting(self):
        """Ten seconds of B in Fuente, but only one survives: it is an interjection."""
        activity = {A: [(0, 10), (20, 30)], B: [(10, 20)]}
        self.assertEqual(cameras(plan(activity, CLOSE, 30.0, kept=[(0, 11), (20, 30)])), [0])
        self.assertEqual(cameras(plan(activity, CLOSE, 30.0)), [0, 1, 0])

    def test_removed_speech_does_not_count(self):
        activity = {A: [(0, 10), (30, 40)], B: [(10, 30)]}
        self.assertEqual(cameras(plan(activity, CLOSE, 40.0, kept=[(0, 10), (30, 40)])), [0])

    def test_nothing_kept(self):
        shots = direct({A: [(0, 5)]}, [frozenset(), frozenset({A})], [], 10.0, available=[[(0, 10)]] * 2)
        self.assertEqual([tuple(s) for s in shots], [(0.0, 10.0, 1, "hold")])

    def test_thousands_of_tiny_stretches(self):
        activity, length = turns(*[(A, 7), (B, 6)] * 40)
        kept = [(round(i * .1, 3), round(i * .1 + .06, 3)) for i in range(int(length * 10))]
        shots = plan(activity, CLOSE, length, kept=kept, variety=True)
        starts = {a for a, _ in kept}
        self.assertGreater(len(shots), 20)
        self.assertTrue(all(any(a <= s.t_ini < a + .06 for a in starts) for s in shots))


class PictureTests(unittest.TestCase):
    def test_a_camera_that_starts_late_is_covered_by_the_other(self):
        activity, length = turns((A, 30))
        shots = plan(activity, SHARED, length, available=[[(12, length)], [(0, length)], [(0, length)]])
        self.assertEqual([(s.camera, s.t_ini, s.reason) for s in shots], [(2, 0.0, "picture"), (0, 12, "voice")])

    def test_a_hole_is_covered_without_a_flash(self):
        full = [(0, 60.0)]
        shots = plan({A: [(0, 60)]}, SHARED, 60.0, available=[[(0, 20), (20.5, 60)], full, full])
        self.assertEqual(cameras(shots), [0, 2, 0])
        self.assertLessEqual(shots[1].t_ini, 20)
        self.assertGreaterEqual(shots[1].t_fin - shots[1].t_ini, PACES["balanced"].shortest)

    def test_a_camera_without_voices_is_the_last_resort(self):
        activity, length = turns((A, 10), (B, 40), (A, 10))
        full = [(0, length)]
        shots = plan(activity, [{A}, {B}, ()], length, available=[full, [(0, 12)], full])
        self.assertNotIn(2, cameras(shots))
        shots = plan(activity, [{A}, {B}, ()], length, available=[[(0, 30)], [(0, 30)], full])
        self.assertEqual((shots[-1].camera, shots[-1].t_ini, shots[-1].reason), (2, 30, "picture"))

    def test_without_any_picture_the_camera_stays(self):
        shots = plan({A: [(0, 10)], B: [(10, 40)]}, CLOSE, 40.0, available=[[(0, 9)], [(25, 40)]])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(0, 0.0), (1, 25)])
        self.assertEqual(len(plan({A: [(0, 10)]}, CLOSE, 10.0, available=[[], []])), 1)

    def test_a_single_usable_camera(self):
        activity, length = turns((A, 100), (B, 100))
        shots = plan(activity, [{A, B}, ()], length, variety=True)
        self.assertEqual([tuple(s) for s in shots], [(0.0, length, 0, "hold")])


class FixTests(unittest.TestCase):
    def test_a_fix_is_exact_and_shorter_than_any_automatic_shot(self):
        shots = plan({A: [(0, 30)]}, CLOSE, 30.0, fixes=[(10.0, 10.8, 1)])
        self.assertEqual([tuple(s) for s in shots],
                         [(0.0, 10.0, 0, "voice"), (10.0, 10.8, 1, "manual"), (10.8, 30.0, 0, "voice")])

    def test_a_fix_joins_the_shot_of_the_same_camera(self):
        activity, length = turns((A, 20), (B, 20))
        self.assertEqual(cameras(plan(activity, CLOSE, length, fixes=[(5, 9, 0), (30, 33, 1)])), [0, 1])

    def test_fixes_on_the_edges_and_side_by_side(self):
        shots = plan({A: [(0, 30)]}, SHARED, 30.0, fixes=[(0, 4, 1), (20, 25, 2), (25, 30, 1)])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(1, 0.0), (0, 4), (2, 20), (1, 25)])

    def test_there_are_no_flashes_around_a_fix(self):
        shots = plan({A: [(0, 30)]}, CLOSE, 30.0, fixes=[(0.5, 10, 1), (11, 20, 1)])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(1, 0.0), (0, 20)])

    def test_a_fix_across_a_cut(self):
        shots = plan({A: [(0, 40)]}, CLOSE, 40.0, kept=[(0, 15), (25, 40)], fixes=[(12, 28, 1)])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(0, 0.0), (1, 12), (0, 28)])
        # It starts in what was removed, so it is first seen where the program continues.
        shots = plan({A: [(0, 40)]}, CLOSE, 40.0, kept=[(0, 15), (25, 40)], fixes=[(20, 30, 1)])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(0, 0.0), (1, 25), (0, 30)])

    def test_a_fix_wins_even_without_picture(self):
        shots = plan({A: [(0, 30)]}, CLOSE, 30.0, available=[[(0, 30)], [(0, 14)]], fixes=[(10, 18, 1)])
        self.assertEqual([(s.camera, s.t_ini) for s in shots], [(0, 0.0), (1, 10), (0, 18)])

    def test_only_corrections_by_hand(self):
        shots = plan({}, [(), ()], 40.0, fixes=[(10, 20, 1)])
        self.assertEqual([(s.camera, s.reason) for s in shots], [(0, "hold"), (1, "manual"), (0, "hold")])


class VarietyTests(unittest.TestCase):
    def monologue(self, seconds=180):
        """Phrases of A with one sound of B halfway."""
        return {A: [(t, t + 3.6) for t in range(0, seconds, 4)], B: [(90.5, 91.0)]}, float(seconds)

    def test_long_shots_get_a_few_seconds_of_another_camera(self):
        activity, length = self.monologue()
        self.assertEqual(cameras(plan(activity, SHARED, length)), [0])
        for pace, setting in PACES.items():
            shots = plan(activity, SHARED, length, pace=pace, variety=True)
            asides = [s for s in shots if s.reason == "variety"]
            self.assertGreaterEqual(len(asides), length // setting.stale - 1)
            self.assertEqual({s.camera for s in asides}, {2})
            self.assertTrue(all(setting.shortest <= s.t_fin - s.t_ini <= 10 for s in asides))
            self.assertTrue(all(s.t_fin - s.t_ini < setting.stale for s in shots))

    def test_never_away_from_who_is_speaking(self):
        activity, length = self.monologue()
        self.assertEqual(cameras(plan(activity, CLOSE, length, variety=True)), [0])

    def test_the_least_recent_camera_is_next(self):
        activity, length = self.monologue()
        shots = plan(activity, [{A}, {A}, {A, B}], length, variety=True)
        self.assertEqual([s.camera for s in shots if s.reason == "variety"][:4], [1, 2, 1, 2])

    def test_never_inside_a_fix(self):
        activity, length = self.monologue()
        self.assertEqual(cameras(plan(activity, SHARED, length, variety=True, fixes=[(0, length, 0)])), [0])

    def test_it_prefers_to_start_on_a_cut(self):
        activity, length = self.monologue(60)
        shots = plan(activity, SHARED, length, kept=[(0, 26), (29, 60)], variety=True)
        self.assertEqual([(s.camera, s.t_ini) for s in shots][1], (2, 29))


class PropertyTests(unittest.TestCase):
    def spans(self, rng, length, count, least=0.0):
        marks = sorted(round(rng.uniform(-2, length + 2), 3) for _ in range(2 * count))
        return [(a, b) for a, b in zip(marks[::2], marks[1::2]) if b - a > least]

    def test_random_episodes(self):
        rng = random.Random(7)
        for case in range(400):
            length = round(rng.choice((3, 40, 200)) * rng.uniform(.5, 1.5), 3)
            count = rng.randint(1, 5)
            seen = [frozenset(rng.sample((A, B, C), rng.choice((0, 1, 1, 2, 3)))) for _ in range(count)]
            activity = {v: self.spans(rng, length, rng.choice((0, 3, 30))) for v in (A, B, C, "fuera")}
            whole = [(0.0, length)]
            kept = whole if rng.random() < .3 else [
                (max(0.0, a), min(length, b)) for a, b in self.spans(rng, length, rng.choice((1, 5, 60)))
                if min(length, b) > max(0.0, a)]
            available = [whole if rng.random() < .6 else self.spans(rng, length, 2) for _ in seen]
            fixes = [(max(0.0, a), min(length, b), rng.randrange(count))
                     for a, b in self.spans(rng, length, rng.choice((0, 1, 4)), .2) if min(length, b) > max(0.0, a)]
            options = dict(pace=rng.choice(tuple(PACES)), variety=rng.random() < .5, available=available, fixes=fixes)
            with self.subTest(case=case):
                shots = direct(activity, seen, kept, length, **options)
                self.assertEqual(shots, direct(activity, seen, kept, length, **options))
                self.check(shots, seen, kept, length, available, fixes)

    def check(self, shots, seen, kept, length, available, fixes):
        self.assertEqual((shots[0].t_ini, shots[-1].t_fin), (0.0, length))
        for shot, following in zip(shots, shots[1:]):
            self.assertEqual(shot.t_fin, following.t_ini)
            self.assertNotEqual(shot.camera, following.camera)
            self.assertTrue(any(a <= following.t_ini < b for a, b in kept))
        self.assertTrue(all(s.t_fin > s.t_ini for s in shots))
        # Nothing changes between two marks, so the middle of each stretch tells about all of it.
        marks = sorted({x for rows in (shots, kept, fixes, *available) for row in rows for x in row[:2]})
        for a, b in zip(marks, marks[1:]):
            t = (a + b) / 2
            if not any(x <= t < y for x, y in kept):
                continue
            camera = at(shots, t).camera
            forced = [c for x, y, c in fixes if x <= t < y]
            if forced:
                self.assertEqual(camera, forced[0])
                continue
            picture = {c for c, rows in enumerate(available) if any(x <= t < y for x, y in rows)}
            usable = {c for c in picture if seen[c]} or picture
            if usable:
                self.assertIn(camera, usable)


if __name__ == "__main__":
    unittest.main()
