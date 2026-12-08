"""M03a: exercise a reserved future-format fence on disposable fixtures only.

This module is also run against a pinned format-1-only runtime. The synthetic
marker/table are not a supported upgrade or a definition of storage format 2.
"""
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, StorageError, Timeline, model

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)

# Deliberately leave the old journal head unchanged, so head-conflict checks
# alone cannot make these tests pass. SQLite DDL and the PRAGMA participate
# in the same transaction. Never run this code on an application database.
FENCE_WORKER = """
import os, sqlite3, sys
path, phase = sys.argv[1:]
db = sqlite3.connect(path, isolation_level=None)
db.execute("PRAGMA synchronous=FULL")
db.execute("BEGIN IMMEDIATE")
db.execute("CREATE TABLE fixture_epoch_marker (id INTEGER PRIMARY KEY, label TEXT)")
db.execute("INSERT INTO fixture_epoch_marker VALUES (1, 'synthetic')")
if phase == "after_metadata":
    os._exit(73)
db.execute("PRAGMA user_version=2")
if phase == "after_fence":
    os._exit(73)
db.commit()
os._exit(73 if phase == "after_commit" else 99)
"""


class StorageFenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "store.sqlite3"

    def open(self):
        return Timeline(database=self.path, clock=lambda: STAMP)

    def seed(self):
        live = self.open()
        with live.transaction(action="seed") as tx:
            key = tx.create("Product", price=10)
            intent = tx.effect("notify")
        return live, key, intent

    def raw_state(self):
        with closing(sqlite3.connect(self.path)) as db:
            return (db.execute("PRAGMA application_id").fetchone()[0],
                    db.execute("PRAGMA user_version").fetchone()[0],
                    db.execute("SELECT * FROM metadata").fetchall(),
                    db.execute("SELECT revision, commit_id, body FROM commits ORDER BY revision").fetchall(),
                    db.execute("SELECT * FROM effects ORDER BY id").fetchall())

    def fence(self):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA user_version=2")
            db.commit()

    def assert_only_fence_changed(self, before):
        after = self.raw_state()
        self.assertEqual(after, (before[0], 2, *before[2:]))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_empty_database_rejected_by_new_and_existing_open_modes(self):
        stale = self.open()
        before = self.raw_state()
        self.fence()
        for mode in ("existing", "open_or_create"):
            with self.subTest(mode=mode), self.assertRaises(StorageError):
                Timeline(database=self.path, database_mode=mode)
        with self.assertRaises(StorageError):
            with stale.transaction():
                self.fail("format guard must run before transaction body")
        self.assertEqual(stale.revision, 0)
        self.assert_only_fence_changed(before)

    def test_old_handle_cannot_append_after_same_head_format_change(self):
        live, key, _ = self.seed()
        before = self.raw_state()
        self.fence()
        with self.assertRaises(StorageError):
            with live.transaction() as tx:
                tx.update(key, price=20)
        self.assertEqual(live.revision, 1)
        # Local historical reads can still reflect the cached old snapshot.
        self.assertEqual(live.at().get(key).fields["price"], 10)
        self.assert_only_fence_changed(before)

    def test_transaction_started_before_fence_cannot_commit(self):
        live, key, _ = self.seed()
        before = self.raw_state()
        with self.assertRaises(StorageError):
            with live.transaction() as tx:
                tx.update(key, price=30)
                self.fence()
        self.assertEqual(live.revision, 1)
        self.assertEqual(live.at().get(key).fields["price"], 10)
        self.assert_only_fence_changed(before)

    def test_pending_effect_is_not_claimed_or_dispatched(self):
        live, _, intent = self.seed()
        calls = []
        live.register_effect("notify", calls.append)
        before = self.raw_state()
        self.fence()
        with self.assertRaises(StorageError):
            live.dispatch(intent)
        with self.assertRaises(StorageError):
            live.effects()
        self.assertEqual(calls, [])
        self.assertEqual(before[4][0][2], "pending")
        self.assert_only_fence_changed(before)

    def test_old_scenario_and_scheduler_cannot_publish(self):
        app = App("Store", database=self.path, clock=lambda: STAMP)
        product = model("Product", price=10)
        app.register(product)
        item = app.create(product)
        @app.action("reprice", "1")
        def reprice(ctx):
            ctx.get(product, item.id).price = 40
        job = app.schedule("reprice", version="1", at=STAMP)
        branch = app.fork(clock=lambda: STAMP)
        branch.run("reprice", "1")
        before = self.raw_state()
        self.fence()
        with self.assertRaises(StorageError):
            branch.commit()
        with self.assertRaises(StorageError):
            app.run_due()
        self.assertEqual(branch.status, "open")
        branch.discard()
        self.assertEqual(app.timeline.revision, 2)
        self.assertEqual(item.price, 10)
        self.assertEqual(before[3][-1][0], 2)
        self.assertTrue(job.id)
        self.assert_only_fence_changed(before)

    def test_fence_and_metadata_are_atomic_under_process_exit(self):
        for phase in ("after_metadata", "after_fence", "after_commit"):
            with self.subTest(phase=phase), TemporaryDirectory() as folder:
                self.path = Path(folder) / "store.sqlite3"
                live, key, _ = self.seed()
                before = self.raw_state()
                result = subprocess.run(
                    [sys.executable, "-c", FENCE_WORKER, str(self.path), phase],
                    capture_output=True, text=True, timeout=20, env=os.environ.copy(),
                )
                self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                durable = phase == "after_commit"
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2 if durable else 1,))
                    marker = db.execute("SELECT name FROM sqlite_master WHERE name='fixture_epoch_marker'").fetchone()
                    self.assertEqual(marker, ("fixture_epoch_marker",) if durable else None)
                    if durable:
                        self.assertEqual(db.execute("SELECT * FROM fixture_epoch_marker").fetchall(),
                                         [(1, "synthetic")])
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                if durable:
                    with self.assertRaises(StorageError):
                        self.open()
                    with self.assertRaises(StorageError):
                        with live.transaction() as tx:
                            tx.update(key, price=20)
                    self.assert_only_fence_changed(before)
                else:
                    self.assertEqual(self.raw_state(), before)
                    reopened = self.open()
                    self.assertEqual(reopened.history(), live.history())
                    with reopened.transaction() as tx:
                        tx.update(key, price=20)
                    self.assertEqual(self.open().at().get(key).fields["price"], 20)


if __name__ == "__main__":
    unittest.main()
