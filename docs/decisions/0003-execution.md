# ADR-0003: Execution modes and optional history

Status: Accepted direction · 2026-11-29

Decision: LIVE, REPLAY, SIMULATE and CORRECT are intended execution modes. Tracking history is optional. Supported business logic should be shared across modes. Speculative execution must not dispatch real effects via RTNQ adapters.

Alternatives: Require tracking on every model; separate simulation implementations.

Consequences: Define runtime context and effect boundaries explicitly. Full correction support and arbitrary Python isolation are not guaranteed by this decision.
