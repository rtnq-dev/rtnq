"""Acceptance tests for detached temporal queries."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import App, QueryError, ScenarioClosed, ValidationError, derived, model


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", name="", price=0, quantity=0, category="",
                             tags=[], total=derived(lambda p: p.price * p.quantity))
        self.app = App("Store")
        self.app.register(self.Product)
        self.a = self.app.create(self.Product, name="A", price=1000, quantity=5,
                                 category="hardware", tags=["new"])
        self.b = self.app.create(self.Product, name="B", price=2000, quantity=2,
                                 category="hardware")
        self.c = self.app.create(self.Product, name="C", price=500, quantity=0,
                                 category="accessories")

    def query(self):
        return self.app.query(self.Product)

    def test_filter_sort_and_chain(self):
        q = self.query()
        result = q.where(lambda p: p.quantity > 0).order_by("price", descending=True)
        self.assertEqual(result.values("name"), ("B", "A"))
        self.assertEqual(q.count(), 3)
        self.assertEqual(result.limit(1).first().id, self.b.id)
        self.assertEqual(result.offset(1).first().id, self.a.id)
        self.assertEqual(len(result), 2)

    def test_derived_fields(self):
        q = self.query().where(lambda p: p.total >= 4000).order_by("total")
        self.assertEqual(q.values("total"), (4000, 5000))
        self.assertEqual(q.sum("total"), 9000)
        self.assertEqual(q.first().to_dict(include_derived=True)["total"], 4000)
        self.assertNotIn("total", q.first().to_dict())

    def test_numeric_aggregates(self):
        q = self.query()
        self.assertEqual(q.sum("quantity"), 7)
        self.assertEqual(q.avg("price"), 3500 / 3)
        self.assertEqual(q.min("price"), 500)
        self.assertEqual(q.max("price"), 2000)
        self.assertEqual(q.sum(lambda p: p.price * p.quantity), 9000)

    def test_empty_aggregates(self):
        q = self.query().limit(0)
        self.assertEqual(q.all(), ())
        self.assertEqual(q.count(), 0)
        self.assertEqual(q.sum("price"), 0)
        self.assertIsNone(q.avg("price"))
        self.assertIsNone(q.min("price"))
        self.assertIsNone(q.max("price"))
        self.assertIsNone(q.first())
        self.assertEqual(q.group_by("category"), ())

    def test_group_aggregates(self):
        groups = {g.key: g.rows for g in self.query().group_by("category")}
        self.assertEqual(groups["hardware"].count(), 2)
        self.assertEqual(groups["hardware"].sum("total"), 9000)
        self.assertEqual(groups["accessories"].sum("total"), 0)

    def test_type_sensitive_grouping(self):
        M = model("M", key=None)
        self.app.register(M)
        for value in (True, 1, 1.0, None, "1"):
            self.app.create(M, key=value)
        groups = self.app.query(M).group_by("key")
        self.assertEqual(len(groups), 5)
        self.assertEqual({type(g.key) for g in groups}, {bool, int, float, type(None), str})

    def test_snapshot_detached_readonly(self):
        q = self.query().where(lambda p: p.name == "A")
        self.a.price = 3000
        self.app.delete(self.a)
        row = q.first()
        self.assertEqual(row.price, 1000)
        row.tags.append("ignored")
        row.to_dict()["tags"].append("ignored")
        self.assertEqual(row.tags, ["new"])
        with self.assertRaises(AttributeError):
            row.price = 9
        with self.assertRaises(ValidationError):
            self.app.delete(row)

    def test_historical_and_scenario(self):
        self.a.price = 1200
        past = self.app.at(revision=3)
        scenario = self.app.fork()
        scenario.get(self.Product, self.a.id).price = 1500
        totals = [view.query(self.Product).sum("total") for view in (past, self.app, scenario)]
        self.assertEqual(totals, [9000, 10000, 11500])
        q = scenario.query(self.Product)
        scenario.discard()
        self.assertEqual(q.sum("total"), 11500)
        with self.assertRaises(ScenarioClosed):
            scenario.query(self.Product)

    def test_staged_state_and_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.app.transaction():
                self.a.quantity = 10
                staged = self.query()
                self.assertEqual(staged.sum("quantity"), 12)
                self.assertEqual(self.app.at().query(self.Product).sum("quantity"), 7)
                raise RuntimeError("abort")
        self.assertEqual(self.query().sum("quantity"), 7)
        self.assertEqual(staged.sum("quantity"), 12)

    def test_action_query_replay_and_correction(self):
        @self.app.action("inventory", "1")
        def inventory(ctx):
            return ctx.query(self.Product).sum("total")
        self.assertEqual(self.app.run("inventory", "1"), 9000)
        self.assertEqual(self.app.replay(revision=4).result, 9000)
        plan = self.app.correct(revision=3, model=self.Product, record_id=self.a.id,
                                changes={"price": 1200}, reason="Fix", actor="operator")
        self.assertEqual(plan.compare().steps[0].corrected_result, 10000)
        self.assertEqual(plan.at().query(self.Product).sum("total"), 10000)
        plan.commit()
        self.assertEqual(self.query().sum("total"), 10000)

    def test_query_read_does_not_change_history(self):
        before = self.app.timeline.history()
        self.query().where(lambda p: p.total > 0).group_by("category")
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.timeline.effects(), ())

    def test_stable_id_order_and_ties(self):
        q = self.query()
        self.assertEqual(q.values("id"), tuple(sorted([self.a.id, self.b.id, self.c.id])))
        self.assertEqual(q.order_by(lambda p: 1, descending=True).values("id"), q.values("id"))

    def test_bad_selectors_and_arguments(self):
        q = self.query()
        for call in (lambda: q.limit(-1), lambda: q.offset(True),
                     lambda: q.where(lambda p: 1), lambda: q.order_by("price", descending=1),
                     lambda: q.values("missing"), lambda: q.limit(0).values("missing"),
                     lambda: q.order_by("tags"), lambda: q.group_by("tags"),
                     lambda: q.sum("name"), lambda: q.sum(lambda p: True),
                     lambda: q.where(None)):
            with self.subTest(call=call), self.assertRaises(QueryError):
                call()
        with self.assertRaises(ValidationError):
            self.app.query(model("Unknown"))

    def test_mixed_sort_types_rejected(self):
        self.a.price = "unknown"
        with self.assertRaises(QueryError):
            self.query().order_by("price")

    def test_async_callbacks_rejected(self):
        async def predicate(p):
            return True
        with self.assertRaises(QueryError):
            self.query().where(predicate)
        with self.assertRaises(QueryError):
            self.query().where(lambda p: predicate(p))

    def test_sqlite_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path)
            first.register(self.Product)
            p = first.create(self.Product, price=5, quantity=3)
            p.price = 10
            other = App("Store", database=path)
            other.register(self.Product)
            self.assertEqual(other.query(self.Product).sum("total"), 30)
            self.assertEqual(other.at(revision=1).query(self.Product).sum("total"), 15)


if __name__ == "__main__":
    unittest.main()
