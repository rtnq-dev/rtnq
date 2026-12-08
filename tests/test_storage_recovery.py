"""VS02: deterministic process-crash boundaries and SQLite backup recovery.

Only disposable databases and synthetic data. os._exit bypasses Python
cleanup; these tests do not emulate OS/storage hardware power loss.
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

from rtnq import Timeline, EffectDispatchError

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)

# Instrument the actual SQLite connection used by the runtime, after opening.
# No production code or persistence format changes are needed for fault injection.
CRASH_WORKER = """
import os
import sqlite3
import sys
from datetime import datetime, timezone
from rtnq import Timeline

path, key, phase = sys.argv[1:]
live = Timeline(database=path, database_mode="existing",
                clock=lambda: datetime(2026, 11, 29, tzinfo=timezone.utc))
original_connect = sqlite3.connect

class CrashConnection(sqlite3.Connection):
    append_transaction = False

    def execute(self, sql, parameters=()):
        if sql.startswith("INSERT INTO commits"):
            self.append_transaction = True
            if phase == "before_commit_row":
                os._exit(73)
            result = super().execute(sql, parameters)
            if phase == "after_commit_row":
                os._exit(73)
            return result
        return super().execute(sql, parameters)

    def executemany(self, sql, parameters):
        result = super().executemany(sql, parameters)
        if self.append_transaction and phase == "after_effect_rows":
            os._exit(73)
        return result

    def commit(self):
        result = super().commit()
        if self.append_transaction and phase == "after_durable_commit":
            os._exit(73)
        return result

def connect(*args, **kwargs):
    return original_connect(*args, factory=CrashConnection, **kwargs)

sqlite3.connect = connect
with live.transaction(action="sale", inputs={"request": "synthetic-1"}) as tx:
    tx.update(key, stock=7)
    tx.create("Order", quantity=3, product_id=key)
    tx.effect("notify", request="synthetic-1")
    tx.effect("audit", request="synthetic-1")
# A missed injection must fail the parent test, not appear as a pass.
sys.exit(99)
"""


class StorageRecoveryTests(unittest.TestCase):
    def open(self, path):
        return Timeline(database=path, database_mode="existing", clock=lambda: STAMP)

    def test_abrupt_exit_at_commit_boundaries(self):
        phases = ("before_commit_row", "after_commit_row", "after_effect_rows",
                  "after_durable_commit")
        for phase in phases:
            with self.subTest(phase=phase), TemporaryDirectory() as folder:
                path = Path(folder) / "recovery.sqlite3"
                original = Timeline(database=path, clock=lambda: STAMP)
                with original.transaction(action="seed") as tx:
                    key = tx.create("Product", stock=10)
                    old_effect = tx.effect("seed.audit", label="existing")
                initial_history = original.history()
                result = subprocess.run(
                    [sys.executable, "-c", CRASH_WORKER, str(path), key, phase],
                    capture_output=True, text=True, timeout=20, env=os.environ.copy(),
                )
                self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                opened = self.open(path)
                durable = phase == "after_durable_commit"
                self.assertEqual(opened.id, original.id)
                self.assertEqual(opened.revision, 2 if durable else 1)
                self.assertEqual(opened.history(through=1), initial_history)
                self.assertEqual(opened.at(revision=1).get(key).fields["stock"], 10)
                self.assertEqual(opened.at().get(key).fields["stock"], 7 if durable else 10)
                orders = opened.at().all("Order")
                effects = opened.effects()
                self.assertEqual(len(orders), int(durable))
                self.assertEqual(len(effects), 3 if durable else 1)
                self.assertEqual(effects[0].intent.id, old_effect)
                self.assertTrue(all(e.status == "pending" for e in effects))
                if durable:
                    self.assertEqual(orders[0].fields, {"quantity": 3, "product_id": key})
                    self.assertEqual(opened.history(after=1)[0].inputs["request"], "synthetic-1")
                    self.assertEqual([e.intent.name for e in effects[1:]], ["notify", "audit"])
                    self.assertEqual([e.revision for e in effects[1:]], [2, 2])
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                # Recovery is not just readable: the next transaction can commit.
                with opened.transaction(action="after.recovery") as tx:
                    tx.update(key, stock=6)
                self.assertEqual(self.open(path).revision, 3 if durable else 2)
                self.assertEqual(self.open(path).at().get(key).fields["stock"], 6)

    def test_backup_restore_preserves_history_and_effect_status(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "source.sqlite3"
            restored = Path(folder) / "restored.sqlite3"
            original = Timeline(database=source, clock=lambda: STAMP)
            with original.transaction(action="seed") as tx:
                key = tx.create("Product", price=10)
                sent = tx.effect("notify", order="one")
                pending = tx.effect("notify", order="two")
            original.register_effect("notify", lambda intent: None)
            original.dispatch(sent)
            with original.transaction(action="price") as tx:
                tx.update(key, price=20)
            expected_history = original.history()
            expected_effects = original.effects()
            # Standard SQLite consistent backup API, not a raw file copy.
            with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(restored)) as dst:
                src.backup(dst)
            with original.transaction(action="later") as tx:
                tx.update(key, price=30)
            recovered = self.open(restored)
            self.assertEqual(recovered.id, original.id)
            self.assertEqual(recovered.revision, 2)
            self.assertEqual(recovered.history(), expected_history)
            self.assertEqual(recovered.effects(), expected_effects)
            self.assertEqual(recovered.at(revision=1).get(key).fields["price"], 10)
            self.assertEqual(recovered.at().get(key).fields["price"], 20)
            self.assertEqual(self.open(source).at().get(key).fields["price"], 30)
            calls = []
            recovered.register_effect("notify", calls.append)
            with self.assertRaises(EffectDispatchError):
                recovered.dispatch(sent)
            self.assertEqual(calls, [])
            self.assertEqual(next(e.status for e in recovered.effects() if e.intent.id == pending),
                             "pending")
            # No pending effects are dispatched during restore. Never dispatch
            # from both copies of a real timeline.
            with recovered.transaction(action="restore.test") as tx:
                tx.update(key, price=25)
            self.assertEqual(self.open(restored).at().get(key).fields["price"], 25)
            self.assertEqual(self.open(source).at().get(key).fields["price"], 30)


if __name__ == "__main__":
    unittest.main()
