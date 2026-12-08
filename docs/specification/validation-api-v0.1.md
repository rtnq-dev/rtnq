# Validation API — record invariants

Status: experimental synchronous implementation.

```python
from rtnq import App, model, require

Product = model("Product", name="", price=0, quantity=0)

@Product.validate
def validate_product(p):
    require(bool(p.name), "Name is required")
    require(p.price >= 0, "Invalid price")
    require(p.quantity >= 0, "Invalid quantity")

app = App("Store")
app.register(Product)
product = app.create(Product, name="Laptop", price=1000)
```

- Register synchronous validators in order using the model's validate decorator
  before the first registration attempt or standalone construction attempt.
  Model definitions are then sealed. Defaults alone need not satisfy rules.
  A validator receives a detached read-only record facade, including derived
  fields and id (None for standalone objects). Validators return None; use
  require(exact_bool, nonempty_message) to raise RuleViolation, a subtype of
  ValidationError. Invalid callback contracts raise ValidationError. Callback
  exceptions propagate. Validation stops at the first failure.
- Standalone model creation and each standalone assignment validate the
  candidate state before publication. Tracked models validate surviving changed
  records at the end of each transaction, after the public handle is closed
  and before committing to memory or SQLite. Grouped transactions may contain
  temporarily invalid states; only the final state is checked. Intermediate
  change post-images in a commit are not individually validated. Deleted
  records are not checked. Untouched records are not revalidated on each commit.
- The App-installed commit guard covers registered model records including
  writes through its underlying Timeline, scenario transactions and
  applications, registered actions, replay and correction application.
  Registration validates matching current records before adding a model to
  the registry. Opening SQLite alone does not validate unregistered records;
  historical reads do not enforce current business rules. The standalone
  lower-level Timeline has no business rules without an App registry.
- Failure aborts the whole transaction including staged effect intents.
  A rejected scenario or correction application remains open. During replay,
  failed validation may be wrapped in ReplayMismatch; corrected suffix
  execution failures may be wrapped in CorrectionUnavailable.
- Custom validators are same-record checks, not global uniqueness, foreign keys,
  deletion policies or authorization. Declarative unique/reference constraints
  are application-wide checks described below. They are developer-supplied pure
  synchronous functions, not a Python sandbox. Do not read changing external
  state, write other objects, send requests, or capture live resources in a
  rule. Use explicit action inputs for reproducible decisions. Rule and formula
  code are not archived or versioned automatically. Error messages are
  developer-controlled; do not include secrets.
- Default type inference remains descriptive unless .strict() is enabled
  before first use. Exact non-None inferred stored types are checked before
  custom rules at the same validation boundary; see [Model API](model-api-v0.1.md). No automatic type coercion, schema
  migration, aggregate rule errors or async validation.

See [example](../../examples/validation_basics.py), [tests](../../tests/test_validation.py)
and [Model API](model-api-v0.1.md).

## Declarative field rules

Use field(default, nonempty=False, min=None, max=None, choices=None) as a model default. The default is defensively copied. A default may violate a rule (e.g. empty text), so creation must supply a valid value. Invalid declarations reject immediately. Nonempty requires exact string with at least one non-whitespace character, without normalization. Min/max are inclusive finite int/float bounds, excluding bool; values must be exact int or float when a bound is present. Choices must be a nonempty list/tuple of scalar managed values (None, bool, int, finite float, str); membership compares both type and value. Choices are captured at declaration. Strict inferred types, when enabled, run first, then field rules in declaration order, then custom validators. A failed field rule raises RuleViolation. No coercion. Rules run at the existing final-state boundary and do not validate historical reads or intermediate transaction post-images. They are not persisted, automatically versioned, cross-record constraints or migration rules.

## Application-wide uniqueness and references

```python
Category = model("Category", code=field("", nonempty=True, unique=True)).strict()
Product = model("Product", sku=field("", nonempty=True, unique=True),
                category_id=field("", references="Category"), price=field(0, min=0)).strict()
app.register(Category)
app.register(Product)
category = app.create(Category, code="COMPUTERS")
product = app.create(Product, sku="LAPTOP-001", category_id=category.id)
```

Unique values are scalar managed values, compared by exact type and value within a model and field. Multiple None values are allowed; combine with strict or nonempty to disallow null. References store opaque nonempty string record IDs or None; the target model name must be registered first (self-reference allowed). No implicit traversal or automatic conversion of ModelInstance to ID. A non-None reference must resolve to an existing record of the declared model. Reference field with a non-None strict default or nonempty rule cannot be null. Standalone records validate scalar/ID shapes but cannot verify cross-record constraints.

The App checks the entire final staged projection after record-local validation and before persistence, including deletions. Atomic swaps and coordinated reassignments/deletions are allowed; deleting a referenced record without resolving dependents fails. The same guard is inherited by scenarios and used during replay, correction, and application to live state. Registration checks current records against the candidate registry before publishing the definition. Unregistered models have no declared schema rules; do not write application data through unregistered definitions. Definitions and rules are not persisted or versioned automatically, and historical reads are not revalidated. Enabling constraints on legacy data requires compatibility and replay review. Current implementation scans staged records with a temporary uniqueness map, not a persistent database index. No composite uniqueness, cyclic multi-model registration, cascade, reverse navigation, schema migrations, or authorization.
