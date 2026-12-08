# ADR-0012: Lazy snapshot-scoped derived fields

Status: Proposed implementation decision · 2026-11-29

Decision: Use synchronous Python callbacks evaluated against one detached
record state. Memoize dependencies only within each read/export, detect
evaluated cycles, reject writes and unsupported results. Do not store
derived values in commits or the database. Keep the default export compatible.

Alternatives: Eager writes, persistent cache, textual expression evaluation,
cross-record reactive graph before establishing a local contract.

Consequences: Simple deterministic results for pure same-record formulas
using the registered definition. No stale persistent results, but reads
recompute and historical formulas are not versioned yet. Callback purity
is a developer contract, not a security boundary. See [Derived API](../specification/derived-api-v0.1.md).
