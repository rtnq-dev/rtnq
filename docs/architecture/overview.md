# Architecture

Status: proposed package boundaries; not yet implemented.

```text
Application / adapters (future web, desktop, API)
    |
    v
Programming API (models, actions, views)
    |
    v
Runtime context (mode, logical clock, identity)
    |--- State and Timeline: transactions, event records, reconstruction
    |--- Scenario: branch, compare, revision-checked commit
    |--- Effects: intents, outbox, adapters
    |--- Derived: evaluation, dependencies, validation
    |--- Correction: future reconciliation planning
    |
    v
Storage interface -> memory -> SQLite -> later PostgreSQL
```

The state/timeline layer must not depend on web or presentation tooling. Runtime owns mode checks; storage owns atomic persistence; effect adapters never receive an executable speculative intent. Keep effect processing outside the core transaction. Dependency direction should run inward; integration adapters depend on public runtime abstractions rather than the reverse.

Proposed Python source layout: `src/rtnq/{core,timeline,models,runtime,scenarios,effects,storage,corrections,cli}`. Add packages only when their responsibility is implemented. Tests mirror public behavior and persistence contracts, not internal implementation details. A separate Studio may later consume stable read-only inspection APIs.

## Key design risks

Bitemporal interpretation, versioned action replay, state explosion for branches, storage growth, stale branch commits, uncontrolled Python I/O, duplicate external effects, retention and access control. Keep these risks in review until backed by tests and operational procedures.
