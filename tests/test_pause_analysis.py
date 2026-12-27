"""Pausas sobre audio sintético: qué cuenta como silencio, qué función cumple y qué se puede quitar."""
import copy
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import pause_analysis as pauses
import premiere_json as cep

RATE = 8000


def say(*rows, track="A"):
    """Palabras de (inicio, fin, texto)."""
    return [{"word_id": f"{track}-w-{i:06d}", "track_id": track, "speaker_id": None, "t_ini": a, "t_fin": b, "text": text}
            for i, (a, b, text) in enumerate(rows, 1)]


def talk(start, texts, track="A", size=0.3, gap=0.05):
    """Una frase seguida que empieza en `start`."""
    return say(*((round(start + i * (size + gap), 3), round(start + i * (size + gap) + size, 3), t)
                 for i, t in enumerate(texts.split())), track=track)


def episode(duration, laughs=(), **tracks):
    for tid, words in tracks.items():
        for i, w in enumerate(sorted(words, key=lambda w: w["t_ini"]), 1):
            w["word_id"] = f"{tid}-w-{i:06d}"
    return {"media": {"duration": duration}, "conversation": {"utterances": []},
            "tracks": {tid: {"track_id": tid, "label": f"Micro {tid}", "words": words,
                             "laughter": [{"t_ini": a, "t_fin": b} for a, b in laughs] if tid == "A" else []}
                       for tid, words in tracks.items()}}


def noise(rng, seconds, level):
    return rng.normal(0, level, round(seconds * RATE))


class Studio(unittest.TestCase):
    """Un micro suena cuando hablan sus palabras. `extra` añade lo que la transcripción no dice."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.rng = np.random.default_rng(3)

    def record(self, master, extra=(), floor=0.0005, voiced=True):
        """`extra` son (micro, inicio, fin, amplitud). `floor`, un nivel o {micro: muestras}."""
        paths, length = {}, round(master["media"]["duration"] * RATE)
        for tid, track in master["tracks"].items():
            base = floor.get(tid, 0.0005) if isinstance(floor, dict) else floor
            audio = np.array(base[:length]) if np.ndim(base) else self.rng.normal(0, base, length)
            heard = [(tid, w["t_ini"], w.get("sounds_until", w["t_fin"]), 0.2) for w in track["words"]] if voiced else []
            for mic, a, b, level in [*heard, *extra]:
                if mic == tid:
                    i, j = round(a * RATE), min(length, round(b * RATE))
                    audio[i:j] += self.rng.uniform(-level, level, j - i)
            folder = self.root / "editorial" / "tracks" / tid
            folder.mkdir(parents=True, exist_ok=True)
            paths[tid] = folder / "audio.flac"
            sf.write(paths[tid], audio, RATE)
        return paths

    def measure(self, master, extra=(), floor=0.0005, voiced=True, **options):
        return pauses.measure(master, self.record(master, extra, floor, voiced), **options)

    def one(self, master, *args, after, **options):
        found = [p for p in self.measure(master, *args, **options)["pauses"] if p["after"] == after]
        self.assertEqual(len(found), 1, found)
        return found[0]


class SilenceTests(Studio):
    def setUp(self):
        super().setUp()
        self.master = episode(20.0, A=talk(2, "vamos a ver primero") + talk(6.4, "esto que tengo aquí."))

    def test_clean_silence_is_measured_and_every_cut_stays_inside(self):
        analysis = self.measure(self.master)
        self.assertEqual([(p["after"], p["before"]) for p in analysis["pauses"]], [(0, 1), (4, 5), (8, 9)])
        p = analysis["pauses"][1]
        self.assertTrue(3.35 <= p["t_ini"] < 3.42 and 6.33 < p["t_fin"] <= 6.4, p)
        self.assertEqual((p["kind"], p["suggest"], pauses.key(p)), ("dead", "remove", "p4-5"))
        for action in ("remove", "tighten"):
            a, b = pauses.resolve(p, action)
            self.assertTrue(p["t_ini"] + 0.15 < a < b < p["t_fin"] - 0.1)
        left = {k: p["seconds"] - (b - a) for k, (a, b) in p["cut"].items()}
        self.assertLess(left["remove"], left["tighten"])
        self.assertIsNone(pauses.resolve(p, "keep"))
        json.dumps(analysis)

    def test_start_and_end_of_the_episode_are_pauses_too(self):
        first, _, last = self.measure(self.master)["pauses"]
        self.assertEqual((first["t_ini"], last["t_fin"]), (0.0, 20.0))
        self.assertEqual((first["kind"], last["kind"]), ("dead", "dead"))
        self.assertEqual(pauses.resolve(first, "remove")[0], 0.0)
        self.assertLess(pauses.resolve(first, "remove")[1], 2.0)
        self.assertEqual(pauses.resolve(last, "remove")[1], 20.0)
        self.assertIsNone(first["context"]["previous_voice"])
        self.assertIsNone(last["context"]["next_voice"])

    def test_a_15_ms_knock_limits_the_cut(self):
        found = [p for p in self.measure(self.master, [("A", 4.9, 4.915, 0.03)])["pauses"] if p["after"] == 4]
        self.assertEqual([pauses.key(p) for p in found], ["p4-5", "p4-5-2"])
        self.assertTrue(found[0]["t_fin"] <= 4.9 and found[1]["t_ini"] >= 4.915)
        self.assertIn("golpe", found[0]["why"])

    def test_untranscribed_reaction_on_another_mic_protects_what_is_around(self):
        self.master["tracks"]["B"] = {"words": [], "label": "Micro B"}
        found = [p for p in self.measure(self.master, [("B", 4.6, 5.3, 0.01)])["pauses"] if p["after"] == 4]
        self.assertEqual([(p["kind"], p["suggest"]) for p in found], [("protected", "keep")] * 2)
        self.assertTrue(all(p["t_fin"] <= 4.6 or p["t_ini"] >= 5.3 for p in found))
        self.assertTrue(all(p["context"]["unknown"] > 0.5 for p in found))

    def test_a_soft_sustained_voice_is_heard_even_without_peaks(self):
        found = [p for p in self.measure(self.master, [("A", 4.3, 5.5, 0.0032)])["pauses"] if p["after"] == 4]
        self.assertTrue(all(p["t_fin"] <= 4.32 or p["t_ini"] >= 5.48 for p in found), found)

    def test_the_tail_of_the_voice_and_the_breath_belong_to_the_words(self):
        self.master["tracks"]["A"]["words"][3]["sounds_until"] = 3.9
        p = self.one(self.master, [("A", 5.9, 6.3, 0.01)], after=4)
        self.assertGreaterEqual(p["t_ini"], 3.9)
        self.assertLessEqual(p["t_fin"], 5.9)
        self.assertEqual((p["context"]["left"], p["context"]["right"]), ("voice", "voice"))

    def test_a_stretched_word_does_not_hide_a_pause(self):
        self.master["tracks"]["A"]["words"][3].update(t_fin=6.3, sounds_until=3.4)
        p = self.one(self.master, after=4)
        self.assertAlmostEqual(p["t_ini"], 3.05 + cep.MAX_WORD_SECONDS, delta=0.02)
        self.assertTrue(6.33 < p["t_fin"] <= 6.4, p)

    def test_a_long_word_that_really_sounds_is_respected(self):
        self.master["tracks"]["A"]["words"][3].update(t_fin=5.2)
        self.assertGreaterEqual(self.one(self.master, after=4)["t_ini"], 5.2)

    def test_constant_hum_is_background_and_not_activity(self):
        t = np.arange(20 * RATE) / RATE
        hum = 0.02 * np.sin(2 * np.pi * 50 * t) + self.rng.normal(0, 0.0005, len(t))
        p = self.one(self.master, floor={"A": hum}, after=4)
        self.assertGreater(p["seconds"], 2.8)
        self.assertGreater(p["sound"]["A"]["floor_dbfs"], -40)

    def test_a_floor_that_changes_does_not_hide_pauses_nor_sounds(self):
        words = [w for t in range(2, 116, 6) for w in talk(t, "una frase que termina.")]
        master = episode(120.0, A=words)
        floor = np.concatenate([noise(self.rng, 60, 0.0003), noise(self.rng, 60, 0.003)])
        found = self.measure(master, [("A", 40.5, 40.52, 0.02)], floor={"A": floor})["pauses"]
        inner = [p for p in found if 0 < p["after"] < len(words)]
        self.assertGreater(sum(p["seconds"] for p in inner), 18 * 4.4 * 0.95)
        self.assertFalse([p for p in found if p["t_ini"] < 40.51 < p["t_fin"]])
        self.assertLess(max(p["sound"]["A"]["floor_dbfs"] for p in found if p["t_fin"] < 59), -60)

    def test_a_mic_that_is_digitally_mute_at_times(self):
        """Apagarse o volver con su ruido de fondo no es un sonido. Lo que suene mientras está apagado, sí."""
        words = [w for t in range(2, 88, 6) for w in talk(t, "una frase que termina.", "B")]
        floor = noise(self.rng, 90, 0.0008)
        floor[30 * RATE:round(60.5 * RATE)] = 0
        master = episode(90.0, A=[], B=words)
        found = self.measure(master, [("A", 42, 42.4, 0.01)], floor={"A": floor})["pauses"]
        self.assertFalse([p for p in found if p["t_ini"] < 42.3 and p["t_fin"] > 42.1])
        for t in (30, 60.5):
            self.assertTrue([p for p in found if p["t_ini"] < t - 0.9 and p["t_fin"] > t + 0.9], found)
        self.assertEqual({p["sound"]["A"]["peak_dbfs"] for p in found if 31 < p["t_ini"] and p["t_fin"] < 60}, {pauses.MUTE})

    def test_long_music_is_not_background(self):
        words = [w for t in (*range(40, 100, 5), 160) for w in talk(t, "una frase que termina.")]
        t = np.arange(60 * RATE) / RATE
        for beat in (1, 0.15 + 0.85 * (np.sin(2 * np.pi * 2 * t) > 0)):
            floor = noise(self.rng, 170, 0.0005)
            floor[100 * RATE:160 * RATE] += 0.06 * np.sin(2 * np.pi * 220 * t) * beat
            found = self.measure(episode(170.0, A=words), floor={"A": floor})["pauses"]
            self.assertFalse([p for p in found if p["t_ini"] < 159 and p["t_fin"] > 101])

    def test_two_voices_at_once_leave_no_pause(self):
        master = episode(12.0, A=say((1, 1.4, "Uno"), (1.5, 6.0, "largo.")), B=talk(3, "yo digo otra cosa mientras tanto", "B"))
        self.assertNotIn(2, [p["after"] for p in self.measure(master)["pauses"]])


class MeaningTests(Studio):
    """La misma pausa vale distinto según quién habla y qué se acaba de decir."""

    def ask(self, first, second, wait=2.0, laughs=(), **options):
        a, b = talk(1, first), None
        start = round(a[-1]["t_fin"] + wait, 3)
        b = talk(start, second, "B")
        master = episode(start + 8, laughs=[(start + x, start + y) for x, y in laughs], A=a, B=b)
        return self.one(master, after=len(a), **options)

    def test_question_with_weight_and_its_limits(self):
        question = "¿Qué fue lo más difícil?"
        p = self.ask(question, "Pues mira yo creo que todo aquello.")
        self.assertEqual((p["kind"], p["suggest"], p["context"]["question_words"]), ("protected", "keep", 5))
        self.assertIn("pregunta", p["why"])
        p = self.ask(question, "Pues mira yo creo que todo aquello.", wait=7.0)
        self.assertEqual((p["kind"], p["suggest"]), ("doubtful", "tighten"))
        p = self.ask("Todo eso pasó ayer, ¿no?", "Pues mira yo creo que todo aquello.")
        self.assertEqual((p["kind"], p["context"]["question_words"]), ("doubtful", 1))

    def test_laughs_and_short_moved_replies(self):
        plain = "Y eso fue lo que pasó."
        self.assertEqual(self.ask(plain, "Pues mira yo creo que todo aquello.")["kind"], "dead")
        p = self.ask(plain, "Pues mira yo creo que todo aquello.", laughs=[(0.1, 1.0)])
        self.assertEqual((p["kind"], p["context"]["before_laugh"]), ("protected", True))
        p = self.ask(plain, "Pues mira yo creo que todo aquello.", wait=3.2, laughs=[(-3.0, -2.2)])
        self.assertEqual((p["kind"], p["context"]["after_laugh"]), ("protected", True))
        self.assertGreaterEqual(p["t_ini"], round(1 + 6 * 0.35 - 0.05 + 3.2 - 2.2 + pauses.LAUGH_PAD, 3) - 0.01)
        self.assertEqual(self.ask(plain, "¡No me digas!")["kind"], "protected")
        self.assertEqual(self.ask(plain, "Claro.")["kind"], "doubtful")

    def test_voices_and_rhythm_are_part_of_the_context(self):
        p = self.ask("Y eso fue lo que", "Pues mira yo creo que todo aquello.")
        self.assertEqual((p["kind"], p["context"]["same_voice"]), ("doubtful", False))
        self.assertEqual((p["context"]["previous_voice"], p["context"]["next_voice"]), ("A", "B"))
        words = lambda gap: [w for i in range(12) for w in talk(1 + i * (1 + gap), "una frase así.")]
        pause = {}
        for gap in (0.3, 0.8):
            rows = words(gap)
            rest = talk(rows[-1]["t_fin"] + 1.8, "y otra más.")
            pause[gap] = self.one(episode(rest[-1]["t_fin"] + 1, A=rows + rest), after=len(rows))
        self.assertGreater(pause[0.8]["context"]["typical_gap"], pause[0.3]["context"]["typical_gap"] + 0.4)
        self.assertEqual((pause[0.3]["kind"], pause[0.8]["kind"]), ("dead", "doubtful"))
        kept = [p["seconds"] - np.diff(pauses.resolve(p, "tighten"))[0] for p in pause.values()]
        self.assertGreater(kept[1], kept[0] + 0.2)

    def test_the_file_holds_no_conversation(self):
        master = episode(20.0, A=talk(2, "secreto inconfesable del invitado") + talk(7, "palabras muy privadas."))
        text = json.dumps(self.measure(master), ensure_ascii=False)
        for word in ("secreto", "inconfesable", "invitado", "privadas"):
            self.assertNotIn(word, text)


class PaceTests(Studio):
    def setUp(self):
        super().setUp()
        start, words = 1.0, []
        for gap in (0.3, 0.8, 1.0, 1.3, 1.6, 2.1, 2.8, 4.0, 0.3, 0.3):
            words += talk(round(start, 3), "una cosa y otra")
            start = words[-1]["t_fin"] + gap
        self.master = episode(round(start + 3, 3), A=words)
        self.analysis = self.measure(self.master)

    def test_retime_equals_measuring_again_and_keeps_the_ids(self):
        paths = {"A": self.root / "editorial/tracks/A/audio.flac"}
        ids = {pauses.key(p): p["id"] for p in self.analysis["pauses"]}
        counts = {}
        for pace in pauses.PACES:
            again = pauses.retime(self.analysis, pace)
            fresh = pauses.measure(self.master, paths, pace=pace)
            again["measured_at"] = fresh["measured_at"]
            self.assertEqual(again, fresh)
            self.assertEqual(pauses.retime(pauses.retime(again, "calm"), pace), again)
            for p in again["pauses"]:
                self.assertEqual(ids.get(pauses.key(p), p["id"]), p["id"])
            counts[pace] = len(again["pauses"])
        self.assertLess(counts["calm"], counts["balanced"])
        self.assertLess(counts["balanced"], counts["lively"])
        with self.assertRaisesRegex(ValueError, "Ritmo"):
            pauses.retime(self.analysis, "rápido")

    def test_livelier_rhythms_gain_more_and_leave_less(self):
        gain = self.analysis["stats"]["gain"]
        self.assertTrue(0 < gain["calm"] < gain["balanced"] < gain["lively"])
        kept = [np.diff(pauses.resolve(next(p for p in pauses.retime(self.analysis, pace)["pauses"] if p["after"] == 32),
                                       "tighten"))[0] for pace in ("calm", "balanced", "lively")]
        self.assertEqual(kept, sorted(kept))
        for pace in pauses.PACES:
            again = pauses.retime(self.analysis, pace)
            total = sum(b - a for p in again["pauses"] if (cut := pauses.resolve(p, p["suggest"])) for a, b in [cut])
            self.assertAlmostEqual(total, gain[pace], places=2)
            self.assertEqual(sum(again["stats"][k] for k in ("dead", "doubtful", "protected")), len(again["pauses"]))


class DecisionTests(Studio):
    def setUp(self):
        super().setUp()
        words = (talk(1, "vamos a ver primero") + talk(6, "esto que tengo aquí.") + talk(8.9, "y luego seguimos con más cosas.")
                 + talk(12.1, "la última frase."))
        self.analysis = self.measure(episode(20.0, A=words))
        self.by_kind = {}
        for p in self.analysis["pauses"]:
            self.by_kind.setdefault(p["kind"], p)

    def test_without_answers_only_dead_air_goes(self):
        self.assertEqual(set(self.by_kind), {"dead", "doubtful", "protected"})
        for answers in (None, []):
            result = pauses.decide(self.analysis, answers)
            self.assertEqual(list(result), [p["id"] for p in self.analysis["pauses"]])
            for p in self.analysis["pauses"]:
                self.assertEqual(result[p["id"]], {"action": p["suggest"] if p["kind"] == "dead" else "keep",
                                                   "reason": p["why"], "by": "app"})

    def test_a_kept_pause_is_read_with_what_keeps_it(self):
        # Sin respuesta se conserva y se lee «Se queda · motivo». Lo que pesa es lo que la salva, no lo que dura.
        master = episode(20.0, laughs=[(3.5, 4.0)], A=talk(2, "vamos a ver primero") + talk(9.4, "esto que tengo aquí."),
                         B=talk(16, "pues sí."))
        analysis = self.measure(master, [("B", 14.6, 15.3, 0.01)], pace="lively")
        doubtful = [p for p in analysis["pauses"] if p["kind"] == "doubtful" and "es mucho" in p["why"]]
        result = pauses.decide(analysis, [])
        for start in ("Sigue a una risa", "Hay al lado un sonido sin transcribir"):
            said = [result[p["id"]] for p in doubtful if p["why"].startswith(start)]
            self.assertTrue(said, [p["why"] for p in analysis["pauses"]])
            for row in said:
                self.assertEqual(row["action"], "keep")
                self.assertRegex(row["reason"], rf"^{start}, aunque \d+,\d s es mucho para este ritmo\.$")

    def test_answers_are_validated_and_warned(self):
        dead, doubtful, protected = (self.by_kind[k]["id"] for k in ("dead", "doubtful", "protected"))
        notes = []
        result = pauses.decide(self.analysis, [
            {"id": dead, "action": "keep", "reason": "Crea expectación."}, {"id": dead, "action": "remove", "reason": "No."},
            {"id": doubtful, "action": "tighten", "reason": " "}, {"id": "P999", "action": "remove", "reason": ""},
            {"id": protected, "action": "remove", "reason": "Sobra."}, {"action": "keep"}, "P001",
        ], log=notes.append)
        self.assertEqual(result[dead], {"action": "keep", "reason": "Crea expectación.", "by": "ai"})
        self.assertEqual(result[doubtful], {"action": "tighten", "reason": self.by_kind["doubtful"]["why"], "by": "ai"})
        self.assertIn(result[protected]["action"], ("tighten", "keep"))
        self.assertNotIn("P999", result)
        self.assertGreaterEqual(len(notes), 5)
        bad = pauses.decide(self.analysis, [{"id": dead, "action": "borrar", "reason": ""}], log=notes.append)
        self.assertEqual(bad[dead]["by"], "app")

    def test_a_pause_without_room_says_why_it_stays_and_not_why_the_ai_would_cut_it(self):
        for kind, reason in (("protected", self.by_kind["protected"]["why"]),
                             ("doubtful", "Ya dura casi lo mismo que quedaría al acortarla.")):
            for action in ("tighten", "remove"):
                with self.subTest(kind=kind, action=action):
                    p, notes = {**self.by_kind[kind], "cut": {"tighten": None, "remove": None}}, []
                    said = [{"id": p["id"], "action": action, "reason": "Sobra aire aquí."}]
                    result = pauses.decide({**self.analysis, "pauses": [p]}, said, log=notes.append)
                    self.assertEqual(result[p["id"]], {"action": "keep", "reason": reason, "by": "ai"})
                    self.assertIn("Se conserva", notes[-1])

    def test_a_tampered_cut_never_leaves_the_silence(self):
        p = copy.deepcopy(self.by_kind["dead"])
        p["cut"]["remove"] = [p["t_ini"] - 1, p["t_fin"]]
        self.assertIsNone(pauses.resolve(p, "remove"))
        self.assertIsNone(pauses.resolve(p, "otra"))


class FileTests(Studio):
    def setUp(self):
        super().setUp()
        self.master = episode(20.0, laughs=[(12, 13)], A=talk(2, "vamos a ver primero") + talk(6.4, "esto que tengo aquí."))
        self.audio = self.record(self.master)
        self.analysis = pauses.measure(self.master, self.audio)
        self.path = self.root / "editorial" / "views" / "pauses.json"
        pauses.save(self.path, self.analysis)

    def test_reused_until_words_laughs_or_audio_change(self):
        self.assertEqual(pauses.load(self.path, self.master), self.analysis)
        renamed = copy.deepcopy(self.master)
        renamed["tracks"]["A"]["label"] = "Otro nombre"
        self.assertEqual(pauses.load(self.path, renamed), self.analysis)
        for change in (lambda t: t["words"][0].update(t_fin=2.2), lambda t: t["words"][0].update(text="oye"),
                       lambda t: t["words"].pop(), lambda t: t["laughter"].clear()):
            other = copy.deepcopy(self.master)
            change(other["tracks"]["A"])
            self.assertIsNone(pauses.load(self.path, other))
        sf.write(self.audio["A"], np.zeros(20 * RATE), RATE)
        self.assertIsNone(pauses.load(self.path, self.master))
        self.audio["A"].unlink()
        self.assertIsNone(pauses.load(self.path, self.master))

    def test_a_copied_project_reuses_it_and_broken_files_do_not_stop_anything(self):
        copied = self.root / "copia"
        shutil.copytree(self.root / "editorial", copied)
        self.audio["A"].unlink()
        self.assertEqual(pauses.load(copied / "views" / "pauses.json", self.master), self.analysis)
        self.assertIsNone(pauses.load(self.root / "no.json", self.master))
        for text in ("{", "[]", '{"schema": "editorial-pauses/1"}'):
            self.path.write_text(text)
            self.assertIsNone(pauses.load(self.path, self.master))

    def test_cancel_progress_and_missing_audio(self):
        cancel, seen = threading.Event(), []
        pauses.measure(self.master, self.audio, progress=seen.append, cancel=cancel)
        self.assertEqual((seen, seen[-1]), (sorted(seen), 1.0))
        cancel.set()
        with self.assertRaises(InterruptedError):
            pauses.measure(self.master, self.audio, cancel=cancel)
        with self.assertRaisesRegex(ValueError, "Falta el audio"):
            pauses.measure(self.master, {})
        self.audio["A"].write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "No se puede leer"):
            pauses.measure(self.master, self.audio)


class SafetyTests(Studio):
    def test_no_cut_ever_touches_words_laughs_or_sounds(self):
        rng = np.random.default_rng(2024)
        cuts = 0
        for _ in range(12):
            duration, tracks, extra = 180.0, {"A": [], "B": []}, []
            t = rng.uniform(0, 4)
            while t < duration - 12:
                tid = str(rng.choice(["A", "B"]))
                said = " ".join(rng.choice(["una", "cosa", "fin.", "¿qué?", "¡va!"], rng.integers(1, 9)))
                phrase = talk(round(t, 3), said, tid, size=round(rng.uniform(0.12, 0.4), 3), gap=round(rng.uniform(0, 0.15), 3))
                end = phrase[-1]["t_fin"]
                if rng.random() < 0.3:  # Cola de voz que sigue tras la última palabra.
                    extra.append((tid, end, end + rng.uniform(0.1, 0.8), 0.02))
                if rng.random() < 0.1:  # Palabra estirada por el alineador.
                    phrase[-1].update(sounds_until=end, t_fin=round(end + rng.uniform(2, 9), 3))
                tracks[tid] += phrase
                t = max(t + 0.2, end + rng.choice([rng.uniform(-0.8, 0.4), rng.uniform(0.4, 6)]))
            for _ in range(25):  # Golpes, respiraciones y voces que nadie anotó.
                a, length = rng.uniform(0, duration - 2), rng.choice([0.004, 0.015, 0.3, 1.2])
                extra.append((str(rng.choice(["A", "B"])), a, a + length, rng.uniform(0.02, 0.2)))
            laughs = [(a, a + rng.uniform(0.3, 2)) for a in rng.uniform(0, duration - 3, 6)]
            master = episode(duration, laughs=laughs, **tracks)
            floor = {tid: noise(rng, duration, 0.0004) for tid in "AB"}
            floor["A"][30 * RATE:50 * RATE] = 0
            floor["B"][80 * RATE:] *= 5
            analysis = self.measure(master, extra, floor)
            heard = [(w["t_ini"], w.get("sounds_until", w["t_fin"])) for w in cep.words(master)]
            busy = np.array([*heard, *laughs, *((a, b) for _, a, b, _ in extra)])
            for pace in pauses.PACES:
                again = pauses.retime(analysis, pace)
                keys = [pauses.key(p) for p in again["pauses"]]
                self.assertEqual(len(keys), len(set(keys)))
                answers = [{"id": p["id"], "action": str(rng.choice(pauses.ACTIONS)), "reason": "x"}
                           for p in again["pauses"]]
                for choice in (None, answers):
                    decided = pauses.decide(again, choice)
                    for p in again["pauses"]:
                        for action in {decided[p["id"]]["action"], "remove", "tighten"}:
                            cut = pauses.resolve(p, action)
                            if cut:
                                cuts += 1
                                touched = busy[(busy[:, 0] < cut[1]) & (busy[:, 1] > cut[0])]
                                self.assertFalse(len(touched), (p, action, touched))
        self.assertGreater(cuts, 1000)


if __name__ == "__main__":
    unittest.main()
