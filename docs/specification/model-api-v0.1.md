# Model API — declarative models and application views

Status: experimental implementation contract. See [Runtime API](runtime-api-v0.1.md).

```python
from rtnq import App, model

Product = model("Product", name="", price=0, quantity=0)
app = App("Store")
app.register(Product)
product = app.create(Product, name="Laptop", price=1000, quantity=5)
product.price = 1200
with app.transaction():
    product.price = 1300
    product.quantity = 4
past = app.at(revision=1).get(Product, product.id)
trial = app.fork()
trial.get(Product, product.id).price = 1500
trial.commit()
```

- Model is a callable definition, not a generated Python class. Named defaults
  infer field types for introspection; None yields unknown type. Values remain
  dynamically typed by default; call .strict() on a model definition before
  first use to enforce exact types inferred from non-None stored defaults. Unknown fields and
  invalid identifiers are rejected. Fields starting with underscores, id and
  to_dict are reserved. Configuration (history) is outside model fields.
- Product(...) creates a standalone untracked instance; its id is None.
  No application registration, persistence or history is needed. Registered
  application models are tracked; history=False is not supported for registered
  models yet. Defaults, input values and nested reads are defensive copies.
  Reassign nested values to record changes; in-place mutations of returned
  lists or maps do not write back. Field deletion is not supported.
- App(name, database=None, clock=None) owns a Timeline. register(model)
  requires a unique name and verifies matching field names for existing live
  records. Reopening SQLite requires registering definitions again; definitions
  are not stored. No schema migrations or persisted type policy yet; optional strict type enforcement is described below.
- app.create, app.get(model, id), app.all(model), app.delete(instance)
  operate on registered records. An instance has an opaque stable id and
  to_dict() returning detached values. Bound references always resolve against
  their own view; they do not silently switch context. Deleted or rolled-back
  references raise KeyError when accessed.
- Assignment, create and delete outside a transaction each use an implicit
  transaction. app.transaction(action=..., version=..., inputs=...) groups
  changes atomically and exposes staged reads to the current synchronous thread.
  A read-modify-write expression such as item.quantity += 1 outside an
  explicit transaction is not atomic across threads: the read precedes the
  implicit write transaction. Use a registered action or app.transaction()
  for inventory changes, counters and cross-record business invariants.
  An escaping exception rolls back all staged changes. No await inside a
  transaction, no nested transactions, no cross-context live writes during a
  scenario transaction. Low-level Timeline operations remain available but can
  bypass the model schema; high-level reads reject incompatible record shapes.
- app.at(revision=... or recorded_at=...) returns a detached read-only view
  of committed state. app.fork() returns an AppScenario; use
  scenario.get(model, id) for a branch-bound reference. compare, commit and
  discard retain the lower-level scenario rules. The view captures registered
  definitions at creation. No automatic context switching of existing references.
- app.effect(name, **payload) requires an explicit transaction; the same
  method works in a scenario. app.register_effect and app.dispatch delegate to
  live Timeline. Effectful scenario commits are rejected.
- Derived fields are supported by the [Derived API](derived-api-v0.1.md); the default export and persisted schema include stored fields only.
- Schema evolution, registered untracked models, advanced model
  relations and asynchronous execution remain
  future work. Registered action execution and replay are described in the [Replay API](replay-api-v0.1.md). No claims of sandboxing or production readiness.

See [example](../../examples/model_basics.py) and [tests](../../tests/test_models.py).

Model definitions can declare record-local invariants before first use; see the [Validation API](validation-api-v0.1.md). Default types remain descriptive unless strict mode is explicitly enabled. Registered record shapes and business rules are now checked before commit.

## Optional strict inferred types

```python
Product = model("Product", name="", price=0, quantity=0).strict()
```

No type annotations are needed. Strict types use exact Python type identity for each non-None stored default (int is not bool or float). None defaults remain unconstrained among managed values; non-None defaults reject None. Lists and dictionaries are checked at the outer container level only. Derived fields are not type-constrained. The definition's strict_types property reports the policy. The chainable .strict() method avoids stealing existing stored field names from the model factory. It must be called before first registration or standalone construction. Dynamic behavior is unchanged otherwise.

Checks run before custom validators at the existing final-state validation boundary, including registration of existing data, standalone assignment, registered actions, scenarios and corrections. Historical reads remain shape-checked, not revalidated. Intermediate transaction values may temporarily violate strict types. Policy is not persisted or automatically versioned; enabling it on an existing database requires compatibility review and replay verification. No coercion, nested schemas, nullable non-None fields, or migrations in this increment.

## Declarative field constraints

```python
from rtnq import field, model

Product = model("Product", name=field("", nonempty=True),
                price=field(0, min=0), quantity=field(0, min=0),
                status=field("ACTIVE", choices=["ACTIVE", "INACTIVE"])).strict()
```

The field descriptor supplies an ordinary stored default, not an extra stored object. Plain defaults and derived fields can coexist. Inferred types and serialization use the underlying default. Existing field names remain valid. See [Validation API](validation-api-v0.1.md) for constraint semantics.

Use field(default, unique=True) and field(default, references="ModelName") for application-wide scalar uniqueness and record-ID references. Register referenced models first (self-reference is supported). See [Validation API](validation-api-v0.1.md) for final-state constraints, null semantics and deletion restrictions.

## Grouped model registration

```python
Category = model("Category", name="")
Product = model("Product", category_id=field(None, references="Category"), stock=0)
app = App("Store")
app.register_models(Product, Category)
```

Use `from rtnq import App, model, field`. `app.register_models(*definitions)` requires at least one tracked Model definition and returns the supplied definitions as a tuple. It validates the entire candidate registry against existing committed records before publication. References may resolve to an existing definition or any member of the batch, including forward and mutual references. Duplicate names within a batch are rejected, even if the same object is repeated; re-registering an identical existing definition once is allowed. No revisions or persisted schema changes are created by registration. Definitions are frozen during validation; on failure, previously unsealed definitions in the batch are restored and the App registry is unchanged. Validators must remain trusted and side-effect-free, including not configuring another App during validation. Configure definitions before registration; concurrent configuration of shared definitions is outside the supported contract. Active transactions and correction reviews reject registration. Existing `app.register(definition)` behavior is preserved, including its referenced-model-first rule. Registration checks the local committed snapshot, not an automatic cross-handle refresh. See [group registration tests](../../tests/test_group_registration.py).

## Required bound records

`app.require_record(Model, record_id)` and the corresponding method on model views and active ActionContext resolve a bound record just like get, but validate the ID as a nonempty string and raise RuleViolation("<Model> not found") if the ID is absent. Invalid definitions, IDs and wrong-model/shape errors remain ValidationError, not missing-record errors. Historical views remain read-only, branches remain isolated, and closed contexts remain invalid. Existing get behavior is unchanged. The result is a bound ModelInstance, not a detached QueryRow. No implicit transaction, indexing, cross-handle refresh or changed persistence behavior; use an explicit transaction or action for atomic read-modify-write. See [lookup tests](../../tests/test_lookup_helpers.py).

## Atomic multi-field updates (DX08 candidate)

```python
app.update(product, price=1500, quantity=20, name="Laptop Pro")
```

`view.update(instance, **fields)` is available on App, AppScenario and
ModelView; historical and correction preview views reject writes. Active
ActionContext exposes the same operation as `ctx.update(instance, **fields)`.
The instance must be a bound record belonging to that exact view, not a
standalone value, detached query row or a reference from another view.
At least one stored field is required; unknown and derived fields are
rejected. The method returns None.

All supplied values are staged together as one ordered update change.
Outside an explicit transaction this creates one implicit model.update
transaction; inside an action or transaction it joins the current boundary.
Existing final-state schema, validator, reference and uniqueness checks
apply. A failed implicit transaction or an exception escaping the outer
transaction leaves the committed state and history unchanged. Within an
outer transaction, validation of the final state is deferred until commit.
An empty update is rejected, while a nonempty update with identical values
retains existing model.update journal semantics. This method is not an
atomic read-modify-write operation for values computed before the call.

Using a view-level method preserves all currently valid field names
(including update, instance and self). Existing assignment and action
identities are unchanged. Multiple assignments and one update may
produce different ordered changes; do not replace the body of a
historically recorded action without a new action version.

See [atomic update regression tests](../../tests/test_atomic_update.py).
