"""M03b: internal enrollment on disposable databases, no public upgrade."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from rtnq import (ActionRef, App, SchemaManifest, StorageConflict, StorageError,
                  ValidationError, Timeline, model)
from rtnq._storage_evolution import _enroll, _inspect, _ReadOnlyStore

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)
WORKER = """
import os, sqlite3, sys
from datetime import datetime, timezone
from rtnq import App, SchemaManifest, model
from rtnq._storage_evolution import _enroll
path, phase = sys.argv[1:]
app = App("Store", database=path, clock=lambda: datetime(2026, 12, 3, tzinfo=timezone.utc))
product = model("Product", price=0).version("1")
app.register(product)
manifest = SchemaManifest(product, build_id="fixture")
connect = sqlite3.connect

class CrashConnection(sqlite3.Connection):
    enrollment = False
    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if sql.startswith("INSERT INTO commits"):
            self.enrollment = True
            if phase == "after_event":
                os._exit(73)
        if self.enrollment and sql.startswith("PRAGMA user_version") and phase == "after_marker":
            os._exit(73)
        return result
    def commit(self):
        result = super().commit()
        if self.enrollment and phase == "after_commit":
            os._exit(73)
        return result

sqlite3.connect = lambda *a, **kw: connect(*a, factory=CrashConnection, **kw)
_enroll(app, manifest, actor="test", reason="fixture")
sys.exit(99)
"""


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"

    def setup_app(self, path=None):
        app = App("Store", database=self.path if path is None else path, clock=lambda: STAMP)
        product = model("Product", price=0).version("1")
        app.register(product)
        return app, product, SchemaManifest(product, build_id="fixture")

    def raw(self, path=None):
        with closing(sqlite3.connect(self.path if path is None else path)) as db:
            return (db.execute("PRAGMA user_version").fetchone()[0],
                    db.execute("SELECT * FROM commits ORDER BY revision").fetchall(),
                    db.execute("SELECT * FROM effects ORDER BY id").fetchall())

    def enroll(self, app, manifest):
        return _enroll(app, manifest, actor="test", reason="fixture")

    def test_enrollment_preserves_original_bytes_and_fences_runtime(self):
        app, product, manifest = self.setup_app()
        item = app.create(product, price=10)
        item.price = 12
        stale = Timeline(database=self.path)
        before = self.raw()
        self.assertEqual(self.enroll(app, manifest), 3)
        after = self.raw()
        self.assertEqual(after[0], 2)
        self.assertEqual(after[1][:-1], before[1])
        self.assertEqual(after[2], before[2])
        commits, head, descriptor = _inspect(self.path)
        self.assertEqual(commits[:-1], stale.history())
        self.assertEqual(commits[-1].action_id, "schema.enroll")
        self.assertEqual(commits[-1].inputs["legacy_through_revision"], 2)
        self.assertEqual(commits[-1].inputs["legacy_provenance"], "unverified")
        self.assertEqual(head.get(item.id).fields, {"price": 12})
        self.assertEqual(descriptor, manifest.descriptor)
        for handle in (app.timeline, stale):
            with self.assertRaises(StorageError):
                with handle.transaction():
                    self.fail("fenced")
        with self.assertRaises(StorageError):
            Timeline(database=self.path)
        store = _ReadOnlyStore(self.path)
        with self.assertRaises(StorageError):
            store.transition("none", "pending", "running")
        self.assertEqual(self.raw(), after)

    def test_empty_database_and_missing_inspection_file(self):
        app, _, manifest = self.setup_app()
        self.assertEqual(self.enroll(app, manifest), 1)
        commits, head, _ = _inspect(self.path)
        self.assertEqual(head.all(), ())
        self.assertEqual(commits[0].inputs["legacy_through_revision"], 0)
        missing = self.path.with_name("missing.sqlite3")
        with self.assertRaises(StorageError):
            _inspect(missing)
        self.assertFalse(missing.exists())

    def test_manifest_mismatch_and_stale_head_leave_legacy_unchanged(self):
        app, product, manifest = self.setup_app()
        before = self.raw()
        wrong = SchemaManifest(model("Product", price=0, currency="EUR").version("2"),
                               build_id="fixture")
        with self.assertRaises(ValidationError):
            self.enroll(app, wrong)
        self.assertEqual(self.raw(), before)
        other, definition, _ = self.setup_app()
        other.create(definition)
        before = self.raw()
        with self.assertRaises(StorageConflict):
            self.enroll(app, manifest)
        self.assertEqual(self.raw(), before)

    def test_unresolved_effect_and_active_schedule_guards(self):
        app, product, manifest = self.setup_app()
        with app.transaction():
            effect = app.effect("notify")
        before = self.raw()
        with self.assertRaises(StorageError):
            self.enroll(app, manifest)
        self.assertEqual(self.raw(), before)
        app.register_effect("notify", lambda intent: None)
        app.dispatch(effect)
        @app.action("noop", "1")
        def noop(ctx):
            return None
        manifest = SchemaManifest(product, build_id="fixture", actions=[ActionRef("noop", "1")])
        job = app.schedule("noop", version="1", at=STAMP)
        before = self.raw()
        with self.assertRaises(StorageError):
            self.enroll(app, manifest)
        self.assertEqual(self.raw(), before)
        app.cancel_schedule(job.id)
        self.enroll(app, manifest)
        self.assertEqual(self.raw()[2][0][2], "succeeded")
        _inspect(self.path)

    def test_unknown_model_and_policy_binding_block_enrollment(self):
        app, _, manifest = self.setup_app()
        with app.timeline.transaction() as tx:
            tx.create("Unknown", value=1)
        before = self.raw()
        with self.assertRaises(ValidationError):
            self.enroll(app, manifest)
        self.assertEqual(self.raw(), before)
        @app.correction_policy
        def policy(review):
            return None
        with self.assertRaisesRegex(ValidationError, "policies"):
            self.enroll(app, manifest)
        self.assertEqual(self.raw(), before)

    def test_inspection_rejects_malformed_manifest_even_with_matching_digest(self):
        app, product, manifest = self.setup_app()
        app.create(product)
        self.enroll(app, manifest)
        row = self.raw()[1][-1]
        original = json.loads(row[2])
        for change in ("digest", "shape", "noncanonical", "legacy"):
            body = json.loads(row[2])
            inputs = body["inputs"]
            if change == "digest":
                inputs["digest"] = "0" * 64
            elif change == "legacy":
                inputs["legacy_through_revision"] = True
            else:
                data = json.loads(inputs["manifest"])
                if change == "shape":
                    data["schema"]["models"][0]["fields"][0]["default"]["type"] = "bool"
                    payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
                else:
                    payload = json.dumps(data)
                inputs["manifest"] = payload
                inputs["digest"] = sha256(payload.encode("ascii")).hexdigest()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE commits SET body=? WHERE revision=?", (json.dumps(body), row[0]))
            with self.subTest(change=change), self.assertRaises(StorageError):
                _inspect(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=?", (json.dumps(original), row[0]))
        _inspect(self.path)

    def test_actual_enrollment_crash_boundaries(self):
        for phase in ("after_event", "after_marker", "after_commit"):
            with self.subTest(phase=phase), TemporaryDirectory() as folder:
                path = Path(folder) / "crash.sqlite3"
                app, product, manifest = self.setup_app(path)
                item = app.create(product, price=10)
                before = self.raw(path)
                result = subprocess.run([sys.executable, "-c", WORKER, str(path), phase],
                                        capture_output=True, text=True, timeout=20, env=os.environ.copy())
                self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                if phase == "after_commit":
                    after = self.raw(path)
                    self.assertEqual(after[0], 2)
                    self.assertEqual(after[1][:-1], before[1])
                    self.assertEqual(_inspect(path)[1].get(item.id).fields["price"], 10)
                    with self.assertRaises(StorageError):
                        Timeline(database=path)
                else:
                    self.assertEqual(self.raw(path), before)
                    self.assertEqual(Timeline(database=path).revision, 1)
                    with self.assertRaises(StorageError):
                        _inspect(path)


if __name__ == "__main__":
    unittest.main()
