# ADR-0022: Local synchronous web adapter

Status: Proposed implementation decision · 2026-11-29

Decision: Provide decorator routes and JSON responses on a loopback-only
standard-library development server. Keep web routing separate from business
transactions and action versions. Explicitly reject overlapping routes,
invalid JSON and cross-origin requests. No implicit deployment.

Alternatives: adopt an existing production ASGI framework immediately,
create an async server, or automatically wrap every request in a transaction.

Consequences: Runnable local APIs without third-party runtime dependencies;
not a production server or security boundary. Production adapters, identity,
authorization and browser UI tooling remain future work.
See [Web API](../specification/web-api-v0.1.md).
