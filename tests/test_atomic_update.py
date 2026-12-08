"""DX08: one explicit multi-field update in the selected temporal view."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import (App, RuleViolation, ScenarioClosed, TransactionError,
                  ValidationError, derived, field, model, require)


STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class AtomicUpdateTests(unittest.TestCase):
    def configured(self, path=None, *, existing=False):
        app = App("Store", database=path, clock=lambda: STAMP,
                  database_mode="existing" if existing else "open_or_create")
        Product = model("Product", price=field(100, min=0), quantity=field(10, min=0),
                        name="", tags=[], update="", instance="", self=0,
                        total=derived(lambda p: p.price * p.quantity)).strict()

        @Product.validate
        def check(p):
            require(p.price * p.quantity <= 10000, "Inventory value too high")

        app.register(Product)

        @app.action_ref("reprice", "1")
        def reprice(ctx, product_id, price, quantity):
            row = ctx.require_record(Product, product_id)
            ctx.update(row, price=price, quantity=quantity)
            return row.total

        return app, Product, reprice

    def test_one_revision_one_change_and_field_names(self):
        app, Product, _ = self.configured()
        p = app.create(Product, name="Laptop")
        tags = ["new"]
        self.assertIsNone(app.update(p, price=150, quantity=20, name="Pro",
                                     tags=tags, update="field", instance="value", self=4))
        tags.append("ignored")
        self.assertEqual((p.price, p.quantity, p.name, p.total), (150, 20, "Pro", 3000))
        self.assertEqual((p.tags, p.update, p.instance, p.self),
                         (["new"], "field", "value", 4))
        self.assertEqual(app.timeline.revision, 2)
        commit = app.timeline.history()[-1]
        self.assertEqual(commit.action_id, "model.update")
        self.assertEqual(len(commit.changes), 1)
        self.assertEqual(commit.changes[0].kind, "update")
        self.assertEqual(app.at(revision=1).get(Product, p.id).price, 100)

    def test_final_state_validation_and_failed_updates(self):
        app, Product, _ = self.configured()
        p = app.create(Product, price=100, quantity=100)
        # Setting price alone fails the invariant; both together succeed.
        with self.assertRaises(RuleViolation):
            p.price = 200
        app.update(p, price=200, quantity=50)
        before = app.timeline.history()
        for fields in ({"price": -1, "quantity": 1}, {"price": True},
                       {"price": 201}, {"quantity": 51}):
            with self.subTest(fields=fields), self.assertRaises(RuleViolation):
                app.update(p, **fields)
            self.assertEqual(app.timeline.history(), before)
            self.assertEqual((p.price, p.quantity), (200, 50))
        for fields in ({}, {"unknown": 1}, {"total": 0}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                app.update(p, **fields)
        self.assertEqual(app.timeline.history(), before)

    def test_view_ownership_readonly_and_closed(self):
        app, Product, _ = self.configured()
        p = app.create(Product)
        other, Other, _ = self.configured()
        q = other.create(Other)
        past = app.at()
        old = past.get(Product, p.id)
        for instance in (Product(), q, old, app.query(Product).one(), None):
            with self.assertRaises(ValidationError):
                app.update(instance, price=10)
        with self.assertRaises(TransactionError):
            past.update(old, price=10)
        with app.scenario() as branch:
            trial = branch.get(Product, p.id)
            with self.assertRaises(ValidationError):
                branch.update(p, price=10)
            branch.update(trial, price=200, quantity=5)
            self.assertEqual(trial.total, 1000)
        with self.assertRaises(ScenarioClosed):
            branch.update(trial, price=10)
        self.assertEqual((p.price, p.quantity), (100, 10))
        app.delete(p)
        with self.assertRaises(KeyError):
            app.update(p, price=10)

    def test_outer_transaction_staged_values_and_rollback(self):
        app, Product, _ = self.configured()
        p = app.create(Product)
        before = app.timeline.history()
        with self.assertRaises(RuleViolation):
            with app.transaction():
                app.update(p, price=1000, quantity=100)
                self.assertEqual(p.total, 100000)
        self.assertEqual(app.timeline.history(), before)
        with app.transaction():
            app.update(p, price=1000, quantity=100)
            app.update(p, quantity=5)
            self.assertEqual(p.total, 5000)
        self.assertEqual(app.timeline.revision, 2)
        self.assertEqual(len(app.timeline.history()[-1].changes), 2)
        self.assertEqual(p.total, 5000)

    def test_action_context_lifetime(self):
        app, Product, _ = self.configured()
        p = app.create(Product)
        contexts = []

        @app.action_ref("change", "1")
        def change(ctx, product_id):
            contexts.append(ctx)
            row = ctx.get(Product, product_id)
            ctx.update(row, price=120, quantity=5)
            return row.total

        self.assertEqual(app.run(change, product_id=p.id), 600)
        self.assertEqual(len(app.timeline.history()[-1].changes), 1)
        with self.assertRaises(TransactionError):
            contexts[0].update(p, price=10)
        self.assertEqual(p.price, 120)

    def test_four_modes_and_sqlite_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite"
            app, Product, reprice = self.configured(path)
            p = app.create(Product, price=100, quantity=10)
            self.assertEqual(app.run(reprice, product_id=p.id, price=150, quantity=20), 3000)
            self.assertEqual(app.replay(revision=2).result, 3000)
            preview = app.simulate(reprice, product_id=p.id, price=200, quantity=10)
            self.assertEqual(preview.result, 2000)
            self.assertEqual(p.total, 3000)
            plan = app.correct(revision=1, model=Product, record_id=p.id,
                               changes={"name": "Corrected"}, actor="test", reason="Correction")
            self.assertEqual(plan.at().get(Product, p.id).name, "Corrected")
            self.assertEqual(plan.at().get(Product, p.id).total, 3000)
            plan.commit()
            reopened, Product2, ref = self.configured(path, existing=True)
            self.assertEqual(reopened.get(Product2, p.id).name, "Corrected")
            self.assertEqual(reopened.replay(revision=2).result, 3000)
            self.assertEqual(reopened.simulate(ref, product_id=p.id,
                                               price=100, quantity=1).result, 100)
            self.assertEqual(reopened.get(Product2, p.id).total, 3000)


if __name__ == "__main__":
    unittest.main()
