"""M05b.1: restricted epoch-bound durable state-only actions."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest

from rtnq import (ActionRef, App, EffectNotAllowed, ReplayMismatch, RuleViolation,
                  SchemaManifest, StorageConflict, StorageError, Timeline,
                  TransactionError, field, model)
from rtnq.schema import SchemaUnavailable
from rtnq._epoch_execution import _EpochExecution, _EpochLive
from rtnq._storage_evolution import _enroll, _inspect_epochs, _prepare_migration

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class EpochLiveTests(unittest.TestCase):
    def configure(self, version, database=None, *, multiplier=None):
        app = App("Store", database=database, clock=lambda: STAMP)
        defaults = {"price": field(0, min=0)}
        if version == "2":
            defaults["currency"] = "EUR"
        product = model("Product", **defaults).strict().version(version)
        app.register(product)
        multiplier = int(version) if multiplier is None else multiplier

        @app.action_ref("change", "1")
        def change(ctx, key, price):
            self.calls.append(price)
            ctx.require_record(product, key).price = price
            if self.interleave is not None:
                callback = self.interleave
                self.interleave = None
                callback()
            return price * multiplier

        @app.action_ref("notify", "1")
        def notify(ctx, key):
            ctx.require_record(product, key).price = 999
            ctx.effect("notify", key=key)

        manifest = SchemaManifest(product, build_id="build-" + version,
                                  actions=[change, notify])
        return app, product, manifest

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"
        self.calls = []
        self.interleave = None
        app, product, manifest = self.configure("1", self.path)
        self.key = app.create(product, price=10).id
        self.legacy = app
        _enroll(app, manifest, reason="fixture", actor="test")
        self.old, self.product1, self.m1 = self.configure("1")
        self.new, self.product2, self.m2 = self.configure("2")

    def bindings(self):
        return [(self.m1, self.old), (self.m2, self.new)]

    def reader(self, *, migrated=False):
        return _EpochLive(self.path, self.bindings() if migrated else [(self.m1, self.old)],
                          clock=lambda: STAMP)

    def migrate(self):
        return _prepare_migration(self.path, self.m2, self.product2,
                                  reason="currency", actor="test").apply(recorded_at=STAMP)

    def raw(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT revision, commit_id, body FROM commits ORDER BY revision").fetchall()

    def test_live_reopen_replay_before_and_after_migration(self):
        original = self.raw()
        first = self.reader()
        self.assertEqual(first.run(ActionRef("change", "1"), key=self.key, price=20), 20)
        self.assertEqual(first.replay(revision=3).result, 20)
        self.assertEqual(self.raw()[:len(original)], original)
        self.assertEqual(self.reader().at().get(self.product1, self.key).price, 20)
        self.assertEqual(self.migrate(), 4)
        second = self.reader(migrated=True)
        self.assertEqual(second.run("change", "1", key=self.key, price=30), 60)
        self.assertEqual(second.replay(revision=5).result, 60)
        self.assertEqual(second.replay(revision=3).result, 20)
        self.assertEqual(second.at(revision=3).get(self.product1, self.key).price, 20)
        self.assertEqual(second.at().get(self.product2, self.key).currency, "EUR")
        commits, head, epochs = _inspect_epochs(self.path)
        self.assertEqual((commits[2].inputs["epoch_digest"], commits[4].inputs["epoch_digest"]),
                         (self.m1.digest, self.m2.digest))
        self.assertEqual(head.get(self.key).fields["price"], 30)
        self.assertEqual(len(epochs), 2)
        self.assertEqual(self.reader(migrated=True).revision, 5)
        with self.assertRaises(StorageError):
            Timeline(database=self.path)
        with self.assertRaises(StorageError):
            with self.legacy.timeline.transaction():
                self.fail("legacy writer must remain fenced")

    def test_missing_active_binding_and_stale_handle_before_callback(self):
        self.migrate()
        with self.assertRaises(SchemaUnavailable):
            self.reader()
        one, two = self.reader(migrated=True), self.reader(migrated=True)
        one.run("change", "1", key=self.key, price=20)
        calls = list(self.calls)
        with self.assertRaises(StorageConflict):
            two.run("change", "1", key=self.key, price=30)
        self.assertEqual(self.calls, calls)
        with self.assertRaises(TransactionError):
            two.run("change", "1", key=self.key, price=40)
        self.assertEqual(self.reader(migrated=True).at().get(self.product2, self.key).price, 20)

    def test_competing_writer_after_callback_cannot_overwrite(self):
        one, two = self.reader(), self.reader()
        self.interleave = lambda: two.run("change", "1", key=self.key, price=25)
        with self.assertRaises(StorageConflict):
            one.run("change", "1", key=self.key, price=20)
        self.assertEqual(self.reader().at().get(self.product1, self.key).price, 25)
        self.assertEqual(self.reader().revision, 3)

    def test_failed_validation_and_effects_do_not_publish(self):
        live = self.reader()
        before = self.raw()
        with self.assertRaises(RuleViolation):
            live.run("change", "1", key=self.key, price=-1)
        with self.assertRaises(EffectNotAllowed):
            live.run("notify", "1", key=self.key)
        self.assertEqual(self.raw(), before)
        self.assertEqual(live.at().get(self.product1, self.key).price, 10)
        self.assertEqual(live.run("change", "1", key=self.key, price=15), 15)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM effects").fetchall(), [])

    def test_epoch_marker_and_action_catalog_are_verified_on_reopen(self):
        self.reader().run("change", "1", key=self.key, price=20)
        revision, _, original = self.raw()[-1]
        for alteration in ("digest", "action", "metadata"):
            body = json.loads(original)
            if alteration == "digest":
                body["inputs"]["epoch_digest"] = "0" * 64
            elif alteration == "action":
                body["action_version"] = "unknown"
            else:
                del body["inputs"]["epoch_digest"]
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE commits SET body=? WHERE revision=?", (json.dumps(body), revision))
            with self.subTest(alteration=alteration), self.assertRaises(StorageError):
                self.reader()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=?", (original, revision))
        wrong, _, manifest = self.configure("1", multiplier=7)
        inspector = _EpochExecution(self.path, [(manifest, wrong)])
        with self.assertRaises(ReplayMismatch):
            inspector.replay(revision=3)

    def test_failed_sqlite_insert_preserves_prior_state_and_invalidates_handle(self):
        live = self.reader()
        before = self.raw()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_append BEFORE INSERT ON commits "
                       "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
        with self.assertRaises(StorageError):
            live.run("change", "1", key=self.key, price=20)
        self.assertEqual(self.raw(), before)
        self.assertEqual(live.at().get(self.product1, self.key).price, 10)
        with self.assertRaises(TransactionError):
            live.run("change", "1", key=self.key, price=30)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER fail_append")
        self.assertEqual(self.reader().run("change", "1", key=self.key, price=30), 30)


if __name__ == "__main__":
    unittest.main()
