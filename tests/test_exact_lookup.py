"""DX07: exact stored-field matching and transaction-bound lookup."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, QueryError, TransactionError, ValidationError, derived, model


STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class ExactLookupTests(unittest.TestCase):
    def configured(self, path=None):
        app = App("Store", database=path, clock=lambda: STAMP)
        Product = model("Product", sku="", warehouse="", stock=0, data=None,
                        doubled=derived(lambda p: p.stock * 2))
        app.register(Product)
        return app, Product

    def test_match_exact_types_and_nested_values(self):
        app, Product = self.configured()
        a = app.create(Product, sku="A", warehouse="Main", data={"items": [True]})
        b = app.create(Product, sku="A", warehouse="Other", data={"items": [1]})
        c = app.create(Product, sku="B", warehouse="Main", data={"items": [1.0]})
        query = app.query(Product)
        self.assertEqual(query.match(sku="A", warehouse="Main").one().id, a.id)
        for value, expected in ((True, a), (1, b), (1.0, c)):
            self.assertEqual(query.match(data={"items": [value]}).one().id, expected.id)
        self.assertEqual(query.match(id=b.id).one().id, b.id)
        self.assertEqual(query.match(sku="A").match(warehouse="Other").one().id, b.id)
        self.assertEqual(query.match(sku="missing").count(), 0)
        self.assertEqual(query.count(), 3)

    def test_match_validates_even_empty_queries(self):
        app, Product = self.configured()
        query = app.query(Product)
        for fields in ({}, {"unknown": 1}, {"doubled": 0}):
            with self.subTest(fields=fields), self.assertRaises(QueryError):
                query.match(**fields)
        with self.assertRaises(ValidationError):
            query.match(data=object())

    def test_match_remains_detached_and_ordered(self):
        app, Product = self.configured()
        a = app.create(Product, sku="A", stock=2, data={"items": [1]})
        app.create(Product, sku="A", stock=1, data={"items": [1]})
        captured = app.query(Product).order_by("stock")
        a.stock = 9
        rows = captured.match(data={"items": [1]}).all()
        self.assertEqual([r.stock for r in rows], [1, 2])
        rows[0].data["items"].append(2)
        self.assertEqual(captured.match(data={"items": [1]}).count(), 2)

    def test_require_one_staged_and_context_guard(self):
        app, Product = self.configured()
        captured = []

        @app.action_ref("add", "1")
        def add(ctx, sku):
            captured.append(ctx)
            ctx.create(Product, sku=sku, stock=1)
            p = ctx.require_one(Product, sku=sku)
            p.stock += 2
            return p.stock

        self.assertEqual(app.run(add, sku="A"), 3)
        self.assertEqual(app.query(Product).match(sku="A").one().stock, 3)
        with self.assertRaises(TransactionError):
            captured[0].require_one(Product, sku="A")

    def test_cardinality_errors_rollback_all_staged_changes(self):
        app, Product = self.configured()
        item = app.create(Product, sku="A", stock=10)

        @app.action_ref("bad", "1")
        def bad(ctx, duplicate):
            ctx.get(Product, item.id).stock = 1
            if duplicate:
                ctx.create(Product, sku="A")
            return ctx.require_one(Product, sku="A" if duplicate else "missing").id

        before = app.timeline.history()
        for duplicate, count in ((False, 0), (True, 2)):
            with self.assertRaisesRegex(QueryError, f"found {count}"):
                app.run(bad, duplicate=duplicate)
            self.assertEqual(app.timeline.history(), before)
            self.assertEqual(item.stock, 10)

    def test_four_modes_and_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite"
            def setup():
                app, Product = self.configured(path)
                @app.action_ref("sell", "1")
                def sell(ctx, sku, quantity):
                    p = ctx.require_one(Product, sku=sku)
                    p.stock -= quantity
                    return p.stock
                return app, Product, sell

            app, Product, sell = setup()
            item = app.create(Product, sku="A", stock=10)
            self.assertEqual(app.run(sell, sku="A", quantity=2), 8)
            self.assertEqual(app.replay(revision=2).result, 8)
            preview = app.simulate(sell, sku="A", quantity=3)
            self.assertEqual(preview.result, 5)
            self.assertEqual(item.stock, 8)
            plan = app.correct(revision=1, model=Product, record_id=item.id,
                               changes={"stock": 20}, actor="test", reason="Correction")
            self.assertEqual(plan.at().query(Product).match(sku="A").one().stock, 18)
            plan.commit()
            reopened, Product2, ref = setup()
            self.assertEqual(reopened.query(Product2).match(sku="A").one().stock, 18)
            self.assertEqual(reopened.replay(revision=2).result, 8)
            self.assertEqual(reopened.simulate(ref, sku="A", quantity=1).result, 17)


if __name__ == "__main__":
    unittest.main()
