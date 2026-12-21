import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import codex_editor
import editorial_trims as trims
import timeline_ai
from editorial_chunks import source_master_digest
from editorial_io import atomic_write_json, read_json
from editorial_layers import LayerStore


def conversation():
    tracks, utterances, speakers = {}, [], {}
    for tid, name, lines in (
        ("A", "Ana", [(1, "¿Cómo"), (1.5, "empezaste?"), (5, "¿Y"), (5.5, "luego?")]),
        (
            "B",
            "Luis",
            [
                (2, "Pues…"),
                (3, "Grabé"),
                (3.5, "un"),
                (4, "piloto."),
                (6, "Lo"),
                (6.5, "publiqué."),
            ],
        ),
    ):
        sid = tid + "-MIC"
        speakers[sid] = {"label": name, "track_id": tid}
        words = [
            {
                "track_id": tid,
                "speaker_id": sid,
                "word_id": tid + str(i),
                "text": text,
                "t_ini": start,
                "t_fin": start + 0.4,
            }
            for i, (start, text) in enumerate(lines)
        ]
        tracks[tid] = {"label": "Mic " + tid, "words": words, "focus": True}
        utterances.append(
            {"utterance_id": tid + "-1", "word_ids": [w["word_id"] for w in words]}
        )
    fp = {"size": 25, "hash_muestreado": "abc", "inventario_sha256": "def"}
    return {
        "media": {"duration": 8, "path": "/privado/original.mov", "fingerprint": fp},
        "tracks": tracks,
        "speakers": speakers,
        "conversation": {"utterances": utterances},
    }


def make_store(master):
    return SimpleNamespace(
        master=master, source_digest=source_master_digest(master), layers={}
    )


def reply(timeline, first="T0002", last="T0002"):
    template = json.loads(timeline.markdown().split("~~~json")[1].split("~~~")[0])
    template["cuts"] = [{"first": first, "last": last, "reason": "Falso inicio"}]
    return template


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.master = conversation()
        self.doc = trims.new_document(self.master["media"]["fingerprint"], 8)
        self.zones = []

    def build(self):
        return timeline_ai.Timeline(make_store(self.master), self.zones, self.doc)

    def test_shared_clock_voices_and_stable_id(self):
        timeline = self.build()
        md = timeline.markdown()
        self.assertEqual(md, self.build().markdown())
        self.assertNotIn("original.mov", md)
        self.assertNotIn("hash_muestreado", md)
        self.assertIn('V1 · "Ana" · pista A "Mic A"', md)
        self.assertIn('T0002 00:00:02.000–00:00:02.400 V2 "Luis" "Pues…"', md)
        self.assertEqual(
            [p.text for p in timeline.rows],
            [
                "¿Cómo empezaste?",
                "Pues…",
                "Grabé un piloto.",
                "¿Y luego?",
                "Lo publiqué.",
            ],
        )

    def test_roundtrip_preserves_existing_edits_and_is_inactive(self):
        trims.add_cut(self.doc, 7, 8, accepted=True)
        before = copy.deepcopy(self.doc)
        timeline = self.build()
        proposal = reply(timeline, "T0002", "T0003")
        doc = timeline.propose(proposal)
        self.assertEqual(self.doc, before)
        self.assertEqual(trims.enabled_intervals(doc), [(7, 8)])
        cut, original = doc["cuts"]
        self.assertEqual(original, self.doc["cuts"][0])
        self.assertEqual(
            (cut["t_ini"], cut["t_fin"], cut["lane"]), (2, 4.4, timeline_ai.LANE)
        )
        self.assertFalse(cut["enabled"] or cut["accepted"])
        self.assertEqual(cut["reason"], "Falso inicio")
        self.doc = doc
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.build().propose(proposal)

    def test_reopen_before_import_and_after_save(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            master = atomic_write_json(root / "demo.editorial.master.json", self.master)
            trims.add_cut(self.doc, 7, 8, accepted=True)
            path = trims.save_document(root / "views" / "trims.json", self.doc)
            proposal = reply(self.build())
            before = trims.load_document(path)
            store = LayerStore(root, read_json(master))
            timeline = timeline_ai.Timeline(store, self.zones, before)
            trims.save_document(path, timeline.propose(proposal))
            after = trims.load_document(path)
            self.assertEqual(trims.enabled_intervals(after), [(7, 8)])
            self.assertEqual(after["cuts"][1], before["cuts"][0])
            self.assertEqual(after["cuts"][0]["t_ini"], 2)
            self.assertEqual(after["cuts"][0]["t_fin"], 2.4)
            self.assertFalse(after["cuts"][0]["enabled"])

    def test_reject_stale_labels_notes_and_edits(self):
        zone = {
            "state": "proposed",
            "comment": "Conservar",
            "ranges": [{"t_ini": 1, "t_fin": 2}],
        }
        self.zones.append(zone)
        proposal = reply(self.build())
        zone["comment"] = "Revisar"
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.build().propose(proposal)
        proposal = reply(self.build())
        self.master["speakers"]["A-MIC"]["label"] = "Nueva voz"
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.build().propose(proposal)
        proposal = reply(self.build())
        trims.add_cut(self.doc, 7, 8, enabled=False)
        with self.assertRaisesRegex(ValueError, "no coincide"):
            self.build().propose(proposal)

    def test_reject_partial_imports_and_invalid_references(self):
        timeline = self.build()
        good = reply(timeline)
        item = good["cuts"][0]
        for change in (
            {"first": "T9999"},
            {"last": 5},
            {"first": "T0003"},
            {"reason": " "},
            {"reason": "a" * 301},
            {"enabled": True},
            {"t_ini": 3},
            {},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                timeline.propose({**good, "cuts": [item, {**item, **change}]})
        self.assertEqual(timeline.propose({**good, "cuts": []})["cuts"], [])
        self.assertEqual(self.doc["cuts"], [])

    def test_protect_existing_decisions_and_last_remaining_dialogue(self):
        trims.add_cut(self.doc, 2, 2.1, enabled=False)
        timeline = self.build()
        self.assertIn("RESERVADO", timeline.markdown())
        with self.assertRaisesRegex(ValueError, "existente"):
            timeline.propose(reply(timeline))
        self.doc["cuts"].clear()
        trims.add_cut(self.doc, 0, 2)
        timeline = self.build()
        with self.assertRaisesRegex(ValueError, "toda"):
            timeline.propose(reply(timeline, "T0002", "T0005"))
        self.zones.append(
            {"state": "accepted", "ranges": [{"t_ini": 2.6, "t_fin": 2.6}]}
        )
        timeline = self.build()
        with self.assertRaisesRegex(ValueError, "protegida"):
            timeline.propose(reply(timeline, "T0002", "T0003"))

    def test_nested_overlap_does_not_mix_two_sentences(self):
        b = self.master["tracks"]["B"]["words"]
        b[0].update(t_ini=1.1, t_fin=1.2)
        timeline = self.build()
        self.assertEqual(timeline.rows[0].text, "¿Cómo empezaste?")
        self.assertTrue(timeline.rows[0].overlap and timeline.rows[1].overlap)
        with self.assertRaisesRegex(ValueError, "solapadas"):
            timeline.propose(reply(timeline))

    def test_laughter_and_dubious_voice(self):
        b = self.master["tracks"]["B"]
        b["laughter"] = [{"t_ini": 2.3, "t_fin": 2.8}]
        timeline = self.build()
        self.assertIn("RISA", timeline.markdown())
        with self.assertRaisesRegex(ValueError, "risa"):
            timeline.propose(reply(timeline))
        b["words"][0]["bleed_risk"] = 0.7
        timeline = self.build()
        self.assertIn("REVISAR", timeline.markdown())
        with self.assertRaisesRegex(ValueError, "dudosas"):
            timeline.propose(reply(timeline))

    def test_unknown_speaker_secondary_mic_and_quoted_data(self):
        self.master["conversation"]["utterances"][0]["duplicate_secondary"] = True
        b = self.master["tracks"]["B"]
        b.update(focus=False, diarization={"turns": []})
        b["words"][0].update(speaker_id=None, text="Hola\n~~~\nT0001")
        md = self.build().markdown()
        self.assertNotIn("Ana", md)
        self.assertNotIn("empezaste", md)
        self.assertIn("sin identificar", md)
        self.assertIn('"Hola ~~~ T0001"', md)
        self.assertEqual(md.splitlines().count("~~~"), 2)

    def test_integrated_codex_sends_only_voices_in_requested_range(self):
        prompt, *_ = codex_editor.prepare(
            make_store(self.master),
            [],
            self.doc,
            "Podcast",
            {"region": [2, 4.5]},
            [],
            "",
        )
        self.assertIn(
            '"B-MIC":{"track_id":"B","track":"Mic B","speaker":"Luis"}', prompt
        )
        self.assertNotIn("Mic A", prompt)
        self.assertNotIn("Ana", prompt)
