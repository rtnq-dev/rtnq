# Runtime API — first implementation contract

Status: proposed implementation design; public APIs are unstable. This contract
narrows the first executable slice of the [State and Timeline Engine](state-timeline.md).
The full [core specification](core-v0.1.md) remains the target, not a claim of implemented features.

## Public application API (implemented subset)

The App, model and derived subset is implemented; see [Model API](model-api-v0.1.md) and [Derived API](derived-api-v0.1.md).

```python
from rtnq import App, model, derived

app = App("store")
Product = model("Product", name="", price=0, quantity=0,
                total=derived(lambda p: p.price * p.quantity))
app.register(Product, history=True)
product = app.create(Product, name="Laptop", price=1000, quantity=5)

with app.transaction():
    product.price = 1200
    product.quantity = 4

past = app.timeline.at(revision=1)
```

Model name is positional; field names are keyword arguments. History is an
application registration option, not a reserved field name. Model creation and
attachment are explicit. Defaults infer types for developer tooling and
validation metadata, but do not impose stable types by default. Ordinary Python
typing remains dynamic; an opt-in strict schema is a later proposal. Derived
callbacks are read-only by contract, not proven pure by the runtime. No eval.

The high-level API is deliberately separate from the lower-level Timeline API so
that we can establish storage and execution invariants before introducing
contextual model references, derived fields or implicit single-write transactions.

## First executable slice: Timeline

```python
from rtnq import Timeline

timeline = Timeline()
with timeline.transaction(action="add_product") as tx:
    product = tx.create("Product", name="Laptop", price=1000, quantity=5)

with timeline.transaction(action="reprice") as tx:
    tx.update(product, price=1200)

assert timeline.at(revision=1).get(product).fields["price"] == 1000
assert timeline.at().get(product).fields["price"] == 1200
```

- A timeline starts at revision zero with an empty state. All records written
  through this low-level API are tracked. There is no implicit app registration.
- A transaction stages changes against a private copy of the head. Creation
  returns an opaque ID. Updates replace explicitly named fields; deletion removes
  a record. Reads via tx.get see staged values. Snapshot reads see committed state.
- The context manager is the atomic boundary. If an exception escapes, staged
  writes are discarded. An empty manual transaction does not create a revision; an effect-only transaction, registered action or applied correction does.
  An explicit nonempty update is recorded even if values are equal.
- A single-process memory backend serializes writers and readers with a
  reentrant lock. Nested transactions on the same timeline are rejected; do not
  hold a transaction open across await, threads, external I/O or user interaction.
  A transaction handle is valid only in its owning thread and active context.
- Inputs and field values are recursively copied and validated. Exact builtin
  null/bool/int/finite float/str/list/dict with string keys are supported; reject
  cycles, unknown objects, non-finite numbers and excessive nesting. Reading
  returns a defensive copy. Changing returned values cannot alter live history.
- A commit carries timeline and commit IDs, revision, parent revision, UTC
  recorded timestamp, reserved effective timestamp equal to recorded time,
  action name/version, schema version, explicit input metadata and ordered
  post-image changes or deletion markers, and staged effect intents.
  Manual action labels are not evidence of deterministic execution. Registered actions can be verified via the [Replay API](replay-api-v0.1.md).
- The injected clock must return an aware datetime. Normalize to UTC, permit
  equal timestamps, reject a clock regression before publishing state. Revision
  ordering is authoritative. A time query includes all commits with recorded
  time at or before the requested instant. Before the first commit, return
  revision zero. Invalid revisions raise HistoryUnavailable; never substitute
  the head. Snapshot lookups of missing identities raise KeyError.
- Snapshot reconstruction applies stored changes, not Python business logic.
  History returns detached commit copies. Internal data structures are not an
  adversarial security boundary.
- The first implementation supports memory and SQLite, is synchronous and intentionally not
  optimized. Full snapshots, log replay and copies favor correctness over scale.
  SQLite provides restart persistence; no exactly-once external effect delivery,
  archived code, versioned formulas, scheduling or full bitemporal correction is provided.

## Next increments

1. Verify state reconstruction, isolation and rollback with automated tests.
2. State-only fork / compare / discard / revision-checked commit: see [Scenario API](scenario-api-v0.1.md).
3. Effect-intent capture and explicit in-memory live dispatch: see [Effect API](effect-api-v0.1.md).
4. Optional SQLite persistence and restart tests: see [Storage API](storage-api-v0.1.md).
5. Initial App and model factory: see [Model API](model-api-v0.1.md). Derived fields: see [Derived API](derived-api-v0.1.md).

Single-action version-aware replay verification: see [Replay API](replay-api-v0.1.md). Conservative historical patch reconciliation: see [Correction API](correction-api-v0.1.md). Full bitemporal semantics remain a separate milestone. See the [roadmap](../../ROADMAP.md) for future direction.

## Bounded committed history

Timeline.history(after=0, through=None) and Scenario.history(after=0, through=None) return detached commits in ascending revision order, with the lower bound excluded and the upper bound included. None through means the captured committed head; both bounds must be exact integers satisfying 0 <= after <= through <= head. Equal bounds yield an empty tuple. Invalid bounds raise HistoryUnavailable; no-argument history remains unchanged. Scenario bounds use branch-local revisions. Staged writes are not included. Only selected commits are copied, under the existing lock. This is not indexed historical state reconstruction, retention, or cross-process refresh.
