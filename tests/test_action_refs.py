"""DX02: explicit action identities preserve temporal execution semantics."""
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (ActionRef, App, TransactionError, ValidationError,
                  VersionUnavailable, model)

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class ActionReferenceTests(unittest.TestCase):
    def configured(self, database=None):
        app = App("Store", database=database, clock=lambda: self.now)
        product = model("Product", stock=10)
        app.register(product)

        @app.action_ref("sell", "1")
        def sell(ctx, product_id, quantity):
            row = ctx.get(product, product_id)
            row.stock -= quantity
            return row.stock

        @app.action("sell", "2")
        def sell_v2(ctx, product_id, quantity):
            row = ctx.get(product, product_id)
            row.stock -= quantity * 2
            return row.stock

        return app, product, sell, sell_v2

    def setUp(self):
        self.now = STAMP

    def test_identity_is_immutable_noncallable_and_validated(self):
        app, product, sell, legacy = self.configured()
        self.assertEqual(sell, ActionRef("sell", "1"))
        self.assertEqual((sell.name, sell.version), ("sell", "1"))
        self.assertFalse(callable(sell))
        self.assertTrue(callable(legacy))
        with self.assertRaises(FrozenInstanceError):
            sell.version = "2"
        for name, version in (("", "1"), ("sell", ""), ("sell", 1)):
            with self.subTest(name=name, version=version), self.assertRaises(ValidationError):
                ActionRef(name, version)
        with self.assertRaises(TypeError):
            sell(product_id="x", quantity=1)
        self.assertEqual(app.timeline.revision, 0)

    def test_four_modes_and_reopen_keep_the_same_journal_identity(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            app, product, sell, _ = self.configured(path)
            row = app.create(product)
            self.assertEqual(app.run(sell, product_id=row.id, quantity=2), 8)
            original = app.timeline.history()
            commit = original[-1]
            self.assertEqual((commit.action_id, commit.action_version), ("action:sell", "1"))
            self.assertEqual(commit.inputs, {"arguments": {"product_id": row.id, "quantity": 2},
                                             "result": 8})
            self.assertEqual(app.replay(revision=2).result, 8)
            branch = app.fork(clock=lambda: self.now)
            self.assertEqual(branch.run(sell, product_id=row.id, quantity=3), 5)
            self.assertEqual(row.stock, 8)
            branch.discard()
            plan = app.correct(revision=1, model=product, record_id=row.id,
                               changes={"stock": 20}, actor="test", reason="Synthetic")
            self.assertEqual(plan.at().get(product, row.id).stock, 18)
            plan.discard()
            self.assertEqual(app.timeline.history(), original)
            reopened, product2, ref, _ = self.configured(path)
            self.assertEqual(ref, sell)
            self.assertEqual(reopened.replay(revision=2).result, 8)
            self.assertEqual(reopened.run(sell, product_id=row.id, quantity=1), 7)
            self.assertEqual(reopened.run("sell", "2", product_id=row.id, quantity=2), 3)
            self.assertEqual(reopened.get(product2, row.id).stock, 3)

    def test_reference_resolves_selected_registry_not_original_callback(self):
        first, _, ref, _ = self.configured()
        second = App("Other", clock=lambda: self.now)
        with self.assertRaises(VersionUnavailable):
            second.run(ref)
        @second.action("sell", "1")
        def another(ctx):
            return "second"
        self.assertEqual(second.run(ref), "second")
        self.assertEqual(first.timeline.revision, 0)
        branch = second.fork()
        @second.action_ref("sell", "3")
        def newer(ctx):
            return "new"
        with self.assertRaises(VersionUnavailable):
            branch.run(newer)
        branch.discard()
        self.assertEqual(second.run(newer), "new")

    def test_explicit_version_and_input_names(self):
        app = App("Store", clock=lambda: self.now)
        @app.action_ref("echo", "1")
        def echo(ctx, name, version):
            return [name, version]
        self.assertEqual(app.run(echo, name="input", version="value"), ["input", "value"])
        self.assertEqual(app.run("echo", "1", name="input", version="value"), ["input", "value"])
        before = app.timeline.history()
        for args in ((echo, "1"), (echo, None), ("echo",), ("echo", None)):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                app.run(*args)
        with self.assertRaises(VersionUnavailable):
            app.run(ActionRef("echo", "2"))
        self.assertEqual(app.timeline.history(), before)

    def test_schedule_reference_uses_existing_persisted_format(self):
        app, product, ref, _ = self.configured()
        row = app.create(product)
        due = STAMP + timedelta(seconds=1)
        job = app.schedule(ref, at=due, inputs={"product_id": row.id, "quantity": 2})
        self.assertEqual((job.name, job.version), ("sell", "1"))
        self.assertEqual(app.timeline.history()[-1].inputs["name"], "sell")
        self.assertEqual(app.timeline.history()[-1].inputs["version"], "1")
        preview = app.simulate_schedule(until=due)
        self.assertEqual(preview.runs[0].result, 8)
        self.assertEqual(row.stock, 10)
        self.now = due
        run, = app.run_due()
        self.assertEqual(run.result, 8)
        self.assertEqual(app.replay(revision=run.revision).result, 8)
        with self.assertRaises(ValidationError):
            app.schedule(ref, version="1", at=due)
        with self.assertRaises(ValidationError):
            app.schedule("sell", at=due)
        self.assertEqual(app.run_due(), ())

    def test_duplicate_and_transaction_guards(self):
        app, _, ref, _ = self.configured()
        with self.assertRaises(ValidationError):
            app.action_ref(ref.name, ref.version)(lambda ctx: None)
        with app.transaction():
            with self.assertRaises(TransactionError):
                app.action_ref("another", "1")(lambda ctx: None)
        with self.assertRaises(VersionUnavailable):
            app.run(ActionRef("another", "1"))
        self.assertEqual(app.timeline.revision, 0)


if __name__ == "__main__":
    unittest.main()
