"""Business rule acceptance tests across temporal modes."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (
    App, CorrectionUnavailable, ReplayMismatch, RuleViolation, TransactionError,
    ValidationError, derived, model, require,
)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", name="", price=0, quantity=0,
                             total=derived(lambda p: p.price * p.quantity))

        @self.Product.validate
        def rules(p):
            require(isinstance(p.name, str) and bool(p.name.strip()), "Name is required")
            require(type(p.price) in (int, float) and p.price >= 0, "Invalid price")
            require(type(p.quantity) is int and p.quantity >= 0, "Invalid quantity")
            require(p.total <= 10000, "Inventory limit")

        self.app = App("Store")
        self.app.register(self.Product)
        self.p = self.app.create(self.Product, name="Laptop", price=1000, quantity=5)

    def test_create_invalid_no_commit(self):
        with self.assertRaisesRegex(RuleViolation, "Name is required"):
            self.app.create(self.Product, price=100)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_assignment_invalid_no_commit(self):
        with self.assertRaisesRegex(RuleViolation, "Invalid price"):
            self.p.price = -1
        self.assertEqual(self.p.price, 1000)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_grouped_final_state_validation(self):
        with self.app.transaction():
            self.p.price = 3000
            self.assertEqual(self.p.total, 15000)
            self.p.quantity = 3
        self.assertEqual(self.p.total, 9000)
        self.assertEqual(self.app.timeline.revision, 2)

    def test_failed_transaction_rolls_back_all_state_and_intents(self):
        before = self.app.timeline.history()
        with self.assertRaisesRegex(RuleViolation, "Inventory limit"):
            with self.app.transaction():
                self.p.price = 3000
                self.app.create(self.Product, name="Monitor")
                self.app.effect("notify")
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.timeline.effects(), ())
        self.assertEqual(self.app.query(self.Product).count(), 1)
        self.assertEqual(self.p.price, 1000)

    def test_standalone_validation(self):
        with self.assertRaises(RuleViolation):
            self.Product()
        local = self.Product(name="Local", price=20)
        with self.assertRaises(RuleViolation):
            local.quantity = -2
        self.assertEqual(local.quantity, 0)
        local.quantity = 3
        self.assertEqual(local.total, 60)

    def test_dynamic_types_without_rules_unchanged(self):
        M = model("M", value=1)
        p = M()
        p.value = "new"
        self.assertEqual(p.value, "new")

    def test_validation_registration_sealed(self):
        with self.assertRaises(ValidationError):
            self.Product.validate(lambda p: None)
        M = model("M", value=0)
        M()
        with self.assertRaises(ValidationError):
            M.validate(lambda p: None)

    def test_require_and_callback_contract(self):
        for condition in (1, None, "yes"):
            with self.assertRaises(ValidationError):
                require(condition)
        with self.assertRaises(ValidationError):
            require(True, "")
        with self.assertRaisesRegex(RuleViolation, "bad"):
            require(False, "bad")
        M = model("M", value=1)
        M.validate(lambda p: False)
        with self.assertRaises(ValidationError):
            M()

    def test_multiple_rules_and_readonly_view(self):
        M = model("M", x=1, tags=[1])
        calls = []

        @M.validate
        def first(p):
            calls.append("first")
            p.tags.append(2)
            require(len(p.tags) == 1)

        @M.validate
        def second(p):
            calls.append("second")
            require(p.x > 0)

        self.assertEqual(M().tags, [1])
        self.assertEqual(calls, ["first", "second"])
        N = model("N", x=1)

        @N.validate
        def bad(p):
            p.x = 2

        with self.assertRaises(AttributeError):
            N()

    def test_async_validators_rejected(self):
        async def check(p):
            return None
        M = model("M")
        with self.assertRaises(ValidationError):
            M.validate(check)
        M.validate(lambda p: check(p))
        with self.assertRaises(ValidationError):
            M()

    def test_scenario_invalid_rolls_back(self):
        branch = self.app.fork()
        p = branch.get(self.Product, self.p.id)
        with self.assertRaises(RuleViolation):
            p.quantity = -1
        self.assertEqual(p.quantity, 5)
        self.assertEqual(branch.compare().updated, ())
        p.price = 1500
        branch.commit()
        self.assertEqual(self.p.price, 1500)

    def test_low_level_registered_model_guard(self):
        with self.assertRaises(RuleViolation):
            with self.app.timeline.transaction() as tx:
                tx.update(self.p.id, quantity=-1)
        with self.assertRaises(ValidationError):
            with self.app.timeline.transaction() as tx:
                tx.update(self.p.id, unknown=1)
        branch = self.app.timeline.fork()
        with self.assertRaises(RuleViolation):
            with branch.transaction() as tx:
                tx.update(self.p.id, price=-1)
        branch.discard()
        self.assertEqual(self.p.quantity, 5)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_deleted_records_not_validated(self):
        with self.app.transaction():
            self.p.price = -1
            self.app.delete(self.p)
        self.assertEqual(self.app.query(self.Product).count(), 0)
        self.assertEqual(self.app.timeline.revision, 2)

    def test_registered_action_validation_and_replay(self):
        @self.app.action("sale", "1")
        def sell(ctx, quantity):
            p = ctx.get(self.Product, self.p.id)
            p.quantity -= quantity
            ctx.effect("notify")
            return p.quantity

        with self.assertRaises(RuleViolation):
            self.app.run("sale", "1", quantity=6)
        self.assertEqual(self.app.timeline.effects(), ())
        self.assertEqual(self.app.run("sale", "1", quantity=2), 3)
        self.assertEqual(self.app.replay(revision=2).result, 3)
        self.assertEqual(self.p.quantity, 3)

    def test_correction_patch_and_suffix_rules(self):
        @self.app.action("restock", "1")
        def restock(ctx):
            ctx.get(self.Product, self.p.id).quantity += 3

        self.app.run("restock", "1")
        def plan(price):
            return self.app.correct(revision=1, model=self.Product, record_id=self.p.id,
                                    changes={"price": price}, reason="Fix", actor="operator")
        with self.assertRaises(RuleViolation):
            plan(-1)
        # Patch is valid initially, but subsequent restock exceeds the cap.
        with self.assertRaises(CorrectionUnavailable):
            plan(1500)
        valid = plan(1200)
        valid.commit()
        self.assertEqual(self.p.total, 9600)
        self.assertEqual(self.app.at(revision=2).get(self.Product, self.p.id).total, 8000)

    def test_reopen_registration_checks_current_records(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            raw = App("Store", database=path)
            with raw.timeline.transaction() as tx:
                tx.create("Product", name="Invalid", price=-1, quantity=1)
            reopened = App("Store", database=path)
            with self.assertRaises(RuleViolation):
                reopened.register(self.Product)
            self.assertEqual(reopened.timeline.revision, 1)
            self.assertNotIn("Product", reopened._definitions)

    def test_sqlite_failed_write_is_not_persisted(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            app = App("Store", database=path)
            app.register(self.Product)
            p = app.create(self.Product, name="Valid", price=100)
            with self.assertRaises(RuleViolation):
                p.price = -1
            reopened = App("Store", database=path)
            reopened.register(self.Product)
            self.assertEqual(reopened.get(self.Product, p.id).price, 100)
            self.assertEqual(reopened.timeline.revision, 1)

    def test_revalidate_on_scenario_and_correction_apply(self):
        # A mutable closure is deliberately outside the pure-rule contract.
        # Final validation still must catch a newly failing rule.
        cap = {"max": 10}
        M = model("M", x=1)

        @M.validate
        def check(p):
            require(p.x <= cap["max"], "cap")

        app = App("Other")
        app.register(M)
        p = app.create(M)
        branch = app.fork()
        branch.get(M, p.id).x = 8
        plan = app.correct(revision=1, model=M, record_id=p.id,
                           changes={"x": 9}, reason="Fix", actor="operator")
        cap["max"] = 5
        with self.assertRaises(RuleViolation):
            branch.commit()
        with self.assertRaises(RuleViolation):
            plan.commit()
        self.assertEqual(p.x, 1)
        self.assertEqual(app.timeline.revision, 1)
        self.assertEqual(branch.status, "open")
        self.assertEqual(plan.status, "open")

    def test_callback_cannot_write_same_timeline(self):
        M = model("M", x=0)
        @M.validate
        def check(p):
            self.p.price = 1

        self.app.register(M)
        with self.assertRaises(TransactionError):
            self.app.create(M)
        self.assertEqual(self.p.price, 1000)

    def test_changed_rule_detected_during_replay(self):
        cap = {"max": 10}
        M = model("M", x=0)
        @M.validate
        def rule(p):
            require(p.x <= cap["max"])
        app = App("Other")
        app.register(M)
        p = app.create(M)
        @app.action("set", "1")
        def set_value(ctx):
            ctx.get(M, p.id).x = 8
        app.run("set", "1")
        cap["max"] = 5
        with self.assertRaises(ReplayMismatch):
            app.replay(revision=2)
        self.assertEqual(p.x, 8)


if __name__ == "__main__":
    unittest.main()
