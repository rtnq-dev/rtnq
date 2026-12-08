"""M05c: abrupt process exit around actual epoch publication paths."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import sqlite3
import subprocess
import sys
import unittest

from rtnq import App, SchemaManifest, StorageError, Timeline, field, model
from rtnq._epoch_execution import _EpochLive
from rtnq._storage_evolution import _enroll, _prepare_migration, _inspect_epochs

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


def configure(version, database=None):
    app = App("Store", database=database, clock=lambda: STAMP)
    fields = {"stock": field(0, min=0)}
    if version == "2":
        fields["currency"] = "EUR"
    product = model("Product", **fields).strict().version(version)
    app.register(product)

    @app.action_ref("adjust", "1")
    def adjust(ctx, key, amount):
        row = ctx.require_record(product, key)
        row.stock += amount
        return row.stock

    return app, product, SchemaManifest(product, build_id="fixture-" + version,
                                       actions=[adjust])


def fixture(path):
    app, product, manifest = configure("1", path)
    key = app.create(product, stock=10).id
    _enroll(app, manifest, reason="fixture", actor="test")
    old, _, m1 = configure("1")
    new, product2, m2 = configure("2")
    live = _EpochLive(path, [(m1, old)], clock=lambda: STAMP)
    live.run("adjust", "1", key=key, amount=3)
    _prepare_migration(path, m2, product2, reason="fixture", actor="test").apply(recorded_at=STAMP)
    live = _EpochLive(path, [(m1, old), (m2, new)], clock=lambda: STAMP)
    live.run("adjust", "1", key=key, amount=4)
    live.run("adjust", "1", key=key, amount=2)
    return key


def reopen(path):
    old, _, m1 = configure("1")
    new, product, m2 = configure("2")
    return _EpochLive(path, [(m1, old), (m2, new)], clock=lambda: STAMP), product


def worker(path, key, operation, phase):
    live, product = reopen(path)
    if operation == "scenario":
        branch = live.fork(clock=lambda: STAMP)
        branch.run("adjust", "1", key=key, amount=7)
        branch.run("adjust", "1", key=key, amount=8)
        publish = lambda: live.apply_scenario(branch)
    elif operation == "correction":
        plan = live.correct(revision=5, model=product, record_id=key,
                            changes={"stock": 30}, reason="fixture", actor="test")
        publish = plan.commit
    else:
        publish = lambda: live.run("adjust", "1", key=key, amount=5)

    connect = sqlite3.connect

    class CrashConnection(sqlite3.Connection):
        publication = False
        def execute(self, sql, parameters=()):
            result = super().execute(sql, parameters)
            if sql.startswith("INSERT INTO commits"):
                self.publication = True
                if phase == "after_insert":
                    os._exit(73)
            return result

        def commit(self):
            result = super().commit()
            if self.publication and phase == "after_commit":
                os._exit(73)
            return result

    sqlite3.connect = lambda *a, **kw: connect(*a, factory=CrashConnection, **kw)
    publish()
    sys.exit(99)


def raw(path):
    with closing(sqlite3.connect(path)) as db:
        return (db.execute("PRAGMA user_version").fetchone(),
                db.execute("SELECT * FROM commits ORDER BY revision").fetchall(),
                db.execute("SELECT * FROM effects ORDER BY id").fetchall())


class EpochRecoveryTests(unittest.TestCase):
    def test_actual_publication_crash_matrix(self):
        for operation, expected, action in (
            ("live", 24, "action:adjust"),
            ("scenario", 34, "scenario.commit"),
            ("correction", 32, "correction.apply"),
        ):
            for phase in ("after_insert", "after_commit"):
                with self.subTest(operation=operation, phase=phase), TemporaryDirectory() as folder:
                    path = Path(folder) / "fixture.sqlite3"
                    key = fixture(path)
                    before = raw(path)
                    result = subprocess.run(
                        [sys.executable, __file__, "worker", str(path), key, operation, phase],
                        capture_output=True, text=True, timeout=30, env=os.environ.copy(),
                    )
                    self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                    durable = phase == "after_commit"
                    after = raw(path)
                    self.assertEqual(after[0], (2,))
                    self.assertEqual(after[1][:len(before[1])], before[1])
                    self.assertEqual(len(after[1]), 6 + int(durable))
                    self.assertEqual(after[2], before[2])
                    live, product = reopen(path)
                    self.assertEqual(live.revision, 6 + int(durable))
                    self.assertEqual(live.at().get(product, key).stock, expected if durable else 19)
                    self.assertEqual(live.raw_at(revision=6).get(key).fields["stock"], 19)
                    self.assertEqual(live.replay(revision=3).result, 13)
                    self.assertEqual(live.replay(revision=5).result, 17)
                    self.assertEqual(live.replay(revision=6).result, 19)
                    commits, _, epochs = _inspect_epochs(path)
                    self.assertEqual(len(epochs), 2)
                    if durable:
                        self.assertEqual(commits[-1].action_id, action)
                        self.assertEqual(commits[-1].inputs["epoch_digest"], epochs[-1][1])
                    with closing(sqlite3.connect(path)) as db:
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    live.run("adjust", "1", key=key, amount=1)
                    self.assertEqual(reopen(path)[0].raw_at().get(key).fields["stock"],
                                     (expected if durable else 19) + 1)
                    with self.assertRaises(StorageError):
                        Timeline(database=path)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "worker":
        worker(*sys.argv[2:])
    else:
        unittest.main()
