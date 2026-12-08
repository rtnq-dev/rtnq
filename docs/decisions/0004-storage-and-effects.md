# ADR-0004: Ordered commits and controlled effects

Status: Proposed · 2026-11-29

Decision: Start with revision-ordered atomic change records; retain recorded and effective time metadata. Reconstruct by applying recorded changes. Use a transaction/outbox boundary for live effects; reject stale branch commits and external-effect branch commits in the first milestone.

Alternatives: Store only latest state; re-run arbitrary Python for every historical query; automatically merge speculative effects.

Consequences: Explicit history and revision conflicts are testable. Storage growth, privacy, full bitemporal semantics and compensation require further design. SQLite follows a memory adapter; no production guarantees yet.
