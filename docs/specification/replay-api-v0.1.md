# Replay API — versioned action verification

Status: experimental implementation contract. See [Model API](model-api-v0.1.md).

```python
from rtnq import App, model

Product = model("Product", quantity=5)
app = App("Store")
app.register(Product)

@app.action("sell", "1")
def sell(ctx, product_id, count):
    item = ctx.get(Product, product_id)
    item.quantity -= count
    return ctx.effect("notify", quantity=item.quantity)

product = app.create(Product)
intent = app.run("sell", "1", product_id=product.id, count=2)
report = app.replay(revision=2)
assert report.result == intent
```

- Register trusted synchronous functions by name and explicit version with
  app.register_action(name, version, callback) or the app.action decorator.
  A duplicate key is rejected; the implementation is not automatically archived
  or cryptographically bound to the version. The developer must preserve exact
  compatible functions and model/derived definitions across deployments.
- app.run(name, version, **inputs) invokes the registered action in one atomic
  transaction. The callback receives ActionContext with get, all, create,
  delete, effect and now. Use only the supplied context and detached inputs.
  The runtime samples its aware UTC clock once at action entry; this also
  becomes the recorded commit time. Generated identities, ordered changes,
  effect intents, inputs and return value are recorded. Return values and inputs
  must be supported managed data. Even no-op actions record a revision.
  Failed actions publish no commit. No implicit dispatch.
- scenario.run uses the same callable registered when the branch was created,
  with its own clock and staged state. State-only scenario application still
  records a net scenario.commit rather than individual registered actions.
- app.replay(revision=N) verifies one recorded registered live action using
  the exact registered version, original input values, original runtime time
  and recorded identity allocation sequences. It executes in an ephemeral
  scenario rooted at revision N-1. It compares ordered change records, ordered
  effect intent records and return value using type-sensitive equality.
  Successful verification returns ReplayReport; mismatches and execution errors
  raise ReplayMismatch. Missing version raises VersionUnavailable. Manual and
  scenario application commits are not replayable actions and raise
  ReplayUnavailable. Invalid revisions raise HistoryUnavailable.
- The private branch is discarded even after mismatch. No live commit or
  effect adapter call occurs through the supplied context. Replay never claims
  or changes the status of a live intent. The same root blocks managed live
  writes while the action executes. Previously dispatched effects are not
  undone. Direct arbitrary Python I/O and other timelines are not sandboxed.
- Reopening SQLite preserves action metadata in existing JSON commit envelopes;
  register functions again. Existing low-level commits remain readable.
  Reserved action: prefix and arguments/result metadata identify registered
  actions; low-level callers must not forge these records.
- Verification checks observed outputs, not all internal computation or
  causal ordering between state changes and effects. Read-only callbacks can
  still be nondeterministic. Use captured inputs for external readings;
  automatic input recording/fixtures, archived code and formula versions,
  general range replay and asynchronous execution remain future work. The [Correction API](correction-api-v0.1.md) implements a restricted corrected suffix replay.

See [example](../../examples/replay_basics.py) and [tests](../../tests/test_replay.py).

Scheduled action commits additionally record occurrence metadata and expose the original due time through ctx.scheduled_for. See [Scheduler API](scheduler-api-v0.1.md). Schedule creation and cancellation are not replayable actions.

## Explicit action references

```python
from rtnq import App, ActionRef, model

app = App("Store")
Product = model("Product", stock=10)
app.register(Product)

@app.action_ref("sell", "1")
def sell(ctx, product_id, quantity):
    row = ctx.get(Product, product_id)
    row.stock -= quantity
    return row.stock

product = app.create(Product)
assert app.run(sell, product_id=product.id, quantity=2) == 8
branch = app.fork()
assert branch.run(sell, product_id=product.id, quantity=3) == 5
branch.discard()
assert app.replay(revision=2).result == 8
assert sell == ActionRef("sell", "1")
```

`app.action_ref(name, version)` registers the original callback and returns an immutable, non-callable `ActionRef` containing only its explicit name and version. `ActionRef(name, version)` can also be constructed separately for modular callers; it does not register anything. The selected App or scenario resolves its own registry; a reference does not capture a callback or a live context, and does not authenticate implementation identity. A missing registration raises VersionUnavailable. Existing scenarios retain the registry captured at their creation. The original `app.action` decorator still returns the callback, and `app.run(name, version, **inputs)` remains supported. Use `app.run(ref, **inputs)`, `scenario.run(ref, **inputs)` or `app.schedule(ref, at=..., inputs=...)`; providing an additional version with a reference is rejected. A string name still requires an explicit version (omitting it now raises ValidationError instead of the earlier missing-argument TypeError). Business input fields named name/version remain valid for run because its selectors are positional-only. No automatic latest version, no implicit execution by calling a reference, no journal format change, no archived code/provenance guarantee. Replay and correction use the unchanged recorded identity and original callback path. See [reference tests](../../tests/test_action_refs.py).
