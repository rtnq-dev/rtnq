# ADR-0020: Journal-backed cooperative scheduler

Status: Proposed implementation decision · 2026-11-29

Decision: Store schedule creation/cancellation and successful occurrence
identity in the existing revision log. Advance a cursor only through a
committed registered action. Poll explicitly, use fixed UTC intervals and
bounded catch-up, and preview future runs in a discarded scenario.
Expose scheduled due time separately from recorded execution time.

Alternatives: in-memory timers, a second database cursor, background worker,
local-calendar recurrence, or automatic effect delivery.

Consequences: Restart-safe committed occurrence tracking with existing
storage conflict protection. No automatic service execution, distributed
exactly-once callback guarantee, correction of scheduling metadata or
calendar/DST recurrence. See [Scheduler API](../specification/scheduler-api-v0.1.md).
