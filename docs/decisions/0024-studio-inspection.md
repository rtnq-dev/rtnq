# ADR-0024: Local Studio inspection before mutation controls

Status: Proposed implementation decision · 2026-11-29

Context: The integrated Time Store proved the temporal runtime on Linux
and Windows, but a generic developer tool must not depend on business
routes or infer arbitrary action arguments.

Decision: Package a separate loopback GET-only WebAdapter and static Studio
UI with no frontend dependencies. Load a trusted project's explicit
studio_app factory or exported app in a child interpreter. Inspect
committed snapshots, registered definitions and versions, schedule status
and bounded diagnostics. Do not call lifecycle hooks or derived callbacks.
Use current schema metadata and preserve original revision IDs.
Keep project loading explicit and distinguish it from nonexecuting check.

Alternatives: Attach to a running application, expose the application's
existing routes, deserialize arbitrary executable objects, or introduce
a remote authenticated server. These require additional security and
process-lifecycle decisions.

Consequences: Independent local inspection, no third-party runtime
dependencies, no write operations from Studio, no remote or live-process
attachment, no production auth. Project initialization is trusted and may
mutate state; a stale persistent handle must be reopened. Data redaction
is best-effort, not a confidentiality guarantee. Interactive replay,
scenario and correction controls require subsequent work.

See [Studio guide](../guides/studio.md).
