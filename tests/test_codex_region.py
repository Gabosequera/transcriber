import unittest
from types import SimpleNamespace
from unittest.mock import patch

import codex_editor as edit
import editorial_trims as trims


class RegionTests(unittest.TestCase):
    def setUp(self):
        fp = {"size": 12, "hash_muestreado": "h", "inventario_sha256": "i"}
        self.words = [
            dict(
                t_ini=i,
                t_fin=i + 0.4,
                word_id=str(i),
                speaker_id="A",
                text=f"palabra{i}",
            )
            for i in range(1, 11)
        ]
        master = dict(
            media=dict(path="source.wav", duration=12, fingerprint=fp),
            conversation={"utterances": []},
            tracks={"A": {"words": self.words}},
        )
        self.store = SimpleNamespace(master=master, layers={})
        self.doc = trims.new_document(fp, 12)
        self.opts = {"region": [3, 8], "target_seconds": 3, "editorial_pass": "Ritmo"}

    def apply(self, first, last):
        return edit.plan(
            self.store,
            self.doc,
            "Podcast",
            self.opts,
            self.words,
            [],
            {},
            {"items": [dict(first=first, last=last, title="Pausa", reason="Ritmo")]},
        )

    def test_scope_in_both_model_calls_and_original_indices(self):
        draft = dict(
            summary="test",
            items=[dict(first=4, last=4, title="Quitar", reason="Ritmo")],
        )
        with patch(
            "codex_editor.codex_local.ask",
            side_effect=[draft, dict(approved=True, note="")],
        ) as ask:
            doc, _, _ = edit.interpret(
                self.store,
                [],
                self.doc,
                "Podcast",
                self.opts,
                [],
                "",
                None,
                None,
                None,
                None,
                lambda _: None,
            )
        prompt, audit = [call.args[1] for call in ask.call_args_list]
        self.assertIn("4:palabra4", prompt)
        self.assertNotIn("palabra4", audit)
        for text in (prompt, audit):
            self.assertIn("palabra5", text)
            self.assertNotIn("palabra2", text)
            self.assertNotIn("palabra9", text)
        self.assertEqual(doc["cuts"][0]["t_ini"], 4)
        self.assertEqual(self.doc["cuts"], [])

    def test_outside_crossing_rejected_and_different_pass_remain(self):
        for a, b, name, enabled in [
            (1, 1.4, "Ritmo", True),
            (2, 3.1, "Ritmo", True),
            (4, 4.4, "Ritmo", False),
            (5, 5.4, "Muletillas", True),
            (6, 6.4, "Ritmo", True),
        ]:
            cut = trims.add_cut(self.doc, a, b, origin="ai", enabled=enabled)
            cut.update(codex=True, editorial_pass=name)
        doc = self.apply(7, 7)
        self.assertEqual([c["t_ini"] for c in doc["cuts"]], [1, 2, 4, 5, 7])
        for i in [2, 4, 5, 8]:
            with self.assertRaises(ValueError):
                self.apply(i, i)

    def test_expanded_overlap_and_protected_zone_cannot_be_removed(self):
        self.words[1]["t_fin"] = 3.2
        with self.assertRaises(ValueError):
            self.apply(3, 4)
        zones = [dict(state="accepted", ranges=[dict(t_ini=4, t_fin=5)])]
        with self.assertRaises(ValueError):
            edit.plan(
                self.store,
                self.doc,
                "Podcast",
                self.opts,
                self.words,
                zones,
                {},
                {"items": [dict(first=4, last=4, title="Pausa", reason="No")]},
            )

    def test_pause_keeps_both_words_and_rejects_overlap(self):
        self.opts["editorial_pass"] = "Silencios"
        cut = self.apply(3, 4)["cuts"][0]
        self.assertEqual((cut["t_ini"], cut["t_fin"]), (3.56, 3.88))
        self.words[1]["t_fin"] = 3.7
        with self.assertRaises(ValueError):
            self.apply(3, 4)
