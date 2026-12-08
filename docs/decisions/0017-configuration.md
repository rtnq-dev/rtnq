# ADR-0017: Explicit configuration snapshots and secret bindings

Status: Proposed implementation decision · 2026-11-29

Decision: Use stdlib TOML and explicit profile/environment resolution.
Infer scalar override types from settings. Keep secrets in a separate
environment-only namespace, omit values from repr, and atomically replace
configuration snapshots outside App sessions and transactions.

Alternatives: implicit global settings, dotenv loading, automatic database
reconfiguration, recording configuration and secrets in the temporal log.

Consequences: Predictable deployment setup without runtime dependencies.
Configuration is not temporal; deterministic actions require explicit inputs.
Secret handling is not encryption or a sandbox.
See [Configuration API](../specification/config-api-v0.1.md).
