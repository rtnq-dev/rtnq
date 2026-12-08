# Application lifecycle API

Status: experimental synchronous implementation.

```python
from contextlib import contextmanager
from rtnq import App

app = App("Store")

@app.resource("messages")
@contextmanager
def messages(app):
    buffer = []
    try:
        yield buffer
    finally:
        buffer.clear()

@app.on_start
def startup(app):
    print("Starting")

@app.on_stop
def shutdown(app):
    print("Stopping")

def main(app):
    app.get_resource("messages").append("Hello")

app.launch(main)
```

- App.launch(callback) runs a synchronous entry point receiving the App and
  returns its result after cleanup. App.session() is the equivalent context
  manager for external entry points. Existing direct App APIs remain available
  outside sessions. App.run(name, version, **inputs) still executes an action.
- States: idle, starting, running, stopping, then idle. A session can be
  repeated, but cannot overlap or nest on the same App. Start outside an
  active live or scenario transaction. Register hooks and resources while idle.
- Resource factories receive the App and return synchronous context managers.
  Acquire in registration order, then invoke start hooks in registration order.
  Resources are accessible by name on the owning thread during the session,
  including hooks. Later factories may depend on earlier resources.
- After successful startup, invoke all stop hooks in reverse order, even when
  the entry point raises. If startup fails, skip stop hooks and close every
  successfully acquired resource. A failed resource enter must clean up its own
  partial acquisition. Always close acquired resources in reverse order.
- Resource managers are **cleanup-only**: exit receives (None, None, None)
  even after application failure and cannot suppress an error. Do not register
  transaction context managers whose commit/rollback depends on exception
  information. Use app.transaction() separately for atomic state changes.
- Propagate a single failure as-is; group multiple failures using
  BaseExceptionGroup, preserving application and cleanup errors. KeyboardInterrupt
  also unwinds a session. No guarantee after hard process kill or interpreter
  termination. Session entry/exit and callbacks must run on the same thread.
- Lifecycle hooks are not temporal actions. Starting or stopping does not
  automatically create revisions or replay hooks. Prior committed operations
  are not rolled back by a later session failure. Resource objects are ordinary
  Python objects, not stored or simulated. Do not capture them in replayable
  actions for uncontrolled external I/O; use the Effect API instead.
- No async lifecycle, process supervisor, dependency graph, signal service,
  web server or global resource container. CLI-generated applications now
  call app.launch(main); existing script projects continue to work.

See [example](../../examples/lifecycle_basics.py), [tests](../../tests/test_lifecycle.py)
and [getting started](../guides/getting-started.md).
