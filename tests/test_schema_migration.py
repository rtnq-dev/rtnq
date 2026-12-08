"""M04: additive migration in the quarantined storage experiment."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, RuleViolation, SchemaManifest, StorageConflict, StorageError, Timeline, field, model
from rtnq._storage_evolution import _enroll, _inspect, _inspect_epochs, _prepare_migration

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)
WORKER = """
import os, sqlite3, sys
from datetime import datetime, timezone
from rtnq import SchemaManifest, model
from rtnq._storage_evolution import _prepare_migration
path, phase = sys.argv[1:]
product = model("Product", price=0, currency="EUR").strict().version("2")
plan = _prepare_migration(path, SchemaManifest(product, build_id="v2"), product,
                          reason="test", actor="test")
connect = sqlite3.connect
class CrashConnection(sqlite3.Connection):
    migration = False
    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if sql.startswith("INSERT INTO commits"):
            self.migration = True
            if phase == "after_event":
                os._exit(73)
        return result
    def commit(self):
        result = super().commit()
        if self.migration and phase == "after_commit":
            os._exit(73)
        return result
sqlite3.connect = lambda *a, **kw: connect(*a, factory=CrashConnection, **kw)
plan.apply(recorded_at=datetime(2026, 12, 3, tzinfo=timezone.utc))
sys.exit(99)
"""


class MigrationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"

    def seed(self, count=2):
        app = App("Store", database=self.path, clock=lambda: STAMP)
        product = model("Product", price=0).strict().version("1")
        app.register(product)
        ids = [app.create(product, price=n + 10).id for n in range(count)]
        manifest = SchemaManifest(product, build_id="v1")
        _enroll(app, manifest, reason="test", actor="test")
        return ids

    def destination(self, **fields):
        product = model("Product", price=0, **fields).strict().version("2")
        return product, SchemaManifest(product, build_id="v2")

    def prepare(self, product, manifest):
        return _prepare_migration(self.path, manifest, product, reason="test", actor="test")

    def raw(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT revision, commit_id, body FROM commits ORDER BY revision").fetchall()

    def test_preview_and_apply_preserve_identity_and_old_journal(self):
        ids = self.seed()
        before = self.raw()
        original, head, _ = _inspect(self.path)
        product, manifest = self.destination(currency="EUR")
        plan = self.prepare(product, manifest)
        self.assertEqual((plan.affected_count, plan.model_name, plan.field_name),
                         (2, "Product", "currency"))
        preview = plan.preview()
        self.assertEqual(self.raw(), before)
        self.assertEqual(preview.revision, head.revision + 1)
        for n, rid in enumerate(ids):
            self.assertEqual(preview.get(rid).fields, {"price": n + 10, "currency": "EUR"})
            self.assertEqual(head.get(rid).fields, {"price": n + 10})
        self.assertEqual(plan.apply(recorded_at=STAMP), head.revision + 1)
        commits, migrated, epochs = _inspect_epochs(self.path)
        self.assertEqual(self.raw()[:-1], before)
        self.assertEqual(commits[:-1], original)
        self.assertEqual([r.id for r in migrated.all()], [r.id for r in head.all()])
        self.assertEqual(epochs[-1][1], manifest.digest)
        self.assertEqual(commits[-1].action_id, "schema.migrate")
        self.assertEqual(migrated.all(), preview.all())
        self.assertEqual([e[0] for e in epochs], [0, head.revision + 1])
        with self.assertRaises(StorageConflict):
            plan.apply(recorded_at=STAMP)
        with self.assertRaises(StorageError):
            Timeline(database=self.path)

    def test_multiple_epochs_and_stale_plan(self):
        ids = self.seed()
        product, manifest = self.destination(currency="EUR")
        first = self.prepare(product, manifest)
        stale = self.prepare(product, manifest)
        first.apply(recorded_at=STAMP)
        with self.assertRaises(StorageConflict):
            stale.preview()
        third = model("Product", price=0, currency="EUR", tags=[]).strict().version("3")
        third_manifest = SchemaManifest(third, build_id="v3")
        plan = self.prepare(third, third_manifest)
        preview = plan.preview()
        preview.get(ids[0]).fields["tags"].append("not stored")
        self.assertEqual(plan.preview().get(ids[1]).fields["tags"], [])
        plan.apply(recorded_at=STAMP)
        commits, head, epochs = _inspect_epochs(self.path)
        self.assertEqual(len(epochs), 3)
        self.assertEqual([e[2]["schema"]["models"][0]["version"] for e in epochs], ["1", "2", "3"])
        self.assertEqual(head.get(ids[0]).fields["tags"], [])
        self.assertEqual(commits[-1].inputs["source_digest"], manifest.digest)

    def test_reject_nonadditive_or_reused_version(self):
        self.seed()
        before = self.raw()
        invalid = [
            model("Product", amount=0, currency="EUR").strict().version("2"),
            model("Product", price=0, currency="EUR").strict().version("1"),
            model("Product", price=1, currency="EUR").strict().version("2"),
            model("Product", price=0, currency="EUR").version("2"),
            model("Product", price=0, currency="EUR", tags=[]).strict().version("2"),
        ]
        for product in invalid:
            with self.subTest(product=product.defaults), self.assertRaises(StorageError):
                self.prepare(product, SchemaManifest(product, build_id="invalid"))
        self.assertEqual(self.raw(), before)

    def test_destination_constraint_failure_and_empty_model(self):
        self.seed(0)
        before = self.raw()
        invalid, manifest = self.destination(currency=field("", nonempty=True))
        with self.assertRaises(RuleViolation):
            self.prepare(invalid, manifest)
        self.assertFalse(invalid._sealed)
        self.assertEqual(self.raw(), before)
        valid, manifest = self.destination(currency="EUR")
        plan = self.prepare(valid, manifest)
        self.assertEqual(plan.affected_count, 0)
        plan.apply(recorded_at=STAMP)
        commits, head, epochs = _inspect_epochs(self.path)
        self.assertEqual(commits[-1].changes, ())
        self.assertEqual(head.all(), ())
        self.assertEqual(len(epochs), 2)

    def test_unique_added_default_rejected(self):
        self.seed()
        before = self.raw()
        product, manifest = self.destination(code=field("same", unique=True))
        with self.assertRaises(RuleViolation):
            self.prepare(product, manifest)
        self.assertEqual(self.raw(), before)

    def test_inspector_rejects_tampered_postimage_and_epoch_link(self):
        self.seed()
        product, manifest = self.destination(currency="EUR")
        self.prepare(product, manifest).apply(recorded_at=STAMP)
        revision, _, raw = self.raw()[-1]
        for change in ("field", "price", "source", "missing"):
            body = json.loads(raw)
            if change == "field":
                body["changes"][0]["record"]["fields"]["currency"] = "USD"
            elif change == "price":
                body["changes"][0]["record"]["fields"]["price"] = 999
            elif change == "source":
                body["inputs"]["source_digest"] = "0" * 64
            else:
                body["changes"].pop()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE commits SET body=? WHERE revision=?", (json.dumps(body), revision))
            with self.subTest(change=change), self.assertRaises(StorageError):
                _inspect(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=?", (raw, revision))
        _inspect(self.path)

    def test_process_exit_before_and_after_durable_migration(self):
        for phase in ("after_event", "after_commit"):
            with self.subTest(phase=phase), TemporaryDirectory() as folder:
                self.path = Path(folder) / "migration.sqlite3"
                ids = self.seed()
                before = self.raw()
                result = subprocess.run([sys.executable, "-c", WORKER, str(self.path), phase],
                                        capture_output=True, text=True, timeout=20, env=os.environ.copy())
                self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                durable = phase == "after_commit"
                commits, head, epochs = _inspect_epochs(self.path)
                self.assertEqual(len(epochs), 2 if durable else 1)
                self.assertEqual(self.raw()[:len(before)], before)
                self.assertEqual(len(commits), len(before) + int(durable))
                for rid in ids:
                    self.assertEqual("currency" in head.get(rid).fields, durable)
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
