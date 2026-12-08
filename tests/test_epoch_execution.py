"""M05a: detached execution with explicitly supplied historical bindings."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import (ActionRef, App, CorrectionUnavailable, ReplayMismatch,
                  ReplayUnavailable, RuleViolation, SchemaManifest, SchemaMismatch,
                  TransactionError, ValidationError, VersionUnavailable, derived, field, model)
from rtnq.schema import SchemaUnavailable
from rtnq._epoch_execution import _EpochExecution
from rtnq._storage_evolution import _enroll, _prepare_migration

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class EpochExecutionTests(unittest.TestCase):
    def configured(self, version, database=None, *, multiplier=None):
        app = App("Store", database=database, clock=lambda: STAMP)
        multiplier = (1 if version == "1" else 2) if multiplier is None else multiplier
        fields = {"price": field(0, min=0)}
        if version == "2":
            fields["currency"] = "EUR"
        product = model("Product", **fields,
                        total=derived(lambda p: p.price * multiplier)).strict().version(version)
        app.register(product)

        @app.action_ref("reprice", "1")
        def reprice(ctx, record_id, price):
            row = ctx.require_record(product, record_id)
            row.price = price
            return row.total

        manifest = SchemaManifest(product, build_id="build-" + version,
                                  actions=[ActionRef("reprice", "1")])
        return app, product, manifest

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite3"
        app, product, manifest = self.configured("1", self.path)
        self.key = app.create(product, price=10).id
        app.run("reprice", "1", record_id=self.key, price=12)
        _enroll(app, manifest, reason="fixture", actor="test")
        self.old, self.product1, self.manifest1 = self.configured("1")
        self.new, self.product2, self.manifest2 = self.configured("2")
        _prepare_migration(self.path, self.manifest2, self.product2,
                           reason="fixture", actor="test").apply(recorded_at=STAMP)

    def reader(self):
        return _EpochExecution(self.path, [(self.manifest1, self.old),
                                          (self.manifest2, self.new)])

    def test_typed_views_resolve_exact_epoch_and_are_readonly(self):
        reader = self.reader()
        old = reader.at(revision=2)
        latest = reader.at()
        self.assertEqual(old.get(self.product1, self.key).total, 12)
        self.assertEqual(latest.get(self.product2, self.key).total, 24)
        self.assertEqual(latest.get(self.product2, self.key).currency, "EUR")
        with self.assertRaises(ValidationError):
            old.get(self.product2, self.key)
        with self.assertRaises(TransactionError):
            latest.get(self.product2, self.key).price = 0
        self.assertEqual(reader.revision, 4)

    def test_simulation_pins_action_and_schema_binding_and_cannot_apply(self):
        reader = self.reader()
        before = self.path.read_bytes()
        old = reader.fork(revision=2, clock=lambda: STAMP)
        new = reader.fork(clock=lambda: STAMP)
        ref = ActionRef("reprice", "1")
        self.assertEqual(old.run(ref, record_id=self.key, price=20), 20)
        self.assertEqual(new.run(ref, record_id=self.key, price=20), 40)
        with self.assertRaises(RuleViolation):
            new.run(ref, record_id=self.key, price=-1)
        self.assertEqual(new.get(self.product2, self.key).price, 20)
        for branch in (old, new):
            with self.assertRaises(TransactionError):
                branch.commit()
            branch.discard()
        self.assertEqual(reader.raw_at().get(self.key).fields["price"], 12)
        self.assertEqual(self.path.read_bytes(), before)

    def test_legacy_replay_requires_explicit_opt_in_and_checks_outputs(self):
        reader = self.reader()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ReplayUnavailable, "unverified"):
            reader.replay(revision=2)
        self.assertEqual(reader.replay(revision=2, allow_unverified_legacy=True).result, 12)
        for revision in (0, 1, 3, 4):
            with self.subTest(revision=revision), self.assertRaises(ReplayUnavailable):
                reader.replay(revision=revision, allow_unverified_legacy=True)
        wrong, _, manifest = self.configured("1", multiplier=3)
        # Declared build identity is not proof of actual callback semantics.
        manifest.require_match(self.manifest1)
        reader = _EpochExecution(self.path, [(manifest, wrong)])
        with self.assertRaises(ReplayMismatch):
            reader.replay(revision=2, allow_unverified_legacy=True)
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_or_wrong_binding_does_not_fall_back(self):
        reader = _EpochExecution(self.path, [(self.manifest2, self.new)])
        self.assertEqual(reader.raw_at(revision=2).get(self.key).fields, {"price": 12})
        for call in (lambda: reader.at(revision=2),
                     lambda: reader.fork(revision=2),
                     lambda: reader.replay(revision=2, allow_unverified_legacy=True)):
            with self.assertRaises(SchemaUnavailable):
                call()
        self.assertEqual(reader.at().get(self.product2, self.key).total, 24)
        wrong = SchemaManifest(self.product1, build_id="wrong",
                               actions=[ActionRef("reprice", "1")])
        with self.assertRaises(SchemaMismatch):
            _EpochExecution(self.path, [(wrong, self.old)])
        with self.assertRaises(SchemaMismatch):
            _EpochExecution(self.path, [(self.manifest1, self.new)])
        with self.assertRaises(ValidationError):
            _EpochExecution(self.path, [(self.manifest1, self.old)] * 2)

    def test_binding_registry_is_captured_not_rebound(self):
        reader = self.reader()
        @self.new.action("extra", "1")
        def extra(ctx):
            return None
        branch = reader.fork()
        with self.assertRaises(VersionUnavailable):
            branch.run("extra", "1")
        branch.discard()
        with self.assertRaises(SchemaMismatch):
            self.reader()

    def test_correction_is_blocked_before_execution(self):
        reader = self.reader()
        for revision in (1, 2, 3):
            with self.subTest(revision=revision), self.assertRaisesRegex(
                    CorrectionUnavailable, "boundary"):
                reader.correct(revision=revision)
        with self.assertRaisesRegex(CorrectionUnavailable, "not implemented"):
            reader.correct(revision=4)


if __name__ == "__main__":
    unittest.main()
