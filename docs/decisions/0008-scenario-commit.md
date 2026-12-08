# ADR-0008: State-only scenarios and strict commit

Status: Proposed implementation decision · 2026-11-29

Context: A safe first simulation API should preserve historical live state
while allowing explicit application of a hypothetical result.

Decision: Branch from a committed snapshot with independent revisions and
clock, sharing only a synchronous serialization lock with the root.
Compare net changes by stable record identity and type-sensitive value
equality. Commit exactly one net state transaction against the unchanged
base revision; empty commits close the branch without advancing the root.
Discard and commit close the branch. Reject stale branches and effect intents.

Alternatives: Copy every branch commit into live history; automatic three-way
merge; direct global context switching; separate locks with lock ordering.

Consequences: Simpler observable semantics and conflict checks. No automatic
rebase, retained branch audit log after closure, persistence, or sandbox
guarantee. Future effect approval and durable branch audit require separate
design. See [Scenario API](../specification/scenario-api-v0.1.md).
