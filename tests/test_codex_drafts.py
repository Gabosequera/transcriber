"""Archivo aislado de propuestas, sin interfaz, medios ni sesión de Codex."""

import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_drafts import DraftStore


class DraftTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.directory = self.root / "AI" / "drafts" / "origen" / "podcast"
        self.store = DraftStore(self.directory)

    def path(self, draft):
        return self.directory / (draft["id"] + ".json")

    def test_private_checkpoint_and_restart(self):
        self.assertIsNone(self.store.active())
        self.assertEqual(self.store.list_recent(), [])
        self.assertFalse(self.directory.exists())
        data = {"result": {"summary": "El diálogo\ncontinúa", "items": [{"first": 2}]}}
        draft = self.store.create(data)
        self.assertNotIn("id", data)
        data["result"]["items"].clear()
        self.assertEqual(draft["result"]["items"], [{"first": 2}])
        self.assertEqual(DraftStore(self.directory).active(), draft)
        self.assertEqual(draft["status"], "checking")
        self.assertRegex(draft["created"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        if os.name == "posix":
            self.assertFalse(self.directory.stat().st_mode & 0o077)
            self.assertFalse(self.path(draft).stat().st_mode & 0o077)

    def test_retries_keep_parent_and_creation_order_even_at_same_timestamp(self):
        with patch("codex_drafts.time.time_ns", return_value=12345):
            first = self.store.create({"status": "warning"})
            retry = self.store.create({"parent": first["id"]})
        self.assertNotEqual(retry["id"], first["id"])
        first = self.store.update(first, note="Revisado")
        self.assertEqual(self.store.load(retry["parent"]), first)
        self.assertEqual(self.store.active(), retry)
        self.assertEqual(
            self.store.list_recent(),
            [
                {"id": d["id"], "created": d["created"], "status": d["status"]}
                for d in (retry, first)
            ],
        )

    def test_closed_latest_never_reactivates_older_proposal(self):
        for status in ("checking", "warning", "approved", "invalid", "failed"):
            candidate = self.store.create({"status": status})
            self.assertEqual(self.store.active(), candidate)
        for status in ("accepted", "dismissed", "stale"):
            current = self.store.create({})
            closed = self.store.update(current, status=status)
            self.assertIsNone(DraftStore(self.directory).active())
            self.assertEqual(self.store.load(current["id"]), closed)

    def test_stale_or_mutated_snapshot_cannot_overwrite(self):
        initial = self.store.create({"note": "Original"})
        saved = self.store.update(initial, status="approved")
        self.assertEqual(saved["_revision"], 2)
        self.assertEqual(initial["status"], "checking")
        for invalid in (
            initial,
            {**saved, "note": "Editado"},
            {**saved, "_digest": "x"},
        ):
            with self.assertRaises(ValueError):
                self.store.update(invalid, status="accepted")
        for key in ("id", "created", "_revision", "_digest"):
            with self.assertRaises(ValueError):
                self.store.update(saved, **{key: "x"})
            with self.assertRaises(ValueError):
                self.store.create({key: "x"})
        with self.assertRaises(ValueError):
            self.store.update(saved, status="other")
        self.assertEqual(self.store.load(initial["id"]), saved)

    def test_competing_updates_only_accept_one_revision(self):
        draft = self.store.create({})

        def change(status):
            try:
                return DraftStore(self.directory).update(draft, status=status)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(change, ("dismissed", "accepted")))
        self.assertEqual(results.count(None), 1)
        self.assertIn(self.store.load(draft["id"]), results)

    def test_failed_replace_preserves_last_valid_checkpoint(self):
        initial = self.store.create({"note": "Original"})
        with (
            patch("editorial_io.os.replace", side_effect=OSError("No hay espacio")),
            self.assertRaises(OSError),
        ):
            self.store.update(initial, status="accepted")
        self.assertEqual(self.store.active(), initial)
        self.assertEqual(list(self.directory.iterdir()), [self.path(initial)])

    def test_list_reads_only_metadata_for_large_drafts_and_skips_damage(self):
        huge = self.store.create({"text": "Voz\n" * 50000})
        with patch("codex_drafts.json.loads", wraps=json.loads) as parse:
            self.assertEqual(self.store.list_recent()[0]["id"], huge["id"])
            self.assertLess(
                max(len(call.args[0]) for call in parse.call_args_list), 2048
            )
        damaged = self.store.create({"note": "Primero"})
        path = self.path(damaged)
        path.write_bytes(path.read_bytes().replace(b"Primero", b"Segundo"))
        self.assertIsNone(self.store.active())
        with self.assertRaises(ValueError):
            self.store.update(damaged, status="approved")
        self.assertIn(b"Segundo", path.read_bytes())
        self.assertEqual([row["id"] for row in self.store.list_recent()], [huge["id"]])
        self.path(huge).write_bytes(self.path(huge).read_bytes()[:-1])
        self.assertEqual(self.store.list_recent(), [])
        with self.assertRaises(ValueError):
            self.store.load(huge["id"])

    def test_foreign_files_and_invalid_ids_are_not_targets(self):
        draft = self.store.create({})
        path = self.path(draft)
        path.write_text("Ajeno", encoding="utf-8")
        self.assertEqual(self.store.list_recent(), [])
        with self.assertRaises(ValueError):
            self.store.update(draft, status="dismissed")
        for value in ("../otro", "", None, str(path), draft["id"] + ".json"):
            with self.assertRaises(ValueError):
                self.store.load(value)
        self.assertEqual(path.read_text(encoding="utf-8"), "Ajeno")

    @unittest.skipUnless(os.name == "posix", "Requiere enlaces locales")
    def test_links_cannot_redirect_writes(self):
        target = self.root / "externo"
        target.mkdir()
        link = self.root / "AI"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.store.create({})
        self.assertEqual(list(target.iterdir()), [])
        link.unlink()
        draft = self.store.create({})
        path = self.path(draft)
        other = target / "ajeno.json"
        path.rename(other)
        path.symlink_to(other)
        for action in (
            lambda: self.store.load(draft["id"]),
            lambda: self.store.update(draft, note="x"),
        ):
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(self.store.list_recent(), [])
        self.assertTrue(path.is_symlink())
        self.assertNotIn("note", json.loads(other.read_bytes())["draft"])
