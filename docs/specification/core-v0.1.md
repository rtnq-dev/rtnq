# Core specification v0.1

Status: draft for review (2026-11-29). Normative words MUST, SHOULD and MAY describe the proposed target, not current implementation behavior.

## Scope

The first milestone is a local, single-process temporal runtime with managed data, explicit atomic actions, immutable event records, deterministic replay, and isolated scenario state. In-memory storage is acceptable for initial tests; SQLite persistence is a subsequent acceptance target. No distributed writes, general-purpose web UI, automatic compensation or untrusted code execution is required for the first milestone.

## Concepts

| Concept | Responsibility |
| --- | --- |
| App | Owns registered models, actions, configuration and storage. |
| Model | Identified managed state, with optional temporal tracking. |
| Action | Named operation with atomic state changes and effect intents. |
| Timeline | Ordered committed events and queryable historical state. |
| Clock | Explicit, timezone-aware logical time source. |
| Scenario | Private branch anchored at a committed revision. |
| Effect | Declared interaction with the outside world. |
| Derived | Read-only computation based on model state. |
| Correction | Explicit revision of a fact and a proposed reconciliation. |

## Execution modes

| Mode | State | Effects | Meaning |
| --- | --- | --- | --- |
| LIVE | Committed state may change atomically | Dispatch after commit, when configured | Actual operation |
| REPLAY | Private reconstruction only | Never dispatch | Reconstruct recorded changes or verify recorded execution |
| SIMULATE | Isolated branch only | Capture intents; use fixtures for external inputs | Hypothetical result |
| CORRECT | Private correction plan until authorized live application | Capture compensation intents | Revised historical model and present-day correction |

Mode is runtime context, not a mutable global setting. A branch must not share mutable managed state with LIVE. Mode restrictions apply to supported runtime operations only. Unrestricted Python can bypass the effect API; temporal actions must obey the deterministic execution contract. Process isolation with denied network and restricted filesystem access is a future security requirement for untrusted workloads.

## Invariants

- A failed action MUST leave no committed state changes or dispatchable effect intents.
- A historical query MUST NOT silently substitute present-day state for missing history.
- A replay MUST fail explicitly when required data or compatible logic is missing.
- Simulation MUST NOT dispatch live effects via RTNQ adapters.
- Scenario application MUST validate its base revision atomically with the live write.
- Recorded history MUST NOT be rewritten by ordinary correction operations. Explicit retention and privacy policies are separate.
- Derived values MUST be recomputed from the selected state and compatible version of logic; cycles MUST be rejected or reported.
- Unknown or unsupported inputs MUST produce explicit errors, not fabricated results.

## Error categories (proposed)

`ValidationError`, `HistoryUnavailable`, `RevisionConflict`, `NonDeterministicInput`, `ReplayMismatch`, `EffectNotAllowed`, `VersionUnavailable`, `UnsupportedValue`, `DerivedCycle`.

## Out of scope for v0.1

Automatic rebase/merge, general retrospective business-logic rewriting, arbitrary correction propagation, exactly-once remote operations, production multi-tenancy, full bitemporal queries, distributed ordering, scheduling, frontend rendering and deployment tooling. Preserve metadata needed for later milestones, without claiming these features work.

## Acceptance

See [State and Timeline](state-timeline.md) and [Quality](../engineering/quality.md). Public API remains unstable until implementation-backed documentation exists.
