"""M02 foundations: revision-specific descriptors and pinned branch validation."""
from datetime import datetime, timezone
import unittest

from rtnq import (App, RuleViolation, SchemaManifest, SchemaMismatch, Timeline,
                  TransactionError, ValidationError, derived, field, model, require)
from rtnq.app import AppScenario
from rtnq.schema import SchemaUnavailable, _SchemaCatalog
from rtnq.scenario import RevisionConflict

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class SchemaCatalogTests(unittest.TestCase):
    def definitions(self):
        old = model("Product", price=field(0, min=0),
                    total=derived(lambda p: p.price)).strict().version("1")
        new = model("Product", price=field(0, min=10), currency="EUR",
                    total=derived(lambda p: p.price * 2)).strict().version("2")
        return old, new

    def fixture(self):
        old, new = self.definitions()
        first = SchemaManifest(old, build_id="build-1")
        second = SchemaManifest(new, build_id="build-2")
        # Synthetic raw history only, NOT a supported migration workflow.
        root = Timeline(clock=lambda: STAMP)
        with root.transaction() as tx:
            key = tx.create("Product", price=5)
        with root.transaction(action="fixture.schema_boundary") as tx:
            tx.update(key, currency="EUR", price=10)
        with root.transaction() as tx:
            tx.update(key, price=20)
        return root, key, old, new, first, second

    def test_revision_resolution_and_old_views_stay_stable(self):
        root, key, old, new, first, second = self.fixture()
        catalog = _SchemaCatalog([(0, first, [old]), (2, second, [new])])
        self.assertIs(catalog.at(0).manifest, first)
        self.assertIs(catalog.at(1).manifest, first)
        self.assertIs(catalog.at(2).manifest, second)
        self.assertIs(catalog.at(3).manifest, second)
        past = catalog.view(root.at(revision=1))
        now = catalog.view(root.at(revision=3))
        self.assertEqual(past.get(old, key).to_dict(include_derived=True),
                         {"price": 5, "total": 5})
        self.assertEqual(now.get(new, key).to_dict(include_derived=True),
                         {"price": 20, "currency": "EUR", "total": 40})
        with self.assertRaises(ValidationError):
            past.get(new, key)
        with self.assertRaises(AttributeError):
            _ = past.get(old, key).currency
        with self.assertRaises(TransactionError):
            past.get(old, key).price = 9
        with root.transaction() as tx:
            tx.update(key, price=30)
        self.assertEqual(now.get(new, key).price, 20)
        self.assertEqual(catalog.view(root.at()).get(new, key).price, 30)

    def test_unavailable_epoch_never_falls_back_to_latest(self):
        root, key, old, new, first, second = self.fixture()
        catalog = _SchemaCatalog([(0, first, None), (2, second, [new])])
        self.assertEqual(catalog.at(1).manifest.digest, first.digest)
        with self.assertRaises(SchemaUnavailable):
            catalog.view(root.at(revision=1))
        self.assertEqual(root.at(revision=1).get(key).fields, {"price": 5})
        self.assertEqual(catalog.view(root.at()).get(new, key).price, 20)
        with self.assertRaises(SchemaUnavailable):
            catalog.at(1).definitions

    def test_invalid_boundaries_and_mismatched_definitions_fail_before_sealing(self):
        old, new = self.definitions()
        first = SchemaManifest(old, build_id="build-1")
        second = SchemaManifest(new, build_id="build-2")
        for entries in ([], [(1, first, [old])], [(False, first, [old])],
                        [(0, first, [old]), (0, second, [new])],
                        [(0, first, [old]), (2, second, [old])]):
            with self.subTest(entries=entries), self.assertRaises(ValidationError):
                _SchemaCatalog(entries)
        self.assertFalse(old._sealed)
        self.assertFalse(new._sealed)
        changed = model("Product", price=0, other=True).version("1")
        with self.assertRaisesRegex(SchemaMismatch, "Conflicting descriptor"):
            _SchemaCatalog([(0, first, None),
                            (2, SchemaManifest(changed, build_id="other"), None)])
        catalog = _SchemaCatalog([(0, first, [old]), (2, second, [new])])
        self.assertTrue(old._sealed)
        with self.assertRaises(TypeError):
            catalog.at(0).definitions["Product"] = new
        for bad in (-1, True, "1"):
            with self.assertRaises(LookupError):
                catalog.at(bad)

    def test_typed_view_rejects_raw_shape_not_matching_epoch(self):
        root, _, old, _, first, _ = self.fixture()
        catalog = _SchemaCatalog([(0, first, [old])])
        with self.assertRaises(ValidationError):
            catalog.view(root.at())
        with self.assertRaises(ValidationError):
            catalog.view(object())

    def test_synthetic_historical_branches_use_pinned_rules(self):
        root, key, old, new, first, second = self.fixture()
        catalog = _SchemaCatalog([(0, first, [old]), (2, second, [new])])
        a = AppScenario(root.fork(revision=1, clock=lambda: STAMP),
                        catalog.at(1).definitions)
        b = AppScenario(root.fork(revision=3, clock=lambda: STAMP),
                        catalog.at(3).definitions)
        a.get(old, key).price = 6
        with self.assertRaises(RuleViolation):
            a.get(old, key).price = -1
        with self.assertRaises(RuleViolation):
            b.get(new, key).price = 6
        b.get(new, key).price = 12
        self.assertEqual(a.get(old, key).total, 6)
        self.assertEqual(b.get(new, key).total, 24)
        with self.assertRaises(RevisionConflict):
            a.commit()
        a.discard()
        b.discard()
        self.assertEqual(root.at().get(key).fields["price"], 20)

    def test_app_branch_pins_registry_but_live_apply_revalidates(self):
        app = App("Store", clock=lambda: STAMP)
        category = model("Category", name="")
        product = model("Product", category_id=field(None, references="Category"))
        app.register(category)
        cat = app.create(category, name="A")
        # A legacy raw record has no registered relationship yet.
        with app.timeline.transaction() as tx:
            tx.create("Product", category_id=cat.id)
        branch = app.fork(clock=lambda: STAMP)
        app.register(product)
        with self.assertRaises(ValidationError):
            branch.all(product)
        branch.delete(branch.get(category, cat.id))
        self.assertEqual(branch.all(category), ())
        # Applying still validates the now-registered live relationship.
        with self.assertRaises(RuleViolation):
            branch.commit()
        self.assertEqual(app.timeline.revision, 2)
        self.assertEqual(app.get(category, cat.id).name, "A")
        branch.discard()


if __name__ == "__main__":
    unittest.main()
