# ADR-0023: Versioned action traces for applied scenarios

Status: Proposed implementation decision · 2026-11-29

Context: State-only scenario application previously retained final record changes
but not the actions needed to propagate a historical correction. Time Store
manual testing exposed this limitation.

Decision: For newly applied, nonempty action-only scenarios, persist version-1
ordered journal evidence in the scenario.commit input map. Keep the original
net state and strict base revision guard. Re-execute each recorded action in an
isolated branch from the original parent, compare ordered changes and results,
and verify the final state against the recorded live snapshot. Then repeat on
the corrected state with original action times and allocation identities.
Apply the corrected net changes at the original live application time. The
same root lock and validation rules apply. No effects may be introduced.

Alternatives: Reapply full record post-images (loses corrected fields), infer
actions from state differences (ambiguous), rewrite old revisions (violates
append-only history), or implement general bitemporal reconciliation first.

Consequences: The existing SQLite schema is unchanged; traces increase journal
size and contain managed action data, not executable code. Legacy, manual and
mixed scenario histories cannot be reconstructed reliably. Net-zero applications
still create no revision. Prior correction commits, scheduler metadata and
scheduled actions remain unsupported in correction suffixes. No standalone
scenario replay API, code archival or external compensation is added.

Extends [ADR-0008](0008-scenario-commit.md) and
[ADR-0014](0014-correction-reconciliation.md).
See [Correction API](../specification/correction-api-v0.1.md).
