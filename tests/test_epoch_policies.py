"""Versioned correction policy identity and enforcement in format-2 epochs."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import (ActionRef, App, RuleViolation, SchemaManifest, SchemaMismatch,
                  StorageError, TransactionError, ValidationError, field, model, require)
from rtnq._epoch_execution import _EpochLive
from rtnq._storage_evolution import _enroll, _inspect_epochs, _prepare_migration

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class EpochPolicyTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"
        self.reviews = []
        self.reject_apply = False
        self.limit = 100
        app, product, manifest = self.configure("1", self.path)
        self.key = app.create(product, price=10, stock=5).id
        _enroll(app, manifest, reason="test", actor="fixture")
        self.old, self.product1, self.m1 = self.configure("1")
        self.new, self.product2, self.m2 = self.configure("2")

    def configure(self, version, database=None, *, policies=True, reverse=False):
        app = App("Store", database=database, clock=lambda: STAMP)
        fields = {"price": field(0, min=0), "stock": field(0, min=0)}
        if version == "2":
            fields["currency"] = "EUR"
        product = model("Product", **fields).strict().version(version)
        app.register(product)

        @app.action_ref("reprice", "1")
        def reprice(ctx, key, price):
            row = ctx.require_record(product, key)
            row.price = price
            return price

        @app.action_ref("receive", "1")
        def receive(ctx, key, amount):
            row = ctx.require_record(product, key)
            row.stock += amount
            return row.stock

        def price_only(review):
            request = review.request
            self.reviews.append((version, "price", review.phase))
            require(request["model"] == "Product" and set(request["changes"]) == {"price"},
                    "Only price corrections")
            require(review.target.action_id == "action:reprice", "Wrong target")
            require(not review.compare().requires_effect_review, "No effects")
            for revision in range(request["target_revision"], request["base_revision"] + 1):
                original = review.original_at(revision=revision).get(product, request["record_id"])
                corrected = review.corrected_at(revision=revision).get(product, request["record_id"])
                require(original.stock == corrected.stock, "Stock must not change")
                require(corrected.price <= self.limit, "Price limit")
            require(not (self.reject_apply and review.phase == "apply"), "Apply blocked")
            request["changes"]["price"] = 999  # review request is detached

        def audit(review):
            self.reviews.append((version, "audit", review.phase))

        identities = [("price_only", "1"), ("audit", "1")]
        callbacks = [price_only, audit]
        if reverse:
            identities.reverse()
            callbacks.reverse()
        if policies:
            for identity, callback in zip(identities, callbacks):
                app.versioned_correction_policy(*identity)(callback)
        manifest = SchemaManifest(product, build_id="fixture-" + version,
                                  actions=[reprice, receive], policies=identities)
        return app, product, manifest

    def live(self, migrated=False):
        bindings = [(self.m1, self.old)]
        if migrated:
            bindings.append((self.m2, self.new))
        return _EpochLive(self.path, bindings, clock=lambda: STAMP)

    def prepare(self, live, product, revision, **changes):
        return live.correct(revision=revision, model=product, record_id=self.key,
                            changes=changes, reason="test", actor="fixture")

    def test_versioned_registration_and_legacy_compatibility(self):
        app = App("Legacy", clock=lambda: STAMP)
        product = model("Product", price=0)
        app.register(product)
        calls = []

        @app.versioned_correction_policy("limit", "1")
        def limit(review):
            calls.append(review.phase)

        self.assertEqual(app._declared_policy_ids(), (("limit", "1"),))
        with self.assertRaises(ValidationError):
            app.versioned_correction_policy("limit", "1")(lambda review: None)
        @app.correction_policy
        def old(review):
            calls.append("legacy:" + review.phase)
        with self.assertRaisesRegex(ValidationError, "policies"):
            app._declared_policy_ids()
        item = app.create(product, price=10)
        plan = app.correct(revision=1, model=product, record_id=item.id,
                           changes={"price": 20}, reason="test", actor="fixture")
        plan.commit()
        self.assertEqual(calls, ["preview", "legacy:preview", "apply", "legacy:apply"])

    def test_manifest_order_and_complete_policy_binding_required(self):
        missing, _, manifest = self.configure("1", policies=False)
        with self.assertRaises(SchemaMismatch):
            _EpochLive(self.path, [(manifest, missing)])
        reverse, _, _ = self.configure("1", reverse=True)
        with self.assertRaises(SchemaMismatch):
            _EpochLive(self.path, [(self.m1, reverse)])
        self.old.correction_policy(lambda review: None)
        with self.assertRaisesRegex(ValidationError, "policies"):
            self.live()

    def test_policy_reviews_at_preview_and_apply_preserve_state(self):
        live = self.live()
        live.run("reprice", "1", key=self.key, price=20)
        live.run("receive", "1", key=self.key, amount=3)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RuleViolation, "Only price"):
            self.prepare(live, self.product1, 3, stock=10)
        self.assertEqual(self.path.read_bytes(), before)
        self.reviews.clear()
        plan = self.prepare(live, self.product1, 3, price=30)
        self.assertEqual(self.reviews, [("1", "price", "preview"), ("1", "audit", "preview")])
        self.reject_apply = True
        with self.assertRaisesRegex(RuleViolation, "Apply blocked"):
            plan.commit()
        self.assertEqual(plan.status, "open")
        self.assertEqual(self.path.read_bytes(), before)
        self.reject_apply = False
        self.assertEqual(plan.commit(), 5)
        self.assertEqual(self.live().at().get(self.product1, self.key).price, 30)
        self.assertEqual(self.live().at().get(self.product1, self.key).stock, 8)
        self.assertEqual(self.reviews[-2:], [("1", "price", "apply"), ("1", "audit", "apply")])

    def test_migration_preserves_policy_catalog_and_new_epoch_binding(self):
        wrong = SchemaManifest(self.product2, build_id="fixture-2",
                               actions=[ActionRef("reprice", "1"), ActionRef("receive", "1")])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(StorageError, "policy"):
            _prepare_migration(self.path, wrong, self.product2, reason="test", actor="fixture")
        self.assertEqual(self.path.read_bytes(), before)
        _prepare_migration(self.path, self.m2, self.product2,
                           reason="test", actor="fixture").apply(recorded_at=STAMP)
        live = self.live(migrated=True)
        live.run("reprice", "1", key=self.key, price=20)
        self.reviews.clear()
        plan = self.prepare(live, self.product2, 4, price=25)
        plan.commit()
        self.assertEqual(self.reviews, [("2", "price", "preview"), ("2", "audit", "preview"),
                                        ("2", "price", "apply"), ("2", "audit", "apply")])
        _, _, epochs = _inspect_epochs(self.path)
        self.assertEqual(epochs[0][2]["policies"], epochs[1][2]["policies"])

    def test_registry_captured(self):
        live = self.live()
        live.run("reprice", "1", key=self.key, price=20)
        self.old.versioned_correction_policy("new", "1")(lambda review: self.fail("not captured"))
        plan = self.prepare(live, self.product1, 3, price=25)
        # Existing captured registry remains unchanged after later registration.
        plan.commit()
        self.assertEqual(live.at().get(self.product1, self.key).price, 25)


if __name__ == "__main__":
    unittest.main()
