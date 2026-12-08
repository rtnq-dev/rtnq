# ADR-0011: Callable model definitions and explicit views

Status: Proposed implementation decision · 2026-11-29

Decision: Infer default type metadata without enforcing fixed types.
Provide callable standalone models and an App registry for tracked models.
Use attribute-based bound references and implicit single-write transactions;
group multiple writes explicitly. Historical views are read-only, scenarios
have separate references, and no global context switches occur.

Alternatives: Mandatory classes, generated constructors, global context
routing, implicit in-place nested mutation tracking.

Consequences: Simple Python syntax, predictable write boundaries and explicit
branch identity. Model schemas must be registered on reopen. Registered
untracked models, migrations and derived values need additional design.
See [Model API](../specification/model-api-v0.1.md).
