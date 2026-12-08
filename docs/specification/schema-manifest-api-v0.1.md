# Schema Manifest API — M01

Status: implemented candidate; CI acceptance pending. No migration or persisted epoch support.

```python
from rtnq import ActionRef, SchemaManifest, describe_model, field, model

Product = model("Product", name="", price=field(0, min=0)).strict().version("1")
manifest = SchemaManifest(
    Product,
    build_id="source:example;lock:example",
    actions=[ActionRef("sell", "1")],
    policies=[("price_correction", "1")],
)
print(manifest.schema_digest)
print(manifest.digest)
```

## Optional model identity

`model(...).version("1")` declares an explicit nonempty string identity before first registration or standalone use. It returns the definition for chaining. Setting the same version again before sealing is allowed; changing an already assigned version is rejected. `definition.model_version` returns that string or None for an unversioned definition. Existing unversioned Apps continue to work; instance fields named version or model_version remain allowed. Model version is not stored or enforced by existing registration/replay. Current App registry still holds one definition per model name. Different versions can be described independently, not simultaneously registered under the same name.

## Declarative descriptor

`describe_model(definition)` returns a detached JSON-compatible dictionary including name/version, strict type policy, ordered stored fields with exact typed defaults and constraints, ordered derived field names and validator count. A None default has unknown inferred type. Managed values are explicitly tagged by type; floats use exact hexadecimal form including signed zero, nested maps retain insertion order via ordered entries, lists retain order. Field declaration order and constraint choice order are preserved conservatively. No callback invocation, code inspection, implicit registration or sealing occurs. This is a descriptor, not an executable definition or an automatic migration plan.

## Immutable manifest

`SchemaManifest(*definitions, build_id=..., actions=(), policies=())` captures at least one explicitly versioned model. Model names must be unique and all declared reference targets must be present in the manifest. Actions are a list/tuple of unique ActionRef identities; policies are a list/tuple of unique (name, version) pairs. Model and action ordering is canonical by identity; policy order is retained because invocation order matters. Build identity is a required nonempty caller-supplied string; it should identify the trusted code artifact and dependencies, not contain secrets. The manifest does not inspect an App registry or verify that those declared executable artifacts exist.

`manifest.descriptor` returns a detached dictionary. `manifest.canonical_bytes()` returns ASCII JSON bytes with sorted object keys, no extraneous whitespace and descriptor format 1. This descriptor version is independent of SQLite storage format 1. The captured bytes remain unchanged if the model definition is configured later. `schema_digest` is the SHA-256 of the canonical schema part; `digest` includes the build identity, action identities and ordered policy declarations. `manifest.require_match(other)` compares exact canonical bytes and raises SchemaMismatch on declarative schema or executable manifest differences. It returns None when the descriptors match. This is deliberately conservative equality, not backward/forward compatibility analysis, authenticity verification or a proof of deterministic Python execution. Different callback bodies with the same field layout/count and falsely identical build ID can produce equal manifests. The caller must supply correct provenance; replay verification remains separate.

Do not concurrently configure shared model definitions while capturing a manifest. No journal binding, automatic enrollment, code archive, historical model resolver, migration, or changes to the on-disk format are introduced in M01.

See [manifest tests](../../tests/test_schema_manifest.py). Experimental persisted epoch and migration functionality is distinct from this initial manifest contract; see [migration tests](../../tests/test_schema_migration.py).
