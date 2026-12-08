"""SQLite persistence, rollback, conflicts and interrupted effect tests."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rtnq.storage import SQLiteStore

from rtnq import (
    EffectDispatchError, EffectNotAllowed, StorageConflict, StorageError,
    Timeline, ValidationError,
)

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "app.sqlite3"
        self.live = self.open()

    def open(self):
        return Timeline(database=self.path, clock=lambda: STAMP)

    def create(self, **fields):
        with self.live.transaction() as tx:
            return tx.create("Product", **fields)

    def effect(self):
        with self.live.transaction() as tx:
            return tx.effect("notify", message="Hello")

    def test_empty_reopen_preserves_identity(self):
        other = self.open()
        self.assertEqual(other.id, self.live.id)
        self.assertEqual(other.revision, 0)
        self.assertEqual(other.at().all(), ())

    def test_reopen_history_identity_and_types(self):
        p = self.create(price=1000, data={"flag": True, "items": [1, 1.5, None, "č"]})
        with self.live.transaction(action="price", version="2", inputs={"x": 3}) as tx:
            tx.update(p, price=1200)
        other = self.open()
        self.assertEqual(other.id, self.live.id)
        self.assertEqual(other.history(), self.live.history())
        self.assertEqual(other.at(revision=1).get(p).fields["price"], 1000)
        self.assertEqual(other.at(recorded_at=STAMP).get(p).fields["price"], 1200)
        data = other.at().get(p).fields["data"]
        self.assertIs(type(data["flag"]), bool)
        self.assertEqual([type(v) for v in data["items"]], [int, float, type(None), str])
        data["items"].append(9)
        self.assertEqual(len(self.open().at().get(p).fields["data"]["items"]), 4)

    def test_delete_history_survives(self):
        p = self.create(price=10)
        with self.live.transaction() as tx:
            tx.delete(p)
        other = self.open()
        self.assertEqual(other.at().all(), ())
        self.assertEqual(other.at(revision=1).get(p).fields["price"], 10)

    def test_rollback_state_and_effects(self):
        p = self.create(price=10)
        with self.assertRaises(RuntimeError):
            with self.live.transaction() as tx:
                tx.update(p, price=20)
                tx.effect("notify")
                raise RuntimeError("abort")
        other = self.open()
        self.assertEqual(other.revision, 1)
        self.assertEqual(other.at().get(p).fields["price"], 10)
        self.assertEqual(other.effects(), ())

    def test_sql_error_rolls_back_whole_commit(self):
        p = self.create(price=10)
        # Force the second insert to fail after the commit row has been staged.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER fail_effect BEFORE INSERT ON effects
                        BEGIN SELECT RAISE(ABORT, 'test failure'); END""")
        with self.assertRaises(StorageError):
            with self.live.transaction() as tx:
                tx.update(p, price=20)
                tx.effect("notify")
        self.assertEqual(self.live.revision, 1)
        other = self.open()
        self.assertEqual(other.revision, 1)
        self.assertEqual(other.at().get(p).fields["price"], 10)
        self.assertEqual(other.effects(), ())

    def test_competing_handles_reject_stale_write(self):
        p = self.create(price=10)
        other = self.open()
        with self.live.transaction() as tx:
            tx.update(p, price=20)
        self.assertEqual(other.at().get(p).fields["price"], 10)
        with self.assertRaises(StorageConflict):
            with other.transaction() as tx:
                tx.update(p, price=30)
        self.assertEqual(self.open().at().get(p).fields["price"], 20)

    def test_conflict_at_commit_not_just_entry(self):
        p = self.create(price=10)
        other = self.open()
        with self.assertRaises(StorageConflict):
            with self.live.transaction() as tx:
                tx.update(p, price=20)
                with other.transaction() as other_tx:
                    other_tx.update(p, price=30)
        self.assertEqual(self.live.revision, 1)
        self.assertEqual(self.open().at().get(p).fields["price"], 30)

    def test_scenario_commit_persists_and_branch_does_not(self):
        p = self.create(price=10)
        branch = self.live.fork(clock=lambda: STAMP)
        with branch.transaction() as tx:
            tx.update(p, price=20)
            q = tx.create("Product", price=30)
        self.assertEqual(self.open().at().get(p).fields["price"], 10)
        self.assertEqual(branch.commit(), 2)
        other = self.open()
        self.assertEqual(other.at().get(p).fields["price"], 20)
        self.assertEqual(other.at().get(q).fields["price"], 30)
        self.assertEqual(other.history()[-1].inputs["scenario_id"], branch.id)

    def test_stale_scenario_on_other_handle(self):
        p = self.create(price=10)
        branch = self.live.fork()
        with branch.transaction() as tx:
            tx.update(p, price=20)
        other = self.open()
        with other.transaction() as tx:
            tx.update(p, price=30)
        with self.assertRaises(StorageConflict):
            branch.commit()
        self.assertEqual(branch.status, "open")
        self.assertEqual(self.open().at().get(p).fields["price"], 30)

    def test_effect_status_and_claim_survive_reopen(self):
        effect_id = self.effect()
        other = self.open()
        sent = []
        other.register_effect("notify", sent.append)
        self.assertEqual(other.effects()[0].status, "pending")
        other.dispatch(effect_id)
        self.assertEqual(self.live.effects()[0].status, "succeeded")
        third = self.open()
        third.register_effect("notify", sent.append)
        with self.assertRaises(EffectDispatchError):
            third.dispatch(effect_id)
        self.assertEqual(len(sent), 1)

    def test_uncertain_status_survives(self):
        effect_id = self.effect()
        def fail(intent):
            raise OSError("unknown")
        self.live.register_effect("notify", fail)
        with self.assertRaises(OSError):
            self.live.dispatch(effect_id)
        other = self.open()
        self.assertEqual(other.effects()[0].status, "uncertain")
        other.register_effect("notify", lambda intent: self.fail("must not retry"))
        with self.assertRaises(EffectDispatchError):
            other.dispatch(effect_id)

    def test_running_claim_across_handles(self):
        effect_id = self.effect()
        other = self.open()
        entered, release = Event(), Event()
        calls = []
        def handler(intent):
            calls.append(intent.id)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test timeout")
        self.live.register_effect("notify", handler)
        other.register_effect("notify", lambda intent: calls.append(intent.id))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.live.dispatch, effect_id)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(other.effects()[0].status, "running")
                with self.assertRaises(EffectDispatchError):
                    other.dispatch(effect_id)
            finally:
                release.set()
            self.assertEqual(future.result(timeout=5).status, "succeeded")
        self.assertEqual(calls, [effect_id])

    def test_process_exit_after_claim_never_retries(self):
        effect_id = self.effect()
        code = """import os, sys
from rtnq import Timeline
live = Timeline(database=sys.argv[1])
live.register_effect("notify", lambda intent: os._exit(23))
live.dispatch(sys.argv[2])
"""
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.path), effect_id],
            capture_output=True, timeout=15, env=os.environ.copy(),
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        other = self.open()
        self.assertEqual(other.effects()[0].status, "running")
        other.register_effect("notify", lambda intent: self.fail("must not retry"))
        with self.assertRaises(EffectDispatchError):
            other.dispatch(effect_id)

    def test_simulated_intent_never_persisted(self):
        branch = self.live.fork()
        with branch.transaction() as tx:
            tx.effect("notify")
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        branch.discard()
        self.assertEqual(self.open().effects(), ())
        self.assertEqual(self.open().revision, 0)

    def test_reject_foreign_database_and_unknown_version(self):
        foreign = self.path.with_name("foreign.sqlite3")
        with closing(sqlite3.connect(foreign)) as db, db:
            db.execute("CREATE TABLE unrelated (value TEXT)")
        with self.assertRaises(StorageError):
            Timeline(database=foreign)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(StorageError):
            self.open()

    def test_invalid_commit_log_rejected(self):
        self.create(price=10)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body='{}'")
        with self.assertRaises(StorageError):
            self.open()

    def commit_body(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT body FROM commits WHERE revision=1").fetchone()[0]

    def assert_invalid_body(self, body):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=1", (body,))
        with self.assertRaises(StorageError):
            self.open()
        # Opening malformed history must not silently repair or rewrite it.
        self.assertEqual(self.commit_body(), body)

    def test_duplicate_json_keys_rejected_at_every_depth(self):
        self.create(price=10)
        original = self.commit_body()
        cases = (
            '{"revision":1,' + original[1:],
            original.replace('"price":10', '"price":10,"price":10', 1),
            original.replace('"price":10', '"price":10,"pr\\u0069ce":10', 1),
        )
        for body in cases:
            with self.subTest(body=body):
                self.assertNotEqual(body, original)
                self.assert_invalid_body(body)

    def test_revision_metadata_requires_exact_integers(self):
        self.create(price=10)
        original = json.loads(self.commit_body())
        for key, value in (
            ("revision", True), ("revision", 1.0),
            ("parent_revision", False), ("parent_revision", 0.0),
            ("schema_version", True), ("schema_version", 1.0),
        ):
            with self.subTest(key=key, value=value):
                self.assert_invalid_body(json.dumps({**original, key: value}))

    def test_malformed_commit_container_shapes_rejected(self):
        with self.live.transaction() as tx:
            tx.create("Product", price=10)
            tx.effect("notify", message="Hello")
        original = json.loads(self.commit_body())
        change = original["changes"][0]
        record = change["record"]
        intent = original["effect_intents"][0]
        cases = (
            [],
            {**original, "unexpected": None},
            {**original, "changes": {}},
            {**original, "effect_intents": ""},
            {**original, "changes": [{**change, "unexpected": None}]},
            {**original, "changes": [{**change, "record": {**record, "unexpected": None}}]},
            {**original, "changes": [{**change, "record": None}]},
            {**original, "effect_intents": [{**intent, "unexpected": None}]},
        )
        for data in cases:
            with self.subTest(data=data):
                self.assert_invalid_body(json.dumps(data))

    def test_valid_format_one_json_remains_compatible(self):
        with self.live.transaction(inputs={"data": {"price": 10, "revision": True}}) as tx:
            product = tx.create("Product", price=10, values=[True, 1, 1.0, None])
            effect = tx.effect("notify", payload={"ok": True})
        original = self.live.history()
        # Valid format 1 does not require a specific JSON key order or whitespace.
        body = json.dumps(json.loads(self.commit_body()), sort_keys=True, indent=2)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=1", (body,))
        other = self.open()
        self.assertEqual(other.history(), original)
        self.assertEqual(other.at().get(product).fields["price"], 10)
        self.assertEqual(other.effects()[0].intent.id, effect)
        self.assertEqual(other.effects()[0].status, "pending")
        self.assertEqual(self.commit_body(), body)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_missing_effect_index_rejected(self):
        self.effect()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM effects")
        with self.assertRaises(StorageError):
            self.open()

    def test_load_streams_journal_and_effect_index(self):
        key = self.create(price=10)
        for i in range(1, 41):
            with self.live.transaction(action="price") as tx:
                tx.update(key, price=10 + i)
                if i % 10 == 0:
                    tx.effect("notify", number=i)
        original = self.live.history()
        statuses = self.live.effects()
        connect = sqlite3.connect

        class StreamingCursor(sqlite3.Cursor):
            def execute(self, sql, parameters=()):
                self.streaming = sql.startswith(("SELECT revision, commit_id, body FROM commits",
                                                "SELECT id, revision, status FROM effects"))
                return super().execute(sql, parameters)

            def fetchall(self):
                if self.streaming:
                    raise AssertionError("Journal and effect rows must be streamed")
                return super().fetchall()

        class StreamingConnection(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                return self.cursor(factory=StreamingCursor).execute(sql, parameters)

        def instrumented_connect(*args, **kwargs):
            return connect(*args, factory=StreamingConnection, **kwargs)

        with patch("rtnq.storage.sqlite3.connect", side_effect=instrumented_connect):
            opened = self.open()
        self.assertEqual(opened.history(), original)
        self.assertEqual(opened.effects(), statuses)
        self.assertEqual(opened.at(revision=21).get(key).fields["price"], 30)
        self.assertEqual(opened.at().get(key).fields["price"], 50)

    def test_streamed_load_uses_one_snapshot_for_journal_and_effect_index(self):
        # WAL allows a concurrent writer while the reader holds its snapshot.
        # This is a test fixture choice, not a runtime journal-mode change.
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        key = self.create(price=10)
        first_effect = self.effect()
        before = self.live.history()
        decode = SQLiteStore._decode
        advanced = False

        def decode_and_advance(body, **kwargs):
            nonlocal advanced
            if not advanced:
                advanced = True
                with self.live.transaction(action="concurrent") as tx:
                    tx.update(key, price=20)
                    tx.effect("notify", message="later")
            return decode(body, **kwargs)

        with patch.object(SQLiteStore, "_decode", side_effect=decode_and_advance):
            snapshot = self.open()
        self.assertTrue(advanced)
        self.assertEqual(snapshot.history(), before)
        self.assertEqual(snapshot.at().get(key).fields["price"], 10)
        # Public effects() reads current persisted statuses but only returns
        # intents belonging to this handle's own committed snapshot.
        self.assertEqual([e.intent.id for e in snapshot.effects()], [first_effect])
        latest = self.open()
        self.assertEqual(latest.revision, 3)
        self.assertEqual(latest.at().get(key).fields["price"], 20)
        self.assertEqual(len(latest.effects()), 2)

    def test_load_shares_immutable_values_but_not_mutable_data(self):
        key = self.create(price=10, tags=["same"], info={"label": "repeated value"})
        for i in range(3):
            with self.live.transaction(action="repeat.action",
                                       inputs={"record_id": key, "label": "repeated value"}) as tx:
                tx.update(key, price=11 + i, tags=["same"], info={"label": "repeated value"})
        expected = self.live.history()
        reopened = self.open()
        self.assertEqual(reopened.history(), expected)
        # Inspect only private runtime-owned objects for the optimization.
        first, second = reopened._commits[1:3]
        self.assertIs(first.timeline_id, second.timeline_id)
        self.assertIs(first.action_id, second.action_id)
        self.assertIs(first.inputs["record_id"], second.inputs["record_id"])
        self.assertIs(first.recorded_at, first.effective_at)
        self.assertIs(first.changes[0].record.model, second.changes[0].record.model)
        self.assertIs(first.changes[0].record.id, second.changes[0].record.id)
        self.assertIsNot(first.inputs, second.inputs)
        self.assertIsNot(first.changes[0].record.fields, second.changes[0].record.fields)
        self.assertIsNot(first.changes[0].record.fields["tags"], second.changes[0].record.fields["tags"])
        detached = reopened.history(after=1, through=2)[0]
        detached.inputs["label"] = "changed"
        detached.changes[0].record.fields["tags"].append("changed")
        self.assertEqual(reopened.history(), expected)

    def test_late_corruption_rejects_stream_and_releases_read_transaction(self):
        key = self.create(price=10)
        with self.live.transaction() as tx:
            tx.update(key, price=20)
        with closing(sqlite3.connect(self.path)) as db, db:
            body = db.execute("SELECT body FROM commits WHERE revision=2").fetchone()[0]
            db.execute("UPDATE commits SET body='{}' WHERE revision=2")
        with self.assertRaises(StorageError):
            self.open()
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("UPDATE commits SET body=? WHERE revision=2", (body,))
        self.assertEqual(self.open().at().get(key).fields["price"], 20)

    def test_clock_regression_after_reopen(self):
        self.create(price=10)
        old = Timeline(database=self.path, clock=lambda: datetime(2020, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(ValidationError):
            with old.transaction() as tx:
                tx.create("Product")
        self.assertEqual(self.open().revision, 1)


if __name__ == "__main__":
    unittest.main()
