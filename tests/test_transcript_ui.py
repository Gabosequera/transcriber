import unittest

from transcript_ui import TranscriptIndex


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {
                "track_id": "A",
                "t_ini": 0,
                "t_fin": 3,
                "word_ids": ["a", "b"],
                "text": "¿Cuál es?",
            },
            {
                "track_id": "B",
                "t_ini": 1,
                "t_fin": 1.4,
                "word_ids": ["c"],
                "text": "¡Sí!",
            },
            {
                "track_id": "A",
                "t_ini": 4,
                "t_fin": 5,
                "word_ids": [],
                "text": "Sin alinear",
            },
        ]
        words = [
            {"word_id": "a", "text": "Cuál", "t_ini": 0.1, "t_fin": 1.5},
            {"word_id": "b", "text": "es", "t_ini": 1.5, "t_fin": 2.5},
            {"word_id": "c", "text": "Sí", "t_ini": 1, "t_fin": 1.4},
        ]
        self.master = {
            "tracks": {
                "A": {"label": "Ángela", "words": words[:2]},
                "B": {"label": "Mar", "words": words[2:]},
            }
        }
        self.index = TranscriptIndex(self.master, self.rows)

    def test_names_diacritics_and_turns(self):
        self.assertEqual(self.index.matches(" ANGELA "), [0, 2])
        self.assertEqual(self.index.matches("cual    es"), [0])
        self.assertEqual(self.index.matches("¡si"), [1])
        self.assertEqual(self.index.matches(" "), [])

    def test_partial_words_overlaps_and_fallback(self):
        self.assertEqual(self.index.selection((0, 2), (0, 3)), (0.1, 1.5))
        self.assertEqual(self.index.selection((0, 6), (0, 8)), (1.5, 2.5))
        self.assertEqual(self.index.selection((0, 0), (1, 3)), (0.1, 2.5))
        self.assertEqual(self.index.selection((2, 3), (2, 6)), (4, 5))
        self.assertIsNone(self.index.selection((0, 5), (0, 6)))
        self.rows[0]["text"] = "Otras palabras"
        self.assertEqual(self.index.selection((0, 1), (0, 3)), (0, 3))
