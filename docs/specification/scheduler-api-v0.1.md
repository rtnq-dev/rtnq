# Scheduler API — cooperative, journal-backed scheduling

Status: experimental synchronous implementation.

```python
from datetime import datetime, timezone, timedelta

@app.action("daily_report", "1")
def daily_report(ctx):
    return ctx.query(Product).sum("total")

job = app.schedule("daily_report", version="1", at="08:00", every="1 day")
preview = app.simulate_schedule(until=datetime.now(timezone.utc) + timedelta(days=7))
runs = app.run_due()
```

- Schedule one registered action version with a timezone-aware datetime at,
  optional fixed recurrence (positive whole-second timedelta or strings
  such as "1 hour", "1 day"), and optional managed inputs dictionary.
  HH:MM strings are allowed only for a daily recurrence; interpreted as UTC,
  strictly after the current clock reading. No calendar months, cron, local
  time or daylight-saving adjustment. A datetime in the past is allowed
  and becomes due immediately on polling.
- schedule returns a detached Schedule with ID, name, version, arguments,
  next_at, every_seconds and status. schedules() lists current schedules,
  including completed and cancelled ones. cancel_schedule(id) cancels active
  schedules only. Add/cancel create metadata-only commits in the timeline.
- run_due(limit=100) is explicit polling, not a background worker. Sample
  the runtime clock once per batch; execute due occurrences chronologically,
  tie-breaking by schedule ID, up to limit (1–1000). All missed occurrences
  are caught up individually; recurrence is anchored to the previous due
  time, not completion. ctx.now is the batch execution timestamp, while
  ctx.scheduled_for is the original due time (None for ordinary actions).
  Return a tuple of ScheduledRun with schedule ID, due/executed times, live
  revision and managed result. An exception stops the batch; prior successful
  commits remain. A failed occurrence remains due for the next explicit
  poll or can be cancelled. No automatic retry or failure ledger.
- Occurrence identity (schedule ID, due time) is recorded in the same
  registered action commit as business changes, effects and result. Rebuild
  cursor from the journal on reopen; no separate cursor write. The existing
  SQLite head check prevents two stale handles from committing the same
  occurrence. A losing callback may have already run before a concurrent
  commit conflict, so actions must use only managed state and effect intents.
  Reopen stale handles and register action versions again. No guarantee of
  exactly-once arbitrary Python execution or external delivery.
- simulate_schedule(until=..., limit=100) starts at current committed state,
  runs due occurrences on a private branch with logical execution time
  max(due, current clock, last live commit time), and returns a detached
  read-only state, net diff including hypothetical intents, runs with local
  branch revisions and truncated flag. The branch is discarded; no cursor,
  real state or external effect is applied. A failed action aborts the
  preview. It assumes the current registered code, inputs and schedule; not
  a prediction of future external data or manual interventions.
- Individual scheduled action revisions support app.replay with captured
  execution time and due time. Scheduling/cancellation metadata is not a
  registered action. Correction suffix propagation currently rejects schedule
  metadata and scheduled actions; it cannot revise scheduler history.
- Scheduling, cancellation, polling and preview require an idle timeline.
  Effects remain pending until separately dispatched. Only trusted
  synchronous callbacks; no worker threads, server, automatic wakeups,
  distributed leases, cron, retry policy, or automatic scheduling on startup.
  Integrate polling with a host service when appropriate.

See [example](../../examples/scheduler_basics.py), [tests](../../tests/test_scheduler.py),
[Replay API](replay-api-v0.1.md) and [Storage API](storage-api-v0.1.md).
