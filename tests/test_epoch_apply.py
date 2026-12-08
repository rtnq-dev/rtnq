"""M05b.2: state-only epoch scenario and correction publication."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest

from rtnq import (App, CorrectionClosed, CorrectionUnavailable, EffectNotAllowed, ReplayMismatch,
                  RevisionConflict, RuleViolation, SchemaManifest, StorageConflict,
                  StorageError, ValidationError, field, model)
from rtnq._epoch_execution import _EpochExecution, _EpochLive
from rtnq._storage_evolution import _enroll, _inspect_epochs, _prepare_migration

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class EpochApplyTests(unittest.TestCase):
    def configure(self, version, database=None):
        app = App("Store", database=database, clock=lambda: STAMP)
        fields = {"stock": field(0, min=0)}
        if version == "2":
            fields["currency"] = "EUR"
        product = model("Product", **fields).strict().version(version)
        app.register(product)

        @app.action_ref("adjust", "1")
        def adjust(ctx, key, amount):
            self.calls.append(amount)
            row = ctx.require_record(product, key)
            row.stock += amount
            return row.stock

        @app.action_ref("notify", "1")
        def notify(ctx):
            ctx.effect("notify")

        manifest = SchemaManifest(product, build_id="build-" + version,
                                  actions=[adjust, notify])
        return app, product, manifest

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"
        self.calls = []
        app, product, manifest = self.configure("1", self.path)
        self.key = app.create(product, stock=10).id
        _enroll(app, manifest, reason="fixture", actor="test")
        self.old, self.product1, self.m1 = self.configure("1")
        self.new, self.product2, self.m2 = self.configure("2")

    def reader(self, migrated=False):
        bindings = [(self.m1, self.old)]
        if migrated:
            bindings.append((self.m2, self.new))
        return _EpochLive(self.path, bindings, clock=lambda: STAMP)

    def raw(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT revision, commit_id, body FROM commits ORDER BY revision").fetchall()

    def migrate(self):
        return _prepare_migration(self.path, self.m2, self.product2,
                                  reason="currency", actor="test").apply(recorded_at=STAMP)

    def test_scenario_apply_and_reopen(self):
        live = self.reader()
        branch = live.fork(clock=lambda: STAMP)
        before = self.raw()
        branch.run("adjust", "1", key=self.key, amount=3)
        branch.run("adjust", "1", key=self.key, amount=4)
        self.assertEqual(self.raw(), before)
        self.assertEqual(live.at().get(self.product1, self.key).stock, 10)
        self.assertEqual(live.apply_scenario(branch), 3)
        self.assertEqual(branch.status, "committed")
        self.assertEqual(self.raw()[:-1], before)
        commits, head, _ = _inspect_epochs(self.path)
        self.assertEqual(commits[-1].inputs["epoch_digest"], self.m1.digest)
        self.assertEqual(len(commits[-1].inputs["action_trace"]), 2)
        self.assertEqual(head.get(self.key).fields["stock"], 17)
        self.assertEqual(self.reader().at().get(self.product1, self.key).stock, 17)

    def test_reject_stale_foreign_manual_and_effectful_branches(self):
        live = self.reader()
        stale = live.fork(clock=lambda: STAMP)
        stale.run("adjust", "1", key=self.key, amount=1)
        live.run("adjust", "1", key=self.key, amount=2)
        before = self.raw()
        with self.assertRaises(RevisionConflict):
            live.apply_scenario(stale)
        foreign = self.reader().fork(clock=lambda: STAMP)
        with self.assertRaises(ValidationError):
            live.apply_scenario(foreign)
        manual = live.fork(clock=lambda: STAMP)
        manual.get(self.product1, self.key).stock = 99
        with self.assertRaises(ValidationError):
            live.apply_scenario(manual)
        effect = live.fork(clock=lambda: STAMP)
        effect.run("notify", "1")
        with self.assertRaises(EffectNotAllowed):
            live.apply_scenario(effect)
        self.assertEqual(self.raw(), before)

    def test_forged_action_label_cannot_publish_scenario(self):
        live = self.reader()
        branch = live.fork(clock=lambda: STAMP)
        before = self.raw()
        with branch.transaction(action="action:adjust", version="1",
                                inputs={"arguments": {"key": self.key, "amount": 1},
                                        "result": 999}):
            branch.get(self.product1, self.key).stock = 999
        with self.assertRaises(ReplayMismatch):
            live.apply_scenario(branch)
        self.assertEqual(self.raw(), before)
        self.assertEqual(branch.status, "open")

    def test_correction_preview_apply_and_preserve_history(self):
        live = self.reader()
        live.run("adjust", "1", key=self.key, amount=3)
        live.run("adjust", "1", key=self.key, amount=4)
        before = self.raw()
        plan = live.correct(revision=3, model=self.product1, record_id=self.key,
                            changes={"stock": 20}, reason="fixture", actor="test")
        self.assertEqual(plan.at(revision=3).get(self.product1, self.key).stock, 20)
        self.assertEqual(plan.at().get(self.product1, self.key).stock, 24)
        self.assertEqual(plan.compare().steps[0].corrected_result, 24)
        self.assertEqual(live.at().get(self.product1, self.key).stock, 17)
        self.assertEqual(self.raw(), before)
        self.assertEqual(plan.commit(), 5)
        self.assertEqual(self.raw()[:-1], before)
        self.assertEqual(plan.status, "committed")
        reopened = self.reader()
        self.assertEqual(reopened.at().get(self.product1, self.key).stock, 24)
        self.assertEqual(reopened.at(revision=4).get(self.product1, self.key).stock, 17)
        with self.assertRaises(CorrectionClosed):
            plan.compare()

    def test_correction_guards_and_stale_plan(self):
        live = self.reader()
        live.run("adjust", "1", key=self.key, amount=3)
        live.run("adjust", "1", key=self.key, amount=4)
        def prepare(revision, stock):
            return live.correct(revision=revision, model=self.product1, record_id=self.key,
                                changes={"stock": stock}, reason="test", actor="test")
        before = self.raw()
        with self.assertRaises(CorrectionUnavailable):
            prepare(2, 20)
        with self.assertRaises(RuleViolation):
            prepare(3, -1)
        self.assertEqual(self.raw(), before)
        plan = prepare(3, 20)
        live.run("adjust", "1", key=self.key, amount=1)
        with self.assertRaises(RevisionConflict):
            plan.commit()
        plan.discard()
        self.assertEqual(plan.status, "discarded")

    def test_migration_boundary_and_same_new_epoch(self):
        live = self.reader()
        live.run("adjust", "1", key=self.key, amount=3)
        old_branch = live.fork(clock=lambda: STAMP)
        old_branch.run("adjust", "1", key=self.key, amount=1)
        self.migrate()
        with self.assertRaises(StorageConflict):
            live.apply_scenario(old_branch)
        new = self.reader(migrated=True)
        new.run("adjust", "1", key=self.key, amount=2)
        self.calls.clear()
        with self.assertRaises(CorrectionUnavailable):
            new.correct(revision=3, model=self.product2, record_id=self.key,
                        changes={"stock": 30}, reason="test", actor="test")
        self.assertEqual(self.calls, [])
        plan = new.correct(revision=5, model=self.product2, record_id=self.key,
                           changes={"stock": 30}, reason="test", actor="test")
        plan.commit()
        self.assertEqual(self.reader(migrated=True).at().get(self.product2, self.key).stock, 30)

    def test_reopen_rejects_inconsistent_scenario_trace_and_correction_metadata(self):
        live = self.reader()
        live.run("adjust", "1", key=self.key, amount=1)
        plan = live.correct(revision=3, model=self.product1, record_id=self.key,
                            changes={"stock": 30}, reason="test", actor="test")
        plan.commit()
        branch = live.fork(clock=lambda: STAMP)
        branch.run("adjust", "1", key=self.key, amount=2)
        live.apply_scenario(branch)
        for revision in (4, 5):
            original = self.raw()[revision - 1][2]
            data = json.loads(original)
            if revision == 4:
                data["inputs"]["target_revision"] = 2
            else:
                data["changes"][0]["record"]["fields"]["stock"] = 999
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE commits SET body=? WHERE revision=?", (json.dumps(data), revision))
            with self.subTest(revision=revision), self.assertRaises(StorageError):
                self.reader()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE commits SET body=? WHERE revision=?", (original, revision))
        self.assertEqual(self.reader().at().get(self.product1, self.key).stock, 32)

    def test_correction_rejects_scenario_suffix_without_callbacks(self):
        live = self.reader()
        live.run("adjust", "1", key=self.key, amount=1)
        branch = live.fork(clock=lambda: STAMP)
        branch.run("adjust", "1", key=self.key, amount=2)
        live.apply_scenario(branch)
        self.calls.clear()
        with self.assertRaises(CorrectionUnavailable):
            live.correct(revision=3, model=self.product1, record_id=self.key,
                         changes={"stock": 30}, reason="test", actor="test")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
