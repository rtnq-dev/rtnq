# Correction API — historical patch and append-only reconciliation

Status: experimental state-only implementation. See [Replay API](replay-api-v0.1.md).

```python
plan = app.correct(revision=1, model=Product, record_id=product.id,
                   changes={"price": 120}, reason="Incorrect price",
                   actor="operator")
preview = plan.at().get(Product, product.id)
report = plan.compare()
if not report.requires_effect_review:
    plan.commit()
else:
    plan.discard()
```

- Patch existing stored fields of one registered record in the committed
  snapshot **after** the selected revision. The target action itself is not
  re-executed. The patch is not an effective-time fact or a rewrite of history.
  A reason and caller-supplied actor label are required; authentication and
  authorization are the application's responsibility.
- Every later revision must be an ordinary registered action or a scenario
  application with a version-1 action-only trace. Exact action versions must
  be available. Verify each original action first; for scenarios verify every
  recorded action and the final state against the original live snapshot.
  Then execute the suffix sequentially on the corrected branch using original
  arguments, action times and allocation sequences. Scenario actions execute
  in an isolated scratch branch with their original independent clock; merge
  its net state at the original live apply time. Unknown versions, manual
  commits, legacy or mixed/manual scenarios, and prior correction commits
  in the suffix are rejected. Errors abort preparation without publishing state.
  No newly generated effect identity is allowed.
- Reuse original creation IDs in their recorded order. Reject changed
  creation counts or model order; developers must ensure semantic identity
  remains the same for each creation position. Additional effect allocations
  beyond the recorded sequence fail closed. Removed or changed effect
  intents are visible in reports. Arbitrary Python is not sandboxed.
- The plan holds detached snapshots keyed by original revision numbers from
  target to captured head. Its at() returns a read-only hypothetical view;
  default selects the corrected head. compare() returns a detached report of
  net created/updated/deleted records relative to the original head and
  original/corrected return values and effect intents for each replayed step.
  A scenario step has kind="scenario", action_count, and ordered lists of
  original/corrected results. Ordinary steps have kind="action" and count 1.
  Original target-revision intents are reported separately.
- No live effects are dispatched or undone. Any intent in the target or
  original/corrected suffix blocks application, even if identical or pending.
  Reconciliation of actual external outcomes and compensation are manual
  domain decisions; there is no override in this API. Earlier revisions
  are outside the analyzed interval.
- Commit explicitly applies net state changes as one new correction.apply
  revision, even when there are no net changes. Require unchanged head under
  the live lock and SQLite write transaction. The new commit contains reason,
  actor label, correction ID, target commit/revision, base revision, patch,
  replayed revision list and net changes. It does not change earlier commits
  or their recorded/effective times. The plan remains open after a failure;
  success or discard closes it. SQLite persists the applied commit, not the
  open plan or full hypothetical intermediate snapshots.
- No automatic code/formula archival, arbitrary propagation across manual
  changes, full bitemporal query, compensation, durable correction plan,
  identity matching beyond positional reuse, or production authorization.

See [example](../../examples/correction_basics.py) and
[tests](../../tests/test_correction.py).

Correction currently rejects scheduler metadata and scheduled action commits in the suffix; see [Scheduler API](scheduler-api-v0.1.md).

## Application correction policies

```python
@app.correction_policy
def price_only(review):
    require(review.request["model"] == "Product", "Unsupported model")
    require(set(review.request["changes"]) == {"price"}, "Only price can be corrected")
    for revision in range(review.request["target_revision"], review.request["base_revision"] + 1):
        before = review.original_at(revision=revision)
        after = review.corrected_at(revision=revision)
        # Inspect application-specific invariants in these read-only views.
```

Import require from rtnq. Registered synchronous callbacks run in registration order after a successful hypothetical preview and again before live application, under the live lock and an active-operation guard. They receive CorrectionReview: phase (preview/apply), detached request provenance, detached target commit, compare(), original_at() and corrected_at() (bounded to the correction interval, default head). Raise RuleViolation using require() to reject; return None to accept. A rejection publishes no live state; an apply rejection leaves the existing plan open. Policies registered after preview also run at apply. The same App.correct and plan.commit path is used by Studio. Existing stale-head, effect-review and final-state guards remain authoritative. Policies cannot use normal public write/fork/registration APIs during review, but arbitrary trusted Python and external I/O are not sandboxed. Policies should be deterministic, side-effect-free and registered when constructing the app; do not rely on actor labels as authentication. Policies are not persisted or automatically versioned. No pre-replay policy hook or automatic semantic identity matching in this increment. Application code must register its actual domain rules; the framework does not infer them.
