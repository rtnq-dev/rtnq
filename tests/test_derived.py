"""Acceptance cases for snapshot-scoped derived values."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import App, DerivedCycle, UnsupportedValue, ValidationError, derived, model


class DerivedTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", price=1000, quantity=5,
                             total=derived(lambda p: p.price * p.quantity),
                             tax=derived(lambda p: p.total // 5),
                             gross=derived(lambda p: p.total + p.tax))
        self.app = App("Store")
        self.app.register(self.Product)

    def test_standalone_recalculates(self):
        p = self.Product()
        self.assertEqual((p.total, p.tax, p.gross), (5000, 1000, 6000))
        p.price = 1200
        p.quantity = 4
        self.assertEqual((p.total, p.gross), (4800, 5760))

    def test_live_and_historical_values(self):
        p = self.app.create(self.Product)
        p.price = 1200
        p.quantity = 4
        self.assertEqual(p.total, 4800)
        self.assertEqual(self.app.at(revision=1).get(self.Product, p.id).total, 5000)
        self.assertEqual(self.app.at(revision=2).get(self.Product, p.id).total, 6000)
        self.assertEqual(self.app.timeline.revision, 3)

    def test_staged_values_and_rollback(self):
        p = self.app.create(self.Product)
        with self.assertRaises(RuntimeError):
            with self.app.transaction():
                p.price = 2000
                p.quantity = 3
                self.assertEqual(p.total, 6000)
                self.assertEqual(self.app.at().get(self.Product, p.id).total, 5000)
                raise RuntimeError("rollback")
        self.assertEqual(p.total, 5000)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_scenario_isolation_and_commit(self):
        p = self.app.create(self.Product)
        scenario = self.app.fork()
        alternative = scenario.get(self.Product, p.id)
        alternative.price = 1500
        self.assertEqual(alternative.total, 7500)
        self.assertEqual(scenario.at(revision=0).get(self.Product, p.id).total, 5000)
        self.assertEqual(p.total, 5000)
        self.assertNotIn("total", scenario.compare().updated[0].after.fields)
        scenario.commit()
        self.assertEqual(p.total, 7500)

    def test_scenario_discard(self):
        p = self.app.create(self.Product)
        scenario = self.app.fork()
        scenario.get(self.Product, p.id).price = 10
        scenario.discard()
        self.assertEqual(p.total, 5000)

    def test_readonly_and_no_constructor_override(self):
        p = self.app.create(self.Product)
        for item in (p, self.Product()):
            with self.assertRaises(AttributeError):
                item.total = 5
            with self.assertRaises(AttributeError):
                del item.total
        with self.assertRaises(ValidationError):
            self.Product(total=5)
        with self.assertRaises(ValidationError):
            self.app.create(self.Product, total=5)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_metadata_and_export(self):
        p = self.app.create(self.Product)
        self.assertEqual(dict(self.Product.defaults), {"price": 1000, "quantity": 5})
        self.assertEqual(self.Product.derived_fields, ("total", "tax", "gross"))
        self.assertIsNone(self.Product.field_types["total"])
        self.assertEqual(p.to_dict(), {"price": 1000, "quantity": 5})
        self.assertEqual(p.to_dict(include_derived=True),
                         {"price": 1000, "quantity": 5, "total": 5000, "tax": 1000, "gross": 6000})
        self.assertEqual(self.app.timeline.history()[0].changes[0].record.fields,
                         {"price": 1000, "quantity": 5})

    def test_dependency_memoization_scoped_to_read(self):
        calls = []
        def calculate(p):
            calls.append(p.x)
            return p.x * 2

        M = model("M", x=2, a=derived(calculate), b=derived(lambda p: p.a + p.a))
        p = M()
        self.assertEqual(p.to_dict(include_derived=True), {"x": 2, "a": 4, "b": 8})
        self.assertEqual(calls, [2])
        p.x = 3
        self.assertEqual(p.b, 12)
        self.assertEqual(calls, [2, 3])

    def test_direct_cycle(self):
        M = model("M", a=derived(lambda p: p.a))
        with self.assertRaisesRegex(DerivedCycle, "a -> a"):
            _ = M().a

    def test_indirect_cycle_and_unrelated_field(self):
        M = model("M", x=5, a=derived(lambda p: p.b),
                  b=derived(lambda p: p.c), c=derived(lambda p: p.a))
        p = M()
        with self.assertRaisesRegex(DerivedCycle, "a -> b -> c -> a"):
            _ = p.a
        self.assertEqual(p.x, 5)
        self.assertEqual(p.to_dict(), {"x": 5})

    def test_readonly_callback_view(self):
        def mutate(p):
            p.x = 9
            return p.x
        M = model("M", x=1, bad=derived(mutate))
        p = M()
        with self.assertRaises(AttributeError):
            _ = p.bad
        self.assertEqual(p.x, 1)

    def test_nested_values_and_cached_results_detached(self):
        def total(p):
            a = p.copy
            a.append(99)
            return len(p.copy)

        M = model("M", data=[1], copy=derived(lambda p: p.data), length=derived(total))
        p = M()
        result = p.copy
        result.append(2)
        self.assertEqual(p.length, 1)
        self.assertEqual(p.data, [1])
        self.assertEqual(p.copy, [1])

    def test_invalid_results_and_callbacks(self):
        with self.assertRaises(ValidationError):
            derived(123)
        for value in (object(), float("nan"), {1: 2}):
            with self.subTest(value=value):
                M = model("M", result=derived(lambda p: value))
                with self.assertRaises(UnsupportedValue):
                    _ = M().result

    def test_async_callbacks_rejected(self):
        async def compute(p):
            return 1
        with self.assertRaises(ValidationError):
            derived(compute)
        M = model("M", result=derived(lambda p: compute(p)))
        with self.assertRaises(ValidationError):
            _ = M().result

    def test_unknown_dependency_and_callback_error(self):
        M = model("M", result=derived(lambda p: p.missing))
        with self.assertRaises(AttributeError):
            _ = M().result
        N = model("N", denominator=0, result=derived(lambda p: 1 / p.denominator))
        p = N()
        with self.assertRaises(ZeroDivisionError):
            _ = p.result
        p.denominator = 2
        self.assertEqual(p.result, 0.5)

    def test_conditional_dependencies(self):
        M = model("M", enabled=False, x=3, a=derived(lambda p: p.a if p.enabled else p.x))
        p = M()
        self.assertEqual(p.a, 3)
        p.enabled = True
        with self.assertRaises(DerivedCycle):
            _ = p.a
        p.enabled = False
        self.assertEqual(p.a, 3)

    def test_sqlite_reopen_and_formula_version_limit(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path)
            first.register(self.Product)
            p = first.create(self.Product)
            p.price = 1200
            other = App("Store", database=path)
            P = model("Product", price=0, quantity=0,
                      total=derived(lambda p: p.price * p.quantity))
            other.register(P)
            self.assertEqual(other.get(P, p.id).total, 6000)
            self.assertEqual(other.at(revision=1).get(P, p.id).total, 5000)
            # Formula definitions are not persisted in this increment.
            changed = App("Store", database=path)
            P2 = model("Product", price=0, quantity=0,
                       total=derived(lambda p: p.price * p.quantity * 2))
            changed.register(P2)
            self.assertEqual(changed.at(revision=1).get(P2, p.id).total, 10000)

    def test_read_does_not_create_effect_or_revision(self):
        p = self.app.create(self.Product)
        before = self.app.timeline.history()
        self.assertEqual(p.gross, 6000)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.timeline.effects(), ())


if __name__ == "__main__":
    unittest.main()
