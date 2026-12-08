# ADR-0010: SQLite event log and persistent effect claims

Status: Proposed implementation decision · 2026-11-29

Decision: Use the standard-library SQLite backend, optional through
Timeline(database=...). Store one versioned JSON event log per file, reconstruct
the projection at open, and persist effect status in a separate indexed table.
Append with atomic revision checks and persist pending intents in the same
database transaction. Claim an effect durably before invoking a trusted handler.
Do not automatically retry a running or uncertain operation after interruption.

Alternatives: Persist mutable objects with pickle; store only current state;
implement a distributed store or automatic recovery first.

Consequences: Restart-safe history and conservative cross-handle conflicts
without an extra service. Local state may be stale until reopened. Branches
remain ephemeral. Full log reconstruction is not optimized. Durable claim
does not establish external exactly-once delivery; reconciliation, migrations,
retention, encryption and operational backup policies are future work.
See [Storage API](../specification/storage-api-v0.1.md).
