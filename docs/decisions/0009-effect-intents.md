# ADR-0009: Explicit effect intents and live dispatch

Status: Proposed implementation decision · 2026-11-29

Decision: Stage intents in the same memory commit as state. Use the same
business function with live or scenario transactions. Never automatically
dispatch from commit or reconstruction. Require explicit live dispatch of
a committed pending intent, claim under the timeline lock and invoke trusted
handlers outside it. Treat exceptions as uncertain and forbid retries in
this slice. Reject scenario application when any intents exist.

Alternatives: inline I/O, automatic dispatch at transaction exit, retry on
any exception, apply branch effects directly to the live system.

Consequences: A narrow, observable effect boundary with no claim of sandboxing
or durable delivery. SQLite outbox and status persistence, recovery,
idempotency contracts and external input fixtures require subsequent design.
See [Effect API](../specification/effect-api-v0.1.md).
