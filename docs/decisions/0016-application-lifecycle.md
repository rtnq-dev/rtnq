# ADR-0016: Explicit synchronous application sessions

Status: Proposed implementation decision · 2026-11-29

Decision: Add app.launch and app.session with ordered resource factories,
startup and shutdown hooks, reverse cleanup and preserved failures. Keep
lifecycle separate from temporal actions and transaction atomicity.
Use cleanup-only context managers and owner-thread resource access.

Alternatives: implicit global startup, async-first lifecycle, automatic
transaction wrapping, dependency injection container.

Consequences: Simple local application entry point with predictable
cleanup after ordinary errors and interrupts. Resources are not replayable;
startup failure skips stop hooks, and hard process termination is outside
the guarantee. No production supervisor yet.
See [Lifecycle API](../specification/lifecycle-api-v0.1.md).
