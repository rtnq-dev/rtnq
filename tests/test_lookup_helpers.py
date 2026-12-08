"""DX03: required records and exactly-one detached queries."""
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (App, QueryError, RuleViolation, ScenarioClosed, TransactionError,
                  ValidationError, model)

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class LookupTests(unittest.TestCase):
    def configured(self, path=None):
        app = App("Store", database=path, clock=lambda: STAMP)
        product = model("Product", sku="", stock=0, tags=[])
        other = model("Other", sku="")
        app.register_models(product, other)
        return app, product, other

    def test_one_requires_exact_cardinality_and_is_detached(self):
        app, product, _ = self.configured()
        with self.assertRaisesRegex(QueryError, "found 0"):
            app.query(product).one()
        first = app.create(product, sku="A", stock=10, tags=["original"])
        captured = app.query(product)
        row = captured.one()
        self.assertEqual(row.id, first.id)
        app.create(product, sku="B", stock=20)
        with self.assertRaisesRegex(QueryError, "found 2"):
            app.query(product).one()
        self.assertEqual(app.query(product).where(lambda p: p.sku == "A").one().id, first.id)
        first.stock = 99
        row.tags.append("ignored")
        self.assertEqual((row.stock, row.tags), (10, ["original"]))
        with self.assertRaises(AttributeError):
            row.stock = 0
        self.assertEqual(captured.one().stock, 10)
        self.assertEqual(first.stock, 99)

    def test_required_record_distinguishes_missing_wrong_model_and_bad_id(self):
        app, product, other = self.configured()
        item = app.create(product, sku="A", stock=10)
        wrong = app.create(other, sku="B")
        bound = app.require_record(product, item.id)
        bound.stock = 12
        self.assertEqual(item.stock, 12)
        before = app.timeline.history()
        with self.assertRaisesRegex(RuleViolation, "Product not found"):
            app.require_record(product, "missing")
        with self.assertRaises(KeyError):
            app.get(product, "missing")
        for definition, identity in ((product, wrong.id), (model("Unregistered"), item.id),
                                     (product, None), (product, ""), (product, [])):
            with self.subTest(identity=identity), self.assertRaises(ValidationError) as error:
                app.require_record(definition, identity)
            self.assertNotIsInstance(error.exception, RuleViolation)
        self.assertEqual(app.timeline.history(), before)

    def test_snapshot_and_scenario_bind_to_selected_view(self):
        app, product, _ = self.configured()
        item = app.create(product, stock=10)
        historical = app.at()
        item.stock = 20
        past = historical.require_record(product, item.id)
        self.assertEqual(past.stock, 10)
        with self.assertRaises(TransactionError):
            past.stock = 1
        branch = app.fork(clock=lambda: STAMP)
        trial = branch.require_record(product, item.id)
        trial.stock = 30
        detached = branch.query(product).one()
        self.assertEqual(item.stock, 20)
        branch.discard()
        self.assertEqual(detached.stock, 30)
        with self.assertRaises(ScenarioClosed):
            branch.require_record(product, item.id)

    def test_action_context_checks_lifetime_and_rolls_back_missing_record(self):
        app, product, _ = self.configured()
        item = app.create(product, stock=10)
        captured = []
        @app.action_ref("adjust", "1")
        def adjust(ctx):
            captured.append(ctx)
            ctx.require_record(product, item.id).stock = 5
            ctx.require_record(product, "missing")
        before = app.timeline.history()
        with self.assertRaises(RuleViolation):
            app.run(adjust)
        self.assertEqual(app.timeline.history(), before)
        self.assertEqual(item.stock, 10)
        with self.assertRaises(TransactionError):
            captured[0].require_record(product, item.id)

    def test_staged_query_and_cardinality_failure_are_atomic(self):
        app, product, _ = self.configured()
        @app.action_ref("duplicate", "1")
        def duplicate(ctx):
            ctx.create(product, sku="A")
            ctx.create(product, sku="A")
            return ctx.query(product).where(lambda row: row.sku == "A").one().id
        with self.assertRaisesRegex(QueryError, "found 2"):
            app.run(duplicate)
        self.assertEqual(app.timeline.revision, 0)
        self.assertEqual(app.all(product), ())
        with app.transaction():
            item = app.create(product, sku="B", stock=5)
            self.assertEqual(app.query(product).one().id, item.id)
            app.require_record(product, item.id).stock = 7
            self.assertEqual(app.query(product).one().stock, 7)
        self.assertEqual(app.query(product).one().stock, 7)

    def test_same_lookup_logic_in_all_four_modes_and_sqlite_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            def setup():
                app, product, _ = self.configured(path)
                @app.action_ref("sell", "1")
                def sell(ctx, sku, quantity):
                    row = ctx.query(product).where(lambda p: p.sku == sku).one()
                    item = ctx.require_record(product, row.id)
                    item.stock -= quantity
                    return item.stock
                return app, product, sell
            app, product, sell = setup()
            item = app.create(product, sku="A", stock=10)
            self.assertEqual(app.run(sell, sku="A", quantity=2), 8)
            self.assertEqual(app.replay(revision=2).result, 8)
            branch = app.fork(clock=lambda: STAMP)
            self.assertEqual(branch.run(sell, sku="A", quantity=3), 5)
            self.assertEqual(item.stock, 8)
            branch.discard()
            plan = app.correct(revision=1, model=product, record_id=item.id,
                               changes={"stock": 20}, actor="test", reason="Synthetic")
            self.assertEqual(plan.at().query(product).one().stock, 18)
            self.assertEqual(plan.at().require_record(product, item.id).stock, 18)
            self.assertEqual(plan.commit(), 3)
            reopened, definition, _ = setup()
            self.assertEqual(reopened.query(definition).one().stock, 18)
            self.assertEqual(reopened.at(revision=2).query(definition).one().stock, 8)
            self.assertEqual(reopened.replay(revision=2).result, 8)


    def test_exact_match_accepts_self_as_stored_field(self):
        app = App("Self field", clock=lambda: STAMP)
        item = model("Item", self="", fields="", stock=0).strict()
        app.register(item)
        first = app.create(item, self="A", fields="main", stock=10)
        second = app.create(item, self="B", fields="main", stock=20)
        third = app.create(item, self="A", fields="other", stock=30)
        query = app.query(item)
        self.assertEqual(query.match(self="A", fields="main").one().id, first.id)
        self.assertEqual(query.match(self="B", id=second.id).one().id, second.id)
        self.assertEqual(query.match(self="A").count(), 2)
        self.assertEqual(query.match(self="missing").count(), 0)
        self.assertEqual(query.match(self="A", fields="other").one().id, third.id)
        with self.assertRaisesRegex(QueryError, "found 2"):
            query.match(self="A").one()
        with self.assertRaises(QueryError):
            query.match()
        with self.assertRaises(QueryError):
            query.limit(0).match(unknown="A")
        self.assertEqual(query.count(), 3)

    def test_self_field_lookup_across_modes_and_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "self-field.sqlite3"

            def setup():
                app = App("Self field", database=path, clock=lambda: STAMP)
                item = model("Item", self="", stock=0).strict()
                app.register(item)

                @app.action_ref("sell", "1")
                def sell(ctx, key, quantity):
                    row = ctx.require_one(item, self=key)
                    row.stock -= quantity
                    return row.stock

                return app, item, sell

            app, item, sell = setup()
            row = app.create(item, self="A", stock=10)
            self.assertEqual(app.run(sell, key="A", quantity=2), 8)
            original = app.timeline.history()
            self.assertEqual(app.replay(revision=2).result, 8)
            with self.assertRaisesRegex(QueryError, "found 0"):
                app.run(sell, key="missing", quantity=1)
            branch = app.fork(clock=lambda: STAMP)
            try:
                self.assertEqual(branch.run(sell, key="A", quantity=3), 5)
                self.assertEqual(branch.query(item).match(self="A").one().stock, 5)
                self.assertEqual(row.stock, 8)
            finally:
                branch.discard()
            plan = app.correct(revision=1, model=item, record_id=row.id,
                               changes={"stock": 20}, actor="test", reason="Synthetic")
            self.assertEqual(plan.at().query(item).match(self="A").one().stock, 18)
            self.assertEqual(app.timeline.history(), original)
            self.assertEqual(plan.commit(), 3)
            self.assertEqual(app.timeline.history()[:2], original)
            reopened, definition, _ = setup()
            self.assertEqual(reopened.query(definition).match(self="A").one().stock, 18)
            self.assertEqual(reopened.at(revision=2).query(definition).match(self="A").one().stock, 8)
            self.assertEqual(reopened.replay(revision=2).result, 8)


if __name__ == "__main__":
    unittest.main()
