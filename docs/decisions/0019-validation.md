# ADR-0019: Record invariants at the commit boundary

Status: Proposed implementation decision · 2026-11-29

Decision: Add model.validate and require, using detached record values and
derived fields. Seal model rules before first use. Validate standalone
candidate assignments and final surviving changed tracked records before
publishing a commit. Install the guard on App timelines and inherit it in
scenarios, including reconciliation paths.

Alternatives: enforce default types automatically, validate each staged
assignment, validate the entire database on every commit, or add a DSL.

Consequences: Grouped changes may temporarily violate invariants, but invalid
final states cannot commit through the registered model guard. Rules are
record-local, synchronous and developer-versioned; no cross-record constraints
or untrusted-code isolation. See [Validation API](../specification/validation-api-v0.1.md).
