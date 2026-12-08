"""DX01: grouped registration, validation and rollback."""
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import App, RuleViolation, TransactionError, ValidationError, field, model, require

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class GroupRegistrationTests(unittest.TestCase):
    def app(self, path=None):
        return App("Store", database=path, clock=lambda: STAMP)

    def models(self):
        category = model("Category", name=field("", nonempty=True)).strict()
        product = model("Product", category_id=field(None, references="Category"),
                        stock=field(0, min=0)).strict()
        return category, product

    def test_forward_reference_and_existing_definition(self):
        app = self.app()
        category, product = self.models()
        self.assertEqual(app.register_models(product, category), (product, category))
        self.assertEqual(app.register_models(category), (category,))
        self.assertIs(app.register(product), product)
        cat = app.create(category, name="Food")
        item = app.create(product, category_id=cat.id, stock=10)
        self.assertEqual(item.stock, 10)
        with self.assertRaises(RuleViolation):
            app.delete(cat)
        self.assertEqual(app.timeline.revision, 2)
        with self.assertRaises(ValidationError):
            product.strict()

    def test_mutual_references_and_atomic_transaction(self):
        app = self.app()
        left = model("Left", right=field(None, references="Right"))
        right = model("Right", left=field(None, references="Left"))
        app.register_models(left, right)
        with app.transaction():
            a = app.create(left)
            b = app.create(right, left=a.id)
            a.right = b.id
        self.assertEqual((a.right, b.left), (b.id, a.id))
        self.assertEqual(app.timeline.revision, 1)
        with self.assertRaises(RuleViolation):
            app.delete(a)
        with app.transaction():
            app.delete(a)
            app.delete(b)
        self.assertEqual(app.timeline.revision, 2)

    def test_invalid_batches_publish_nothing(self):
        app = self.app()
        a = model("A", value=0)
        missing = model("Missing", other=field(None, references="Absent"))
        for batch in ((), (a, object()), (a, a), (a, model("A")), (a, missing)):
            with self.subTest(batch=batch), self.assertRaises(ValidationError):
                app.register_models(*batch)
            with self.assertRaises(ValidationError):
                app.all(a)
        # Failed registrations do not seal unused definitions.
        a.strict()
        app.register_models(a)
        b = model("B")
        with self.assertRaises(ValidationError):
            app.register_models(b, model("A"))
        with self.assertRaises(ValidationError):
            app.all(b)
        b.strict()
        self.assertIs(app.register(a), a)

    def test_existing_data_failure_leaves_registry_and_definitions_unchanged(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "store.sqlite3"
            raw = self.app(path)
            raw_cat = model("Category", name="")
            raw_product = model("Product", category_id=None, stock=0)
            raw.register_models(raw_cat, raw_product)
            cat = raw.create(raw_cat, name="Food")
            item = raw.create(raw_product, category_id=cat.id, stock=-1)
            app = self.app(path)
            category = model("Category", name="")
            product = model("Product", category_id=field(None, references="Category"),
                            stock=field(0, min=0))
            before = app.timeline.history()
            with self.assertRaises(RuleViolation):
                app.register_models(category, product)
            for definition in (category, product):
                with self.assertRaises(ValidationError):
                    app.all(definition)
                definition.strict()
            self.assertEqual(app.timeline.history(), before)
            # Correct the stored data through its original schema, then reopen.
            item.stock = 5
            app = self.app(path)
            app.register_models(product, category)
            self.assertEqual(app.get(product, item.id).stock, 5)

    def test_validation_callback_cannot_publish_or_mutate_definition(self):
        app = self.app()
        existing = model("Existing", number=0)
        app.register(existing)
        with app.timeline.transaction() as tx:
            tx.create("Raw", number=1)
        candidate = model("Raw", number=0)
        other = model("Other")

        @candidate.validate
        def guard(row):
            with self.assertRaises(TransactionError):
                app.register_models(other)
            with self.assertRaises(ValidationError):
                candidate.strict()
            with self.assertRaises(TransactionError):
                app.create(existing)
            require(False, "Rejected")

        before = app.timeline.history()
        with self.assertRaises(RuleViolation):
            app.register_models(candidate, other)
        self.assertEqual(app.timeline.history(), before)
        self.assertEqual(app.all(existing), ())
        for definition in (candidate, other):
            with self.assertRaises(ValidationError):
                app.all(definition)
            definition.strict()

    def test_batch_registration_and_temporal_execution(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "store.sqlite3"
            category, product = self.models()
            def configured():
                app = self.app(path)
                app.register_models(product, category)
                @app.action("sell", "1")
                def sell(ctx, product_id):
                    item = ctx.get(product, product_id)
                    item.stock -= 1
                    return item.stock
                return app
            app = configured()
            cat = app.create(category, name="Food")
            item = app.create(product, category_id=cat.id, stock=10)
            base = app.timeline.revision
            self.assertEqual(app.run("sell", "1", product_id=item.id), 9)
            self.assertEqual(app.replay(revision=base + 1).result, 9)
            branch = app.fork(clock=lambda: STAMP)
            self.assertEqual(branch.run("sell", "1", product_id=item.id), 8)
            branch.discard()
            plan = app.correct(revision=base, model=product, record_id=item.id,
                               changes={"stock": 20}, actor="test", reason="Correction")
            self.assertEqual(plan.at().get(product, item.id).stock, 19)
            plan.discard()
            reopened = configured()
            self.assertEqual(reopened.get(product, item.id).stock, 9)
            self.assertEqual(reopened.replay(revision=base + 1).result, 9)

    def test_registration_blocked_in_transaction(self):
        app = self.app()
        a = model("A")
        with app.transaction():
            with self.assertRaises(TransactionError):
                app.register_models(a)
        a.strict()


if __name__ == "__main__":
    unittest.main()
