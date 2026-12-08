"""M01: version declarations and deterministic, detached schema manifests."""
import unittest
from dataclasses import FrozenInstanceError
from tempfile import TemporaryDirectory
from pathlib import Path

from rtnq import (ActionRef, App, SchemaManifest, SchemaMismatch, ValidationError,
                  derived, describe_model, field, model)


class SchemaManifestTests(unittest.TestCase):
    def manifest(self, *definitions, **options):
        return SchemaManifest(*definitions, build_id="source:example;lock:example", **options)

    def test_version_is_optional_and_does_not_reserve_stored_field(self):
        legacy = model("Legacy", version="business value", model_version=5)
        self.assertIsNone(legacy.model_version)
        self.assertIs(legacy.version("1"), legacy)
        self.assertIs(legacy.version("1"), legacy)
        self.assertEqual(legacy.model_version, "1")
        with self.assertRaises(ValidationError):
            legacy.version("2")
        obj = legacy()
        self.assertEqual((obj.version, obj.model_version), ("business value", 5))
        with self.assertRaises(ValidationError):
            legacy.version("1")
        for invalid in (None, 1, "", " "):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                model("Other").version(invalid)

    def test_manifest_order_and_exact_match(self):
        category = model("Category", name="").strict().version("1")
        product = model("Product", category=field(None, references="Category"),
                        stock=field(0, min=0)).strict().version("2")
        a, b = ActionRef("sell", "1"), ActionRef("sell", "2")
        first = self.manifest(product, category, actions=[a, b], policies=[("stock", "1")])
        second = self.manifest(category, product, actions=[b, a], policies=[("stock", "1")])
        self.assertEqual(first.canonical_bytes(), second.canonical_bytes())
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(len(first.digest), 64)
        self.assertEqual(len(first.schema_digest), 64)
        self.assertIsNone(first.require_match(second))
        self.assertEqual([m["name"] for m in first.descriptor["schema"]["models"]],
                         ["Category", "Product"])

    def test_detects_exact_types_and_declarative_changes(self):
        def definition(value):
            return model("Data", value=value).version("1")
        baseline = self.manifest(definition(1))
        for different in (True, 1.0, "1", None, [1], {"a": 1}):
            with self.subTest(different=different), self.assertRaisesRegex(SchemaMismatch, "model schema"):
                baseline.require_match(self.manifest(definition(different)))
        pairs = [
            (definition(0.0), definition(-0.0)),
            (definition({"a": 1, "b": 2}), definition({"b": 2, "a": 1})),
            (model("Data", a=1, b=2), model("Data", b=2, a=1)),
            (model("Data", value=0), model("Data", value=0).strict()),
            (model("Data", value=field(0, min=0)), model("Data", value=field(0, min=1))),
            (model("Data", value=field(0, unique=True)), model("Data", value=field(0))),
            (model("Data", value=field(1, choices=[1, 2])),
             model("Data", value=field(1, choices=[1, 2.0]))),
            (model("Data", value=0), model("Data", value=0, total=derived(lambda p: p.value))),
        ]
        for first, second in pairs:
            with self.subTest(pair=(first.name, second.name)), self.assertRaises(SchemaMismatch):
                self.manifest(first.version("1")).require_match(self.manifest(second.version("1")))
        with self.assertRaises(SchemaMismatch):
            baseline.require_match(self.manifest(model("Data", value=1).version("2")))

    def test_provenance_is_declared_not_callback_fingerprint(self):
        def definition(multiplier):
            m = model("Data", value=0, total=derived(lambda p: p.value * multiplier)).version("1")
            @m.validate
            def check(row):
                return None
            return m
        first, second = definition(1), definition(2)
        a = self.manifest(first, actions=[ActionRef("sell", "1")],
                          policies=[("a", "1"), ("b", "1")])
        # Same descriptor and claimed build identity do NOT prove code equality.
        same = self.manifest(second, actions=[ActionRef("sell", "1")],
                             policies=[("a", "1"), ("b", "1")])
        a.require_match(same)
        for changed in (
            SchemaManifest(first, build_id="another-build", actions=[ActionRef("sell", "1")],
                           policies=[("a", "1"), ("b", "1")]),
            self.manifest(first, actions=[ActionRef("sell", "2")],
                          policies=[("a", "1"), ("b", "1")]),
            self.manifest(first, actions=[ActionRef("sell", "1")],
                          policies=[("b", "1"), ("a", "1")]),
        ):
            self.assertEqual(a.schema_digest, changed.schema_digest)
            with self.assertRaisesRegex(SchemaMismatch, "executable manifest"):
                a.require_match(changed)
        no_validator = model("Data", value=0, total=derived(lambda p: p.value)).version("1")
        self.assertNotEqual(a.schema_digest, self.manifest(no_validator).schema_digest)

    def test_manifest_is_detached_and_does_not_seal_or_run_callbacks(self):
        calls = []
        m = model("Data", values=[{"label": "x"}],
                  calculated=derived(lambda p: calls.append("derived"))).version("1")
        @m.validate
        def check(row):
            calls.append("validator")
        captured = self.manifest(m)
        digest = captured.digest
        descriptor = captured.descriptor
        descriptor["schema"]["models"].clear()
        describe_model(m)["fields"].clear()
        self.assertEqual(captured.digest, digest)
        self.assertEqual(len(captured.descriptor["schema"]["models"]), 1)
        with self.assertRaises(FrozenInstanceError):
            captured._manifest_bytes = b"changed"
        m.strict()
        self.assertNotEqual(self.manifest(m).schema_digest, captured.schema_digest)
        self.assertEqual(calls, [])

    def test_rejects_incomplete_or_invalid_manifest(self):
        m = model("Data", value=0).version("1")
        other = model("Other", ref=field(None, references="Missing")).version("1")
        for call in (
            lambda: self.manifest(),
            lambda: self.manifest(object()),
            lambda: self.manifest(model("Unversioned")),
            lambda: self.manifest(m, m),
            lambda: self.manifest(m, other),
            lambda: SchemaManifest(m, build_id=""),
            lambda: self.manifest(m, actions=["sell"]),
            lambda: self.manifest(m, actions=[ActionRef("sell", "1")] * 2),
            lambda: self.manifest(m, policies="policy"),
            lambda: self.manifest(m, policies=[("policy",)]),
            lambda: self.manifest(m, policies=[("policy", 1)]),
            lambda: self.manifest(m, policies=[("policy", "1")] * 2),
            lambda: self.manifest(m).require_match({}),
        ):
            with self.subTest(call=call), self.assertRaises(ValidationError):
                call()

    def test_version_declaration_and_manifest_do_not_change_legacy_storage(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            app = App("Store", database=path)
            m = model("Data", value=0).version("1")
            app.register(m)
            row = app.create(m, value=12)
            before = app.timeline.history()
            self.manifest(m)
            self.assertEqual(app.timeline.history(), before)
            reopened = App("Store", database=path)
            legacy = model("Data", value=0)
            reopened.register(legacy)
            self.assertEqual(reopened.get(legacy, row.id).value, 12)
            self.assertEqual(reopened.timeline.history(), before)
            self.assertIsNone(legacy.model_version)


if __name__ == "__main__":
    unittest.main()
