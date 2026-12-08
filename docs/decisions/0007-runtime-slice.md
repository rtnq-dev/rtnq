# ADR-0007: First executable runtime slice

Status: Proposed · 2026-11-29

Context: RTNQ needs a simple higher-level API and a dependable temporal core.
Implementing both together would obscure state, identity and transaction errors.

Decision: Start with a synchronous, single-process, in-memory Timeline API
using explicit context-managed transactions and defensive snapshots. Use Python
3.12+ syntax and standard library only. Record ordered changes and reconstruct
by revision or recorded time. Reject nested transactions, unsupported values
and regressing clocks. Model options belong in registration/configuration,
not field names; types are inferred without mandatory declarations.

Alternatives: Implicit writes from the start; event replay of arbitrary Python;
database-first runtime; a new language grammar.

Consequences: The first executable increment tests a narrow contract but
requires further work for models, scenarios, effects, durable storage and
application adapters. No claims of production readiness or performance.
See [Runtime API](../specification/runtime-api-v0.1.md).
