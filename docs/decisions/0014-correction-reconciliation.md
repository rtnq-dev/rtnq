# ADR-0014: Conservative correction previews and append-only reconciliation

Status: Proposed implementation decision · 2026-11-29

Decision: Patch a selected committed snapshot, verify and rerun a registered
action suffix using recorded inputs and allocation sequences, compare with the
original head, and apply only through a new revision-checked state commit.
Reject effectful application, changed creation topology and manual suffixes.
Require reason and actor labels. Preserve recorded history.

Alternatives: Rewrite old commits; automatically compensate remote effects;
apply recorded post-images over corrected state; implement general bitemporal
fact resolution before a narrower preview.

Consequences: A testable first CORRECT mode with conservative limits.
No historical fact supersession or effective-time query semantics yet.
Plans are ephemeral and formula/code versions remain developer-managed.
See [Correction API](../specification/correction-api-v0.1.md).
