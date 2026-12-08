# RTNQ Studio

RTNQ Studio is the local developer workspace for examining an RTNQ
application's committed state, timeline and versioned actions. It is
separate from the business application's user interface.

## Open your first workspace

Install RTNQ as described in [Getting started](getting-started.md).
From a workspace outside the framework checkout:

```sh
rtnq new studio_demo
cd studio_demo
rtnq studio --inspect
rtnq studio
```

Open http://127.0.0.1:8765 in a browser. Stop the server with Ctrl+C.
Use the port printed by the command if you choose a custom port.
Studio loads the project's trusted entry module and calls its studio_app()
factory when provided, otherwise it uses the exported app.
Inspection is read-only by default, but importing project code can execute
arbitrary Python. The generated memory demo initializes its own state.

## Explore the workspace

| Workspace | What you can do |
| --- | --- |
| Overview | Inspect application, storage, revision and registered components. |
| Timeline | Select a committed revision and inspect its recorded changes and metadata. |
| Models | Inspect stored fields, compare snapshots and track individual record identities. |
| Actions | Discover registered action names and versions. |
| Replay | Verify a previously recorded supported action. |
| Scenarios | Explore alternative action inputs and hypothetical state changes. |
| Corrections | Review the consequences of correcting a historical stored field. |
| Scheduler | Inspect scheduled actions and preview future occurrences. |
| Diagnostics | Inspect retained correlated operation logs, durations and outcomes. |

Use the Timeline and Models views to connect a change to the state it
produced. Read-only inspection does not execute derived formulas.
Diagnostics are bounded, session-local logs, not a permanent audit log.

## Explore temporal operations

Restart Studio with the desired explicit capabilities:

```sh
rtnq studio --enable-replay --enable-scenarios --enable-corrections --enable-scheduler
```

For a replay, select an ordinary recorded action and request verification.
The exact compatible action version must be registered. Replay verifies
the recorded outputs; it does not apply the action to LIVE again.

For a scenario, select a base revision and a registered action, supply
its arguments and inspect the resulting hypothetical changes. Discard
the branch when finished. Historical/stale branches and effectful branches
cannot be applied. Draft branches are in memory.

For a correction, select a supported historical revision, stored field
and replacement value, then supply a reason and actor label. Review the
recomputed result and any restrictions. A historical correction is not
a deletion or rewrite of the original journal.

Applying supported scenario and correction changes requires the additional
`--allow-apply` permission and explicit confirmation. Keep it disabled
until you deliberately want to change a disposable LIVE database.

## Limits and safety

Studio binds to loopback. It is not an authenticated multi-user server,
remote debugger or Python sandbox. Never expose it via a public interface,
tunnel or reverse proxy. Inspection can reveal sensitive application data;
redaction is heuristic. Use trusted code and synthetic data.

Studio loads an application instance rather than attaching to a running
process. For SQLite, reopen Studio after another process advances the
database. Stop the business server before inspecting its demo database
to avoid accidental competing writes.

See the detailed [Studio guide](../guides/studio.md), [four-mode tutorial](four-modes.md)
and [troubleshooting guide](troubleshooting.md).
