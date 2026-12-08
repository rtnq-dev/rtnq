# ADR-0013: Versioned registered actions and isolated replay

Status: Proposed implementation decision · 2026-11-29

Decision: Register synchronous business callbacks under explicit name/version.
Record validated arguments and result alongside ordered changes and intents.
Capture action time at entry and replay using recorded IDs and time from the
parent snapshot. Compare observable outputs type-sensitively, discard the
private branch, and never dispatch during replay through the managed API.

Alternatives: state reconstruction alone; rerun latest logic; automatic
source hashing; replay against live storage.

Consequences: Single-action verification with no storage format migration.
Exact executable code and model versions must be retained by developers;
no guarantee of purity, code integrity, or arbitrary Python isolation.
Correction and multi-action replay require further design.
See [Replay API](../specification/replay-api-v0.1.md).
