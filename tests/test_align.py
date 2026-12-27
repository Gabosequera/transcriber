"""Alineación de palabras sin el modelo: el audio de prueba lleva escrita en cada tramo la letra que suena."""
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

import align

FRAME = align.RATE // 50
UNHEARD = 0.5                                       # voz en la que el modelo no reconoce ninguna letra: cifras, risas


def said(seconds, *speech):
    """(texto, inicio, final) → audio. Un texto None es voz que el modelo no entiende."""
    wav = np.zeros(int(seconds * align.RATE), dtype=np.float32)
    for text, a, b in speech:
        edges = np.linspace(a, b, len(text or "?") + 1)
        for c, start, end in zip(text or "?", edges, edges[1:]):
            wav[int(start * align.RATE):int(end * align.RATE)] = align.LETTERS.index(c) / 100 if text else UNHEARD
    return wav


def heard(_model, sound, _dev):
    """Como el modelo: una letra que no suena es aún menos probable encima de otra que en el silencio, donde vale
    cualquier cosa."""
    level = np.rint(sound[FRAME // 2::FRAME] * 100).astype(int)
    out = np.random.default_rng(2).uniform(-12, -6, (len(level), len(align.LETTERS)))
    out[level > 0] = -14
    out[:, 0] = np.where(level > 0, -1, 0)
    out[np.arange(len(level)), np.where(level < 28, level, 0)] = 0
    out[:, -1] = 0
    return out


def run(wav, *words, emission=heard, device="cpu"):
    words = [{"word": text, "start": a, "end": b} for text, a, b in words]
    with mock.patch.object(align, "_emission", emission):
        out = align._align(wav, words, None, SimpleNamespace(type=device), 120, 1.0, None, None, None)
    assert [w["word"] for w in out] == [w["word"] for w in words]
    return out


class AlignTests(unittest.TestCase):
    def near(self, word, start, end, delta=0.05):
        self.assertAlmostEqual(word["start"], start, delta=delta)
        self.assertAlmostEqual(word["end"], end, delta=delta)

    def test_what_is_searched_in_the_audio(self):
        for word, letters in {" Mañana,": "manana", "¿Qué?": "que", "D'accord.": "d'accord", "48.000": "*", "30%.": "*",
                              "€": "*", "B12": "b*", "мир": "*", "—": "", "...": "", "'": ""}.items():
            self.assertEqual(align._letters(word), letters, word)

    def test_a_word_does_not_stretch_over_the_pause_next_to_it(self):
        # Se oye «ke» y Whisper escribe «que»: las dos primeras letras no están en ningún sitio.
        wav = said(20, ("dijo", 1, 1.4), ("ke", 9, 9.2), ("aguanta", 9.3, 9.9), ("ke", 17, 17.2))
        out = run(wav, ("dijo", 1, 1.4), ("que", 1.4, 9.2), ("aguanta?", 9.3, 16.9), ("que", 16.9, 17.2))
        self.near(out[1], 9, 9.2, 0.2)
        self.near(out[2], 9.3, 9.9)
        self.near(out[3], 17, 17.2, 0.2)
        # Un «eh» que Whisper no escribió, y después la palabra.
        self.near(run(said(12, ("e", 3, 3.14), ("es", 9, 9.2)), ("es", 3, 9.2))[0], 9, 9.2)

    def test_a_drawn_out_word_keeps_both_ends(self):
        # «Faaatal»: mientras se alarga la vocal el modelo no oye ninguna letra, pero la voz sigue.
        wav = said(6, ("fata", 1, 1.3), (None, 1.3, 3.3), ("l", 3.3, 3.4), ("si", 4, 4.3))
        self.near(run(wav, ("Fatal.", 1, 3.4), ("Sí.", 4, 4.3))[0], 1, 3.4)

    def test_whisper_decides_which_of_two_equal_words_it_wrote(self):
        wav = said(9, ("no", 4.2, 4.4), ("no", 5, 5.2), ("no", 5.8, 6))
        for a in (4.2, 5, 5.8):
            self.near(run(wav, ("No.", a + 0.1, a + 0.3))[0], a, a + 0.2)

    def test_a_word_left_on_the_wrong_side_of_a_long_silence(self):
        wav = said(60, ("hola", 1, 1.4), ("bueno", 50, 50.4), ("vamos", 50.5, 50.9))
        out = run(wav, ("hola", 1, 1.4), ("Bueno,", 1.6, 2), ("vamos", 50.5, 50.9))
        self.near(out[1], 50, 50.4, 0.1)

    def test_a_short_word_crosses_a_silence_that_whisper_swallowed(self):
        wav = said(12, ("hola", 1, 1.4), ("el", 9, 9.2), ("coche", 9.3, 9.9))
        self.near(run(wav, ("hola", 1, 1.4), ("el", 1.6, 1.9), ("coche", 1.9, 9.9))[1], 9, 9.2, 0.1)

    def test_numbers_take_the_voice_around_the_time_of_whisper(self):
        wav = said(12, ("son", 1, 1.3), (None, 5, 7), ("euros", 7.1, 7.5), ("si", 9, 9.2))
        out = run(wav, ("son", 1, 1.3), ("48.000", 5.2, 6.5), ("euros.", 7.1, 7.5), ("—", 7.5, 8.9), ("Sí.", 9, 9.2))
        self.near(out[1], 5, 7)
        self.near(out[2], 7.1, 7.5)
        self.near(out[3], 7.5, 7.5)
        self.assertEqual([w["alignment_source"] for w in out],
                         ["mms", "mms_interpolated", "mms", "mms_interpolated", "mms"])

    def test_the_edges_between_batches_keep_the_order(self):
        rng = np.random.default_rng(1)
        truth = [(("la", "casa", "asa", "a")[n % 4], n * 0.35, n * 0.35 + 0.3) for n in range(400)]
        drift = rng.uniform(-0.3, 0.3, 400)
        out = run(said(142, *truth), *((t, max(0, a + d), b + d) for (t, a, b), d in zip(truth, drift)))
        for word, (_, a, b) in zip(out, truth):
            self.near(word, a, b)
        self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(out, out[1:])))

    def test_without_a_path_the_times_of_whisper_stay_in_order(self):
        def broken(*_):
            raise RuntimeError("no hay memoria")

        words = ("uno", 1, 2), ("dos", 1.8, 2.5), ("tres", 2.4, 2.4)
        kept = [(1, 2), (2, 2.5), (2.5, 2.5)]
        out = run(said(5), *words, emission=broken)
        self.assertEqual([(w["start"], w["end"]) for w in out], kept)
        self.assertEqual({w["alignment_source"] for w in out}, {"whisper_fallback"})
        with self.assertRaises(RuntimeError):       # torch_worker repite la pista en la CPU
            run(said(5), *words, emission=broken, device="mps")
        out = run(said(1), ("a" * 300, 0.2, 0.4))   # más letras que fotogramas
        self.assertEqual(out, [{"word": "a" * 300, "start": 0.2, "end": 0.4, "alignment_source": "whisper_unalignable"}])


if __name__ == "__main__":
    unittest.main()
