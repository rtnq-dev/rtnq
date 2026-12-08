"""Opt-in exact inferred types: compatibility and temporal boundaries."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, RuleViolation, ValidationError, derived, model

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class StrictModelTests(unittest.TestCase):
    def test_inferred_types_are_opt_in_and_preserve_field_names(self):
        dynamic = model("Dynamic", strict=0, strict_types=0, value=1)
        row = dynamic(value="text")
        self.assertFalse(dynamic.strict_types)
        self.assertEqual(row.value, "text")
        strict = model("Strict", strict=0, strict_types=0, value=1).strict()
        self.assertTrue(strict.strict_types)
        self.assertEqual(strict().strict, 0)
        self.assertEqual(strict().strict_types, 0)
        with self.assertRaises(RuleViolation):
            strict(value="text")

    def test_exact_types_and_none_default(self):
        M = model("M", name="", count=0, price=0.0, active=True,
                  tags=[], details={}, optional=None).strict()
        row = M()
        for field, value in (("name", 1), ("count", True), ("count", 1.0),
                             ("price", 1), ("active", 1), ("tags", {}),
                             ("details", []), ("name", None)):
            with self.subTest(field=field, value=value), self.assertRaises(RuleViolation):
                setattr(row, field, value)
        row.optional = "text"
        row.optional = 2
        row.optional = None
        row.tags = [1, "different", None]
        self.assertEqual(row.count, 0)
        self.assertEqual(row.tags, [1, "different", None])

    def test_types_checked_before_custom_rules_and_derived_fields(self):
        M = model("M", qty=0, price=0, total=derived(lambda r: r.qty*r.price)).strict()
        calls = []
        @M.validate
        def check(row):
            calls.append(row.total)
        with self.assertRaises(RuleViolation):
            M(qty="bad")
        self.assertEqual(calls, [])
        self.assertEqual(M(qty=2, price=3).total, 6)
        self.assertEqual(calls, [6])

    def test_sealed_definition_cannot_change_policy(self):
        M = model("M", count=1)
        M()
        with self.assertRaises(ValidationError):
            M.strict()
        N = model("N", count=1).strict()
        app = App("Store")
        app.register(N)
        with self.assertRaises(ValidationError):
            N.strict()

    def test_grouped_final_state_and_rollback(self):
        M = model("M", count=1, label="item").strict()
        app = App("Store")
        app.register(M)
        row = app.create(M)
        with app.transaction():
            row.count = "temporary"
            row.count = 2
        head = app.timeline.revision
        with self.assertRaises(RuleViolation):
            with app.transaction():
                row.label = "changed"
                row.count = False
        self.assertEqual((row.count, row.label), (2, "item"))
        self.assertEqual(app.timeline.revision, head)

    def test_low_level_commit_guard_and_scenario(self):
        M = model("M", count=1).strict()
        app = App("Store")
        app.register(M)
        row = app.create(M)
        with self.assertRaises(RuleViolation):
            with app.timeline.transaction() as tx:
                tx.update(row.id, count=False)
        branch = app.fork()
        trial = branch.get(M, row.id)
        with self.assertRaises(RuleViolation):
            trial.count = "bad"
        self.assertEqual(branch.compare().updated, ())
        trial.count = 4
        branch.commit()
        self.assertEqual(row.count, 4)

    def test_replay_and_correction(self):
        M = model("M", count=1).strict()
        app = App("Store", clock=lambda: STAMP)
        app.register(M)
        row = app.create(M)
        @app.action("increment", "1")
        def increment(ctx, record_id):
            item = ctx.get(M, record_id)
            item.count += 1
            return item.count
        self.assertEqual(app.run("increment", "1", record_id=row.id), 2)
        self.assertEqual(app.replay(revision=2).result, 2)
        with self.assertRaises(RuleViolation):
            app.correct(revision=1, model=M, record_id=row.id, changes={"count": True},
                        reason="test", actor="test")
        plan = app.correct(revision=1, model=M, record_id=row.id, changes={"count": 10},
                           reason="test", actor="test")
        self.assertEqual(plan.at().get(M, row.id).count, 11)
        plan.commit()
        self.assertEqual(row.count, 11)
        self.assertEqual(app.at(revision=2).get(M, row.id).count, 2)

    def test_reopen_rejects_existing_incompatible_data(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"model.sqlite3"
            app = App("Store", database=path)
            dynamic = model("Item", value=0)
            app.register(dynamic)
            app.create(dynamic, value="old")
            reopened = App("Store", database=path)
            with self.assertRaises(RuleViolation):
                reopened.register(model("Item", value=0).strict())
            self.assertEqual(reopened.timeline.revision, 1)

    def test_sqlite_strict_write_persists_only_valid_state(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"model.sqlite3"
            M = model("Item", value=0).strict()
            app = App("Store", database=path)
            app.register(M)
            row = app.create(M, value=5)
            with self.assertRaises(RuleViolation):
                row.value = False
            reopened = App("Store", database=path)
            reopened.register(M)
            self.assertEqual(reopened.get(M, row.id).value, 5)
            self.assertEqual(reopened.timeline.revision, 1)


if __name__ == "__main__":
    unittest.main()
