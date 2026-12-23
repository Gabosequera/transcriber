"""Recuperación de borradores de Podcast sin medios ni acceso al servicio."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from test_timeline_ai import make_store

import codex_editor as edit
import codex_podcast as podcast
import editorial_trims as trims
import premiere_json as cep
from codex_drafts import DraftStore


def item(first, last, title):
    return {"title": title, "first": first, "last": last, "reason": "Repetición"}


def episode(*, stretched=False):
    """Voces que se pisan de verdad entre 881 y 907, o una sola palabra mal alineada de 17 s."""
    tracks = {"A": {"words": []}, "B": {"words": []}}
    for i in range(1, 1100):
        if i < 875:
            a, b = i / 2, i / 2 + 0.25
        elif i <= 880:
            a = 503.954 + (i - 875) * 0.03
            b = a + 0.025
        elif i <= 907:
            a = 504.134 + (i - 881) * 0.64
            b = a + 0.7 if i < 907 else 521.441
            if stretched:
                b = 521.2 if i == 881 else a + 0.3
        elif i <= 909:
            a, b = (521.5, 522) if i == 908 else (522.1, 522.901)
        else:
            a, b = i - 380, i - 379.6
        tid = "AB"[i % 2]
        if stretched and 875 <= i <= 909:
            tid = "B" if i <= 881 else "A"
        tracks[tid]["words"].append({
            "t_ini": round(a, 3), "t_fin": round(b, 3), "track_id": tid,
            "word_id": str(i), "text": f"palabra{i}",
        })
    fingerprint = {"size": 12, "hash_muestreado": "h", "inventario_sha256": "i"}
    store = make_store({
        "media": {"path": "ensayo.wav", "duration": 3600, "fingerprint": fingerprint},
        "conversation": {"utterances": []}, "tracks": tracks,
    })
    items = [item(i, i, f"Inicio {i}") for i in range(10, 60, 10)]
    items += [item(875, 881, "Prueba de micro"), item(907, 909, "Segunda toma")]
    items += [item(i, i, f"Cierre {i}") for i in range(960, 1016)]
    return store, trims.new_document(fingerprint, 3600), {"summary": "Pasada completa", "items": items}


class MisalignedWordTests(unittest.TestCase):
    """El caso real. MMS alargó una palabra corta sobre el silencio de su micro."""

    def setUp(self):
        self.store, self.cuts, self.result = episode(stretched=True)
        self.source = cep.words(self.store.master)

    def plan(self, source, target=2700):
        options = {"editorial_pass": "General", "target_seconds": target}
        return edit.podcast_plan(self.store.master, self.cuts, options, source, [], self.result["items"])

    def test_one_long_word_neither_joins_other_voices_nor_removes_them(self):
        aligned = [{**w, "t_fin": w.get("aligned_end", w["t_fin"])} for w in self.source]
        before = self.plan(aligned)
        self.assertEqual([p["numbers"] for p in before.problems], [[6, 7]])
        self.assertEqual(before.ranges[6], (503.954, 521.2))
        report = self.plan(self.source)
        self.assertEqual(report.problems, [])
        self.assertEqual(len(report.document["cuts"]), 63)
        # Termina con la palabra ajena que se pisa con el margen, no 16 s después.
        self.assertEqual(report.ranges[6], (503.954, 505.714))
        removed = {w["text"] for w in self.source if any(
            a <= w["t_ini"] and w["t_fin"] <= b for a, b in report.ranges.values())}
        self.assertFalse(removed & {f"palabra{i}" for i in range(884, 907)})

    def test_misaligned_word_does_not_fake_a_duration_deficit(self):
        kept = 3600 - sum(b - a for a, b in self.plan(self.source).ranges.values())
        self.assertIsNotNone(self.plan(self.source, kept - 0.5).document)

    def test_bound_keeps_indices_normal_words_and_the_master(self):
        rows = [w for t in self.store.master["tracks"].values() for w in t["words"]]
        self.assertEqual([w["word_id"] for w in self.source],
                         [w["word_id"] for w in sorted(rows, key=lambda w: (w["t_ini"], w["t_fin"]))])
        bounded = [w for w in self.source if "aligned_end" in w]
        self.assertEqual([(w["word_id"], w["t_fin"], w["aligned_end"]) for w in bounded], [("881", 505.634, 521.2)])
        self.assertEqual(max(w["t_fin"] - w["t_ini"] for w in rows), 521.2 - 504.134)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.source = cep.words(self.store.master)
        self.options = {"editorial_pass": "General", "target_seconds": 2700}

    def check_plan(self, items, zones=()):
        original = deepcopy(self.cuts)
        report = edit.podcast_plan(self.store.master, self.cuts, self.options, self.source, zones, items)
        self.assertEqual(original, self.cuts)
        self.assertEqual(bool(report.document), not report.problems)
        return report

    def test_transitive_overlap_across_mics_and_duration_union(self):
        items = self.result["items"]
        self.assertEqual(len(items), 63)
        self.options["target_seconds"] = 3550
        report = self.check_plan(items)
        self.assertEqual(report.ranges[6], (503.954, 521.441))
        self.assertEqual(report.ranges[7], (504.134, 522.901))
        self.assertEqual(report.affected, {6, 7})
        problem, = report.problems
        self.assertEqual(problem["numbers"], [6, 7])
        self.assertIn("simultáneas", problem["note"])
        self.assertEqual((problem["start"], problem["end"]), (503.954, 522.901))
        with self.assertRaisesRegex(ValueError, "solapan"):
            edit.plan(self.store, self.cuts, "Podcast", self.options, self.source, [], {}, self.result)

    def test_multiple_groups_and_distinct_constraints_in_one_pass(self):
        trims.add_cut(self.cuts, 5, 6, enabled=False)
        zones = [{"state": "accepted", "label": "Introducción", "ranges": [{"t_ini": 10, "t_fin": 11}]}]
        self.options.update(target_seconds=3599, region=[3, 45])
        items = [item(a, b, f"Prueba {a}") for a, b in (
            (10, 14), (14, 17), (17, 20), (50, 60), (53, 56), (1, 1), (False, 6), (2000, 2000),
        )]
        items.append({"title": "", "reason": "", "first": 22, "last": 23})
        report = self.check_plan(items, zones)
        self.assertEqual({p["code"] for p in report.problems}, {
            "overlap", "indices", "fixed", "zone", "duration", "region", "title", "reason",
        })
        self.assertEqual([p["numbers"] for p in report.problems if p["code"] == "overlap"],
                         [[1, 2, 3], [4, 5]])
        for p in report.problems:
            if p["code"] in {"indices", "duration"}:
                self.assertIsNone(p["start"])
                self.assertIsNone(p["end"])
            if p["code"] in {"title", "reason"}:
                self.assertEqual((p["start"], p["end"]), report.ranges[9])
        self.assertNotIn(7, report.ranges)
        self.assertNotIn(8, report.ranges)

    def test_document_must_not_clip_last_word_or_mask_other_defects(self):
        self.cuts["duration"] = 3599.8
        self.source[-1].update(t_ini=3599.5, t_fin=3599.95)
        items = [item(len(self.source), len(self.source), "Final"), item(0, 2, "Inicio")]
        report = self.check_plan(items)
        self.assertEqual([p["code"] for p in report.problems], ["bounds", "indices"])
        self.source[-1]["t_fin"] = 3600.1
        self.assertEqual(self.check_plan(items).problems[0]["code"], "bounds")

    def test_nested_cuts_are_repeated_words_not_simultaneous_speech(self):
        items = [item(10, 100, "Largo"), item(11, 15, "Primero"), item(80, 90, "Segundo")]
        problem, = self.check_plan(items).problems
        self.assertEqual(problem["numbers"], [1, 2, 3])
        self.assertNotIn("simultáneas", problem["note"])

    def test_touching_edges_safe_rounding_into_voice_or_zone_blocked(self):
        self.source[10]["t_ini"] = self.source[9]["t_fin"]
        self.assertIsNotNone(self.check_plan([item(10, 10, "Uno"), item(11, 11, "Dos")]).document)
        self.source[9].update(t_ini=5.0004, t_fin=5.2494)
        zones = [{"state": "accepted", "ranges": [{"t_ini": 4, "t_fin": 5.0003}]}]
        report = self.check_plan([item(10, 10, "Uno")], zones)
        self.assertEqual({p["code"] for p in report.problems}, {"speech", "zone"})


def change(n, action="restore", first=0, last=0):
    return {"id": n, "action": action, "first": first, "last": last, "reason": "Recuperar la frase."}


def reply(*changes):
    return {"summary": "Revisado.", "changes": list(changes)}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.store, self.cuts, self.result = episode()
        self.original = deepcopy(self.cuts)
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.archive = DraftStore(root / "AI/drafts/ensayo/podcast")
        self.ask = self.enterContext(patch("codex_local.ask"))
        self.cancel = Event()
        self.meta = {
            "basis": podcast.basis(self.store.source_digest, [], self.cuts, {}, []),
            "turn": {"model": "simulado", "effort": "medium", "feedback": "Instrucción antigua",
                     "options": {"editorial_pass": "General", "target_seconds": 2700}},
        }

    def save(self, status="invalid"):
        return self.archive.create({**self.meta, "status": status, "result": self.result,
                                    "note": "Error antiguo sin identificar"})

    def repair(self, parent, response, **kwargs):
        self.ask.reset_mock()
        self.ask.side_effect = response if callable(response) else [response]
        request = podcast.Request(self.archive, self.meta, parent=parent, feedback="Arregla lo que sale mal", **kwargs)
        child = request.run(self.store, [], self.cuts, [{"summary": "Historial privado"}],
                            self.archive.directory.parent, self.cancel, lambda _: None)
        self.assertEqual(self.cuts, self.original)
        self.ask.assert_called_once()
        self.assertEqual(self.archive.load(parent["id"]), parent)
        self.assertEqual(self.archive.active(), child)
        return child

    def test_v1_restart_shortening_only_the_pair_then_explicit_full_audit_and_export(self):
        parent = self.save()
        path = self.archive.directory / (parent["id"] + ".json")
        original = path.read_bytes()
        restored = DraftStore(self.archive.directory).active()
        self.assertEqual(restored, parent)
        report = podcast.inspect_draft(self.store.master, [], self.cuts, restored)
        self.assertEqual(report.affected, {6, 7})
        self.assertNotIn("issues", restored)
        self.assertFalse(podcast.can_apply(restored))
        self.ask.assert_not_called()
        child = self.repair(restored, reply(change(6, "shorten", 875, 880)))
        prompt = self.ask.call_args.args[1]
        for text in ("Arregla lo que sale mal", "Prueba de micro", "Segunda toma", "521.441", "palabra881"):
            self.assertIn(text, prompt)
        for text in ("Pasada completa", "Historial privado", "Instrucción antigua", "Cierre 960", "palabra10"):
            self.assertNotIn(text, prompt)
        self.assertEqual(child["status"], "pending")
        self.assertFalse(podcast.can_apply(child))
        self.assertEqual(child["parent"], restored["id"])
        self.assertEqual(child["changes"][0]["range"], [503.954, 504.129])
        expected = deepcopy(parent["result"]["items"])
        expected[5].update(last=880, reason="Recuperar la frase.")
        self.assertEqual(child["result"]["items"], expected)
        self.cuts["updated_at"] = self.original["updated_at"] = "nuevo inicio"
        self.assertEqual(podcast.basis(self.store.source_digest, [], self.cuts, {}, []), parent["basis"])
        audited = self.repair(child, {"approved": False, "note": "Revisar",
                                      "issues": [{"join": 7, "note": "Falta una pregunta."}]}, recheck=True)
        self.assertEqual(audited["document"], child["document"])
        prompt = self.ask.call_args.args[1]
        self.assertIn("palabra100", prompt)
        self.assertIn("palabra1080", prompt)
        self.assertNotIn("palabra881", prompt)
        self.assertNotIn("palabra960", prompt)
        self.assertEqual(audited["status"], "warning")
        self.assertTrue(podcast.can_apply(audited))
        self.assertEqual(len(cep.podcast(self.store.master, audited["document"], 2700)["cuts"]), 63)
        self.assertEqual(path.read_bytes(), original)

    def test_combine_only_the_connected_union(self):
        child = self.repair(self.save(), reply(change(6, "merge")))
        self.assertEqual(child["changes"][0]["range"], [503.954, 522.901])
        self.assertEqual(len(child["result"]["items"]), 62)
        self.assertEqual(child["result"]["items"][6:], self.result["items"][7:])

    def test_multiple_conflicts_partial_then_resume_or_batch_without_untouched_items(self):
        self.result["items"][1]["last"] = 9999
        parent = self.save()
        partial = self.repair(parent, reply(change(2)))
        self.assertNotIn("Prueba de micro", self.ask.call_args.args[1])
        self.assertEqual(partial["status"], "invalid")
        self.assertEqual(partial["problems"][0]["numbers"], [5, 6])
        self.assertFalse(podcast.can_apply(partial))
        final = self.repair(partial, reply(change(5, "merge")))
        together = self.repair(parent, reply(change(2), change(6, "merge")), all_conflicts=True)
        self.assertNotIn("Cierre 960", self.ask.call_args.args[1])
        self.assertEqual(together["result"], final["result"])
        self.assertEqual(final["status"], "pending")

    def test_global_duration_only_allows_the_chosen_candidate(self):
        self.result["items"] = [item(10, 20, "Uno"), item(80, 90, "Dos")]
        self.meta["turn"]["options"]["target_seconds"] = 3594
        parent = self.save()
        with self.assertRaises(ValueError):
            self.repair(parent, reply(change(1)))
        self.ask.assert_not_called()
        with self.assertRaises(ValueError):
            self.repair(parent, reply(change(1)), candidate=2)
        child = self.repair(parent, reply(change(2)), candidate=2)
        self.assertNotIn("Uno", self.ask.call_args.args[1])
        self.assertEqual(child["status"], "pending")

    def test_failure_cancel_and_wrong_scope_keep_original_active(self):
        parent = self.save()
        for response in (
            reply(), {}, reply(change(1)), reply(change(True)), reply(change(6), change(6)),
            reply(change(7, "merge")), reply(change(6, "shorten", 874, 880)),
            reply(change(6, "shorten", 875, 881)), reply(change(7, "shorten", 907, 908)),
            reply(change(6, "merge"), change(7)), {**reply(change(6)), "items": []}, TimeoutError("Lento"),
        ):
            with self.subTest(response=response), self.assertRaises((ValueError, TimeoutError)):
                self.repair(parent, response)
            self.assertEqual(self.archive.active(), parent)

        def cancelled(*args, **kwargs):
            self.cancel.set()
            return reply(change(6))

        with self.assertRaises(InterruptedError):
            self.repair(parent, cancelled)
        self.assertEqual(self.archive.active(), parent)
        self.cancel.clear()
        self.assertEqual(self.repair(parent, reply(change(6)))["status"], "pending")

    def test_basis_and_concurrent_parent_update(self):
        parent = self.save()
        self.meta["basis"] = "otro"
        with self.assertRaises(ValueError):
            self.repair(parent, reply(change(6)))
        self.ask.assert_not_called()
        self.meta["basis"] = parent["basis"]

        def dismiss(*args, **kwargs):
            DraftStore(self.archive.directory).update(parent, status="dismissed")
            return reply(change(6))

        with self.assertRaisesRegex(ValueError, "cambió"):
            self.repair(parent, dismiss)
        self.assertIsNone(self.archive.active())
        self.assertEqual(len(self.archive.list_recent()), 1)

    def test_interrupted_checkpoint_resumes_without_proposal_or_accepting_drift(self):
        self.result["items"].pop(5)
        parent = self.save(status="checking")
        child = self.repair(parent, {"approved": True, "issues": [], "note": ""}, recheck=True)
        self.assertEqual(child["status"], "approved")
        self.assertEqual(child["result"], parent["result"])
        child["document"]["cuts"][0]["t_ini"] = 0
        with self.assertRaisesRegex(ValueError, "no coincide"):
            podcast.inspect_draft(self.store.master, [], self.cuts, child)

    def test_missing_description_recovered_only_in_child(self):
        self.result["items"].pop(5)
        del self.result["summary"]
        parent = self.save()
        self.assertIsNotNone(podcast.inspect_draft(self.store.master, [], self.cuts, parent).document)
        child = self.repair(parent, {"approved": True, "issues": [], "note": ""}, recheck=True)
        self.assertEqual(child["result"]["items"], self.result["items"])
        self.assertNotIn("summary", self.archive.load(parent["id"])["result"])
        self.assertTrue(podcast.can_apply(child))

    def test_protected_decisions_and_region_survive_even_hostile_shortening(self):
        fixed = trims.add_cut(self.cuts, 504.2, 505, accepted=True)
        self.original = deepcopy(self.cuts)
        self.meta["basis"] = podcast.basis(self.store.source_digest, [], self.cuts, {}, [])
        self.meta["turn"]["options"]["region"] = [503.954, 523]
        self.result["items"] = self.result["items"][5:7]
        parent = self.save()
        with self.assertRaisesRegex(ValueError, "conflictos"):
            self.repair(parent, reply(change(1, "merge")), all_conflicts=True)
        for word in ("palabra874", "palabra910"):
            self.assertNotIn(word, self.ask.call_args.args[1])
        child = self.repair(parent, reply(change(1), change(2)), all_conflicts=True)
        self.assertEqual(child["document"]["cuts"], [fixed])
        self.assertFalse(child["result"]["items"])
