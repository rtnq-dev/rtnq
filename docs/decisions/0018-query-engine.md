# ADR-0018: Detached eager temporal queries

Status: Proposed implementation decision · 2026-11-29

Decision: Expose one model-query interface on live, historical, scenario,
correction and action contexts. Capture detached read-only rows at query
creation and support eager composable filters, stable ordering, groups and
numeric aggregates. Use Python callbacks rather than a SQL-like language.

Alternatives: live mutable references, implicit refresh, SQL translation,
lazy query evaluation, custom expression parser.

Consequences: Predictable snapshot membership and stored field values across
temporal modes, with no storage-specific syntax. Memory scans and copies
are not optimized; callbacks must be pure and derived formulas are not
versioned. Indexing and streaming are future work.
See [Query API](../specification/query-api-v0.1.md).
