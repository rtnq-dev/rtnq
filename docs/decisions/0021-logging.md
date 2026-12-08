# ADR-0021: Separate bounded diagnostics with temporal operation context

Status: Proposed implementation decision · 2026-11-29

Decision: Keep diagnostic logs separate from the commit journal. Use a bounded
thread-safe buffer, context-scoped metadata and explicit JSON Lines export.
Record transaction outcomes after commit/rollback and distinguish temporal
modes. Do not automatically capture inputs, results or exception text;
mask common sensitive field names.

Alternatives: Persist logs as business records, use global logging configuration,
or send all events to an external collector.

Consequences: Replay and simulation can be diagnosed without changing business
state; logs are ephemeral and redaction is heuristic. No collector or automatic
persistent logging. See [Logging API](../specification/logging-api-v0.1.md).
