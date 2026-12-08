# Logging API — structured temporal diagnostics

Status: experimental synchronous implementation.

```python
app.log.info("Application started")
app.log.warning("Low inventory", count=3)
app.log.error("Operation failed")
app.log.set_level("DEBUG")

@app.action("report", "1")
def report(ctx):
    ctx.log.info("Generating report")
    return ctx.query(Product).count()

print(app.log.to_json())
```

- Each App owns a thread-safe bounded in-memory Logger (1000 records by
  default). A standalone Logger accepts a capacity from 1 to 100000.
  DEBUG, INFO, WARNING, ERROR, CRITICAL thresholds are explicit; default INFO.
  records() returns detached copies; to_json() exports JSON Lines; dropped
  counts evicted records. No implicit console, file, network or database I/O.
- Every high-level ModelView transaction logs a DEBUG start and INFO success
  or ERROR failure after commit/rollback. The root log is shared with private
  scenarios. Events include wall-clock UTC timestamp, sequence, mode, timeline
  ID, operation ID, optional parent operation ID, action/version, kind and
  base revision. Terminal fields contain resulting revision, monotonic
  duration in milliseconds and failure class name (not exception text).
  A success need not create a revision. Branch revisions are local.
- Explicit app.replay and app.correct also record enclosing verification or
  preview operations, with nested action events. Scenario application and
  correction state application log separately. CORRECT preparation can
  include REPLAY verification events. Scheduler executions inherit LIVE or
  SIMULATE. Direct low-level Timeline writes, lifecycle hooks and effect
  dispatch are not automatically instrumented in this increment.
- ctx.log and app.log within a managed transaction inherit its diagnostic
  scope. Outside operations app.log uses LIVE without an operation ID.
  No logging changes the business journal or effect intent list. Logs survive
  rollback in the in-memory buffer and are not replay outputs; they may be
  lost on process exit. Use explicit exports if required.
- Automatically logged metadata excludes action arguments/results,
  model data, effect payloads and exception text. Explicit structured fields
  are copied and recursively mask keys containing normalized sensitive
  terms (password, passwd, secret, token, API key, authorization, cookie,
  credential, private key). This is heuristic, not a data-loss prevention
  guarantee: free-text messages, field names, action names and values
  under other keys may disclose secrets. Never log secret values or
  sensitive data in messages or arbitrary fields. No automatic encryption.
- Manual log fields must be supported managed values. No logging sink callbacks,
  file rotation, external collector, distributed tracing or persistent logs
  yet. Trusted code must not use logs as replayable state or branch on them.

See [example](../../examples/logging_basics.py), [tests](../../tests/test_logging.py)
and [Replay API](replay-api-v0.1.md).
