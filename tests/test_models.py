"""Acceptance tests for the declarative model and application interface."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rtnq import (
    App, EffectNotAllowed, Model, RevisionConflict, ScenarioClosed, Timeline,
    StorageConflict, TransactionError, UnsupportedValue, ValidationError, model,
)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", name="", price=0, quantity=0, tags=[], note=None)
        self.app = App("Store", clock=lambda: STAMP)
        self.app.register(self.Product)

    def product(self, **fields):
        return self.app.create(self.Product, **fields)

    def test_inferred_types_and_dynamic_fields(self):
        self.assertIsInstance(self.Product, Model)
        self.assertEqual(dict(self.Product.field_types),
                         dict(name=str, price=int, quantity=int, tags=list, note=None))
        item = self.Product(price=1000)
        item.price = 12.5
        item.note = "new"
        self.assertIs(type(item.price), float)
        self.assertEqual(item.note, "new")
        self.assertIsNone(item.id)
        self.assertEqual(self.app.timeline.revision, 0)

    def test_standalone_defaults_are_detached(self):
        defaults = [{"x": 1}]
        M = model("Local", values=defaults)
        defaults[0]["x"] = 2
        a, b = M(), M()
        a.values = [{"x": 3}]
        b.values[0]["x"] = 4
        M.defaults["values"][0]["x"] = 5
        self.assertEqual(M().values, [{"x": 1}])
        self.assertEqual(b.values, [{"x": 1}])
        self.assertEqual(a.values, [{"x": 3}])

    def test_definition_and_instance_validation(self):
        for key in ("id", "to_dict", "_private", "class", "bad-name"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                model("Invalid", **{key: 0})
        with self.assertRaises(UnsupportedValue):
            model("Invalid", bad=object())
        with self.assertRaises(ValidationError):
            self.Product(unknown=1)
        item = self.Product()
        with self.assertRaises(AttributeError):
            item.unknown = 1
        with self.assertRaises(AttributeError):
            _ = item.unknown
        with self.assertRaises(AttributeError):
            del item.price
        with self.assertRaises(AttributeError):
            self.Product.name = "Other"

    def test_configuration_names_can_be_fields(self):
        M = model("Named", name="", history=False, self=0)
        self.app.register(M)
        obj = self.app.create(M, name="x", history=True, self=4)
        self.assertEqual((obj.name, obj.history, obj.self), ("x", True, 4))
        self.assertEqual(M(self=3).self, 3)

    def test_implicit_transactions_and_history(self):
        p = self.product(name="Laptop", price=1000, quantity=5)
        p.price = 1200
        self.assertEqual(self.app.timeline.revision, 2)
        self.assertEqual(self.app.at(revision=1).get(self.Product, p.id).price, 1000)
        self.assertEqual(self.app.get(self.Product, p.id).price, 1200)
        self.assertEqual(self.app.timeline.history()[-1].action_id, "model.update")

    def test_grouped_transaction_reads_staged_state(self):
        p = self.product(price=1000, quantity=5)
        with self.app.transaction(action="reprice"):
            p.price = 1200
            p.quantity = 4
            new = self.product(name="Other")
            self.assertEqual(p.price, 1200)
            self.assertEqual(len(self.app.all(self.Product)), 2)
            self.assertEqual(self.app.at().get(self.Product, p.id).price, 1000)
        self.assertEqual(self.app.timeline.revision, 2)
        self.assertEqual(self.app.get(self.Product, new.id).name, "Other")
        self.assertEqual(len(self.app.timeline.history()[-1].changes), 3)

    def test_rollback_and_invalid_created_reference(self):
        p = self.product(price=1000)
        with self.assertRaises(RuntimeError):
            with self.app.transaction():
                p.price = 1400
                new = self.product(price=99)
                raise RuntimeError("abort")
        self.assertEqual(p.price, 1000)
        self.assertEqual(self.app.timeline.revision, 1)
        with self.assertRaises(KeyError):
            _ = new.price

    def test_delete_and_readonly_history(self):
        p = self.product(price=1000)
        past = self.app.at()
        self.app.delete(p)
        with self.assertRaises(KeyError):
            _ = p.price
        old = past.get(self.Product, p.id)
        self.assertEqual(old.price, 1000)
        with self.assertRaises(TransactionError):
            old.price = 2
        with self.assertRaises(TransactionError):
            past.create(self.Product)
        with self.assertRaises(TransactionError):
            past.delete(old)

    def test_nested_mutations_require_assignment(self):
        p = self.product(tags=["original"])
        p.tags.append("ignored")
        p.to_dict()["tags"].append("ignored")
        self.assertEqual(p.tags, ["original"])
        self.assertEqual(self.app.timeline.revision, 1)
        p.tags = p.tags + ["new"]
        self.assertEqual(p.tags, ["original", "new"])
        self.assertEqual(self.app.at(revision=1).get(self.Product, p.id).tags, ["original"])

    def test_current_model_reads_do_not_construct_full_snapshots(self):
        p = self.product(price=1000, tags=["original"])
        other = model("Other", payload=[])
        self.app.register(other)
        self.app.create(other, payload=[1, 2, 3])
        past = self.app.at()
        branch = self.app.fork(clock=lambda: STAMP)
        trial = branch.get(self.Product, p.id)
        # The public at() API remains unchanged; ordinary model reads must
        # not use it to copy the entire projection.
        with patch.object(Timeline, "at", side_effect=AssertionError("full snapshot")):
            self.assertEqual(self.app.get(self.Product, p.id).price, 1000)
            self.assertEqual([row.id for row in self.app.all(self.Product)], [p.id])
            self.assertEqual(self.app.query(self.Product).sum("price"), 1000)
            p.tags.append("ignored")
            trial.tags.append("ignored")
            self.assertEqual(p.tags, ["original"])
            self.assertEqual(trial.tags, ["original"])
            trial.price = 1500
            self.assertEqual(branch.query(self.Product).sum("price"), 1500)
            self.assertEqual(self.app.query(self.Product).sum("price"), 1000)
            self.assertEqual(past.get(self.Product, p.id).price, 1000)
            branch.discard()
            with self.assertRaises(ScenarioClosed):
                _ = trial.price
            with self.assertRaises(ScenarioClosed):
                branch.query(self.Product)

    def test_optimized_reads_preserve_staged_and_committed_boundaries(self):
        p = self.product(price=1000, tags=["old"])
        branch = self.app.fork(clock=lambda: STAMP)
        trial = branch.get(self.Product, p.id)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with branch.transaction():
                trial.price = 2000
                trial.tags = ["new"]
                self.assertEqual(branch.query(self.Product).sum("price"), 2000)
                self.assertEqual(p.price, 1000)
                self.assertEqual(branch.at().get(self.Product, p.id).price, 1000)
                raise RuntimeError("abort")
        self.assertEqual(trial.price, 1000)
        self.assertEqual(trial.tags, ["old"])
        self.assertEqual(p.price, 1000)
        branch.discard()

    def test_registration_and_wrong_model(self):
        p = self.product()
        other = model("Other", price=0)
        with self.assertRaises(ValidationError):
            self.app.create(other)
        self.app.register(other)
        with self.assertRaises(ValidationError):
            self.app.get(other, p.id)
        with self.assertRaises(ValidationError):
            self.app.register(model("Product", price=0))
        with self.assertRaises(ValidationError):
            self.app.register(model("Local", price=0), history=False)
        self.assertIs(self.app.register(self.Product), self.Product)

    def test_scenario_explicit_binding_and_commit(self):
        p = self.product(price=1000)
        branch = self.app.fork(clock=lambda: STAMP)
        trial = branch.get(self.Product, p.id)
        trial.price = 1500
        self.assertEqual(p.price, 1000)
        self.assertEqual(branch.at(revision=0).get(self.Product, p.id).price, 1000)
        self.assertEqual(branch.compare().updated[0].after.fields["price"], 1500)
        self.assertEqual(branch.commit(), 2)
        self.assertEqual(p.price, 1500)
        with self.assertRaises(ScenarioClosed):
            _ = trial.price

    def test_scenario_cannot_write_live_within_transaction(self):
        p = self.product(price=1000)
        branch = self.app.fork()
        with branch.transaction():
            trial = branch.get(self.Product, p.id)
            trial.price = 1500
            with self.assertRaises(TransactionError):
                p.price = 2000
            with self.assertRaises(ValidationError):
                branch.delete(p)
        branch.discard()
        self.assertEqual(p.price, 1000)

    def test_stale_scenario(self):
        p = self.product(price=1000)
        branch = self.app.fork()
        branch.get(self.Product, p.id).price = 1500
        p.price = 1200
        with self.assertRaises(RevisionConflict):
            branch.commit()
        self.assertEqual(p.price, 1200)

    def test_shared_business_logic_and_effects(self):
        p = self.product(quantity=5)
        calls = []
        self.app.register_effect("notify", calls.append)

        def sell(view):
            with view.transaction(action="sale"):
                item = view.get(self.Product, p.id)
                item.quantity -= 1
                return view.effect("notify", quantity=item.quantity)

        branch = self.app.fork()
        sell(branch)
        self.assertEqual(p.quantity, 5)
        self.assertEqual(branch.get(self.Product, p.id).quantity, 4)
        self.assertEqual(branch.compare().effect_intents[0].payload, {"quantity": 4})
        self.assertEqual(calls, [])
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        branch.discard()
        intent = sell(self.app)
        self.app.dispatch(intent)
        self.assertEqual(p.quantity, 4)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(TransactionError):
            self.app.effect("notify")

    def test_sqlite_reopen_with_registered_model(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path, clock=lambda: STAMP)
            first.register(self.Product)
            p = first.create(self.Product, price=1000)
            p.price = 1500
            other = App("Store", database=path, clock=lambda: STAMP)
            Product2 = model("Product", name="", price=0, quantity=0, tags=[], note=None)
            other.register(Product2)
            self.assertEqual(other.all(Product2)[0].id, p.id)
            self.assertEqual(other.get(Product2, p.id).price, 1500)
            self.assertEqual(other.at(revision=1).get(Product2, p.id).price, 1000)
            with self.assertRaises(ValidationError):
                other.get(self.Product, p.id)
            other.get(Product2, p.id).price = 1800
            with self.assertRaises(StorageConflict):
                p.price = 1900

    def test_schema_mismatch_rejected_on_registration(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path)
            first.register(self.Product)
            first.create(self.Product)
            other = App("Store", database=path)
            with self.assertRaises(ValidationError):
                other.register(model("Product", price=0))

    def test_nested_transaction_and_registration_rejected(self):
        with self.app.transaction():
            with self.assertRaises(TransactionError):
                with self.app.transaction():
                    pass
            with self.assertRaises(TransactionError):
                self.app.register(model("Other"))


if __name__ == "__main__":
    unittest.main()
