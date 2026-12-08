# State and Timeline Engine

Status: proposed design. This document narrows the first implementation to testable semantics.

## 1. State representation

Every managed model instance has a stable ID, model/schema identity, serialization version and a map of supported values. Begin with null, boolean, integer, finite float, string, lists and string-keyed maps. Explicit codecs for Decimal, UUID and timezone-aware datetime are proposed; money examples use integer minor units until a Decimal codec is available. Distinguish bool from int. Reject arbitrary objects, non-finite floats, cycles and unsupported keys. Copy values on write and return immutable snapshots or defensive copies on read; mutating a nested list obtained from a getter must not bypass recorded changes. Standard, untracked Python objects are not magically historical.

## 2. Transactions and event envelope

A successful action produces one atomic commit, which may contain multiple ordered state changes and effect intents. Each commit includes:

| Field | Meaning |
| --- | --- |
| commit_id | Unique opaque identity |
| timeline_id | Identity of owning timeline |
| revision | Strictly increasing integer within a live timeline |
| parent_revision | Optimistic concurrency base |
| recorded_at | UTC time when commit is recorded |
| effective_at | Intended business-valid time (reserved in v0.1) |
| action_id / action_version | Named logic identity and immutable version reference |
| schema_version | State format identifier |
| inputs | Serialized explicit inputs; subject to data policy |
| changes | Ordered create/update/delete operations with stable model IDs |
| effect_intents | Durable descriptions of requested external operations |

Use a transaction containing the event append, current-state projection update, revision check and durable effect outbox insertion. No effect handler runs inside a speculative transaction. Failed operations roll back the entire unit. For in-memory tests simulate atomicity with one serialized writer; SQLite must use real transactions. Revision establishes commit order even when timestamps collide. Do not use wall-clock time as a concurrency token.

## 3. Two meanings of history

- **Recorded time:** what had been committed by a particular revision or recorded timestamp. v0.1 supports this via ordered replay of changes. At equal timestamps, include all commits up to that timestamp; use revision for precise selection.
- **Effective time:** what facts are considered valid for a particular business instant, as known at a particular recorded instant. Reserve metadata now, implement full bitemporal semantics later.

Example: a price valid from 1 November is learned on 29 November. A query for what was known on 10 November must not see the late fact. A corrected query for 10 November as known on 29 November may see it. The first milestone does not support this second query. Reject retroactive effective-time writes rather than silently treating them as ordinary historical edits.

## 4. Reconstruction and replay

`at(revision=...)` reconstructs committed state from the initial state and ordered change records; it does not run actions or call external APIs. The [Replay API](replay-api-v0.1.md) can additionally verify individual registered actions with their registered versions, recorded clock and captured inputs, comparing changes, effects and results. This is separate from applying state records; do not claim verifying action determinism when only reconstructing deltas. Snapshot checkpoints are optional performance optimizations and never the sole source of history before retention policies are defined.

## 5. Scenario contract

1. Create a scenario at an explicit base revision, initially the live head. Copy or use copy-on-write managed state. Assign a separate identity and logical clock.
2. Execute actions on branch state. Record branch changes and effect intents privately. Reading live mutable state from an action is outside the supported contract.
3. Compare base state, hypothetical branch result and current live revision. Report created, updated and deleted model records by identity, and list planned effects separately.
4. Discard has no live changes. Commit is explicit and authorized; the runtime must compare the live head with the base under the same transaction used to apply changes. If it differs, reject the entire commit with `RevisionConflict`. No automatic rebase in v0.1.
5. v0.1 permits state-only scenario commits. If a scenario contains external effect intents, reject commit until a separate effect approval and revalidation design is implemented. Never automatically replay branch effects as real calls.

## 6. Determinism boundary

Actions may use managed state, serialized inputs, pure computations and a runtime clock. Nondeterministic reads (random numbers, external services, files, environment) must be supplied as explicit recorded inputs or deterministic fixtures. Replay without needed inputs or compatible logic fails. Identifying arbitrary Python side effects or proving purity is not promised. Do not run untrusted code in-process.

## 7. Correction design direction

The first [Correction API](correction-api-v0.1.md) supports patching a committed snapshot, re-executing a registered action suffix and appending a state-only reconciliation. It does not implement the following full effective-time design.

Corrections append a record that supersedes a specific fact revision, with explicit effective time, recorded time, reason and actor. A future engine will resolve the fact set as known at a selected recorded revision, apply historical versioned rules, and compare the revised result with actual committed history. A correction plan is not a rewrite of actual past effects. Any present-day reconciliation must be validated and separately committed. An irreversible or uncertain effect must be reported for human review; compensation is domain-defined. Ordering of revised facts, changes in rule versions and downstream dependencies require a dedicated RFC before implementation.

## 8. Storage evolution

Start with an in-memory repository contract. Add SQLite with transaction tests, integrity checks, migration versions and reopen/recovery tests. PostgreSQL is a later adapter, not a dependency of the core. Keep schema version and logic version distinct. Serialization must be safe and deterministic for supported values; never deserialize untrusted pickle data.

## 9. Required acceptance cases

- Create a tracked product, commit two price updates, query all three revisions and verify the original state is unchanged.
- Reconstruct a state containing nested managed values; check mutation isolation.
- Failed multi-model action leaves revision, state and outbox unchanged.
- Two commits with equal recorded times are ordered by revision.
- Fork, change branch price, compare, discard; live state is identical.
- Apply a state-only branch with matching revision; changes are atomic.
- Apply a stale branch; reject with no partial writes.
- Capture a simulated external effect intent; prove adapter was not called and branch commit is rejected.
- Reopen SQLite after a successful commit; reconstructed state matches live projection.
- Query missing history and unsupported retroactive writes; return explicit errors.

These tests are requirements, not executed results.
