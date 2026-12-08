# Scenario API — memory branches with state-only application

Status: experimental implementation contract; API is unstable.
See [Runtime API](runtime-api-v0.1.md) and [State and Timeline](state-timeline.md).

## Example

```python
from rtnq import Timeline

live = Timeline()
with live.transaction() as tx:
    product = tx.create("Product", price=1000)

trial = live.fork()
with trial.transaction() as tx:
    tx.update(product, price=1500)

assert live.at().get(product).fields["price"] == 1000
assert trial.at().get(product).fields["price"] == 1500
report = trial.compare()
assert report.updated[0].before.fields["price"] == 1000
assert report.updated[0].after.fields["price"] == 1500
trial.commit()
```

## Contract

- `Timeline.fork(revision=None, clock=None)` captures an atomic committed
  snapshot. Omit revision to fork the current head. Historical forks are valid
  for experimentation but stale relative to an advanced live head.
- A scenario has an independent ID, base revision, local revision history and
  injectable clock (default: UTC wall clock independent of the root clock).
  Local revision zero is its base snapshot. `at(revision=...)` and
  `history()` return detached data. Historical timestamp selection for branches
  is intentionally not exposed.
- The same transaction interface creates, updates and deletes records in a
  branch. The branch and live timeline share no mutable managed values.
  Root and branches share one reentrant lock for synchronous serialization;
  do not hold transactions across awaits or external I/O. Nested or cross-branch
  transactions, live writes and new forks on the same root during an active
  transaction are rejected. Other timelines and arbitrary Python I/O remain
  outside the supported isolation contract.
- `compare()` reports net committed changes relative to the fork base, not a
  three-way merge. It includes base/live/scenario revisions, a stale flag,
  tuples of RecordDiff (before/after records) for created, updated and
  deleted records, and the ordered branch effect intents. Records are sorted by opaque ID within each category.
  Managed equality is recursive and type-sensitive; bool/int/float changes
  are distinct; same-type numeric equality follows Python (signed zero equal).
- `commit()` checks the exact live base revision under the same lock as the
  live transaction. Stale branches always raise RevisionConflict, even if no
  net changes exist. No automatic rebase. On success, all net changes become
  one live revision (or no revision if the diff is empty). Newly created
  identities are preserved; base history is never rewritten. Branch commits
  are not copied into the live log; the live commit records scenario ID, base
  revision and local final revision as provenance. For a nonempty action-only
  branch, version-1 evidence also records the ordered action commits (journal
  JSON strings in action_trace), including inputs, outputs, times and changes.
  This permits verified correction across newly applied scenarios. Manual or
  mixed branches and evidence that cannot be JSON encoded remain state-only.
  No-op/net-zero applications still create no live revision. Intermediate
  changes and create/delete pairs with no net effect are not applied as live
  revisions; full branch history is not exposed as live history.
- The branch remains open after failed commit, allowing inspection or discard.
  Successful commit or discard is terminal: status, ID and base revision are
  still readable; transaction, reads, compare, commit and discard raise
  ScenarioClosed. Closing is forbidden inside an active root or branch
  transaction. Discard never changes live state.
- Effect intents are captured in branch commits and reported by compare().
  Commit rejects any branch history containing intents. See [Effect API](effect-api-v0.1.md).
  Calling arbitrary Python I/O is not blocked. No nested branches or persistent branch history. State-only commits can be persisted by the SQLite live timeline; see [Storage API](storage-api-v0.1.md). No standalone scenario replay API or general correction of manual scenarios. See [Correction API](correction-api-v0.1.md).

See [executable example](../../examples/scenario_basics.py) and
[acceptance tests](../../tests/test_scenario.py).

## Scoped scenarios and one-action previews (DX06 candidate)

`app.scenario(revision=None, clock=None)` is a synchronous context manager
around the existing `app.fork()`. Leaving the block discards an open
branch, including after an exception. Explicit `branch.commit()` or
`branch.discard()` inside the block is respected. There is no implicit
commit, no automatic rollback of an already successful explicit commit,
and no lock held across the entire block. Existing stale-revision,
effect-intent, transaction and closed-branch guards still apply.

```python
with app.scenario(revision=1) as trial:
    trial.run(sell, product_id=product.id, quantity=2)
    report = trial.compare()
# trial is now discarded; report is detached
```

`app.simulate(action_ref, **inputs)` (or explicit name and version as two
positional arguments) forks the current committed head, executes exactly
one registered action on that branch, and returns a `SimulationPreview`:
`result` (detached action output), `state` (read-only historical-style
ModelView of the branch's final state), and `diff` (detached ScenarioDiff
including captured effects). The branch is discarded before return.
The preview cannot be applied, and effects are never dispatched by this
helper. For explicitly applying changes, multiple actions, historical
bases or custom branch clocks, use `app.scenario()` or `app.fork()`.
Business input names including revision, clock, name and version are not
reserved keyword parameters of simulate. Isolation covers RTNQ managed
state and effect intents, not arbitrary Python I/O.

```python
preview = app.simulate(sell, product_id=product.id, quantity=2)
print(preview.result)
print(preview.state.get(Product, product.id).stock)
```

See [scoped simulation tests](../../tests/test_scoped_simulation.py).
