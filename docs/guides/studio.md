# RTNQ Studio — inspection preview

Studio is a local developer tool, not the Time Store business interface.
It discovers registered models and action versions from a trusted RTNQ App
and reads its actual committed timeline.

From a newly generated project:

```sh
rtnq new studio_demo
cd studio_demo
rtnq studio
```

Open http://127.0.0.1:8765. Use --project PATH or --port 8766 if needed.
The generated demo exports studio_app(), which initializes the same demo
records and returns the App. The command validates the project manifest,
then runs the entry module in a separate interpreter with the project as
working directory. It calls studio_app() when present; otherwise it uses
the exported app. It does not call the __main__ block or lifecycle hooks.
Project import/factory can execute arbitrary trusted code and may write
state; inspection is read-only by default. Replay, simulation, correction and scheduler execution require explicit opt-in; applying changes requires a separate permission.

For existing Time Store data, stop the normal server, then run from the
framework checkout:

```sh
python examples/time_store/app.py --studio --database time-store-test3.sqlite3
```

Use the same database filename you actually created. If it does not exist,
the Time Store factory creates and seeds it. This is a separate inspection
server, not a connection to an already running business application.

## Modules

- Overview: current revision, application, storage, model and action counts.
- Timeline Explorer: latest and older revision pages, recorded changes,
  redacted input metadata, effect identity, original commit timestamp.
- Model Inspector: registered field types and derived-field declarations,
  schema cards with separate stored/derived fields and rule counts, a revision slider,
  dynamic stored-field columns, search and sorting, and paginated comparisons.
  By default compare the selected revision to its predecessor; choose Custom
  revision for any other baseline. The revision ruler shows clickable colored
  markers for action, scenario, correction and scheduler revisions; long
  histories use up to 13 sampled markers, while the slider and numeric input
  still select every revision. Rows show created, updated, deleted or
  unchanged relative to that baseline; Details preserves record identity across
  revisions and shows both values. Search includes both visible snapshots;
  sorting uses the selected revision (baseline for deleted records). Comparison
  is exact and type-sensitive for visible values; redacted fields remain hidden,
  including their changes. Derived callbacks are not evaluated.
- Action Explorer: registered action names and exact versions.
- Replay Studio: inspect recorded inputs and original outputs, then explicitly
  verify a registered action with its exact recorded version. Compare ordered
  changes, effect intents and return value on the server; show recorded and
  replayed outputs side by side, including mismatch or execution failure.
- Scenario Studio: fork at any committed revision, run registered actions with JSON arguments, inspect branch records, compare net changes against the fork base, and discard or explicitly apply.
- Correction Studio: check the suffix for supported action versions and traces, select a historical stored field, preview a correction, compare the recalculated results and explicitly apply or discard.
- Scheduler Studio: inspect schedules, preview future occurrences and record changes, explicitly create/cancel schedules or run due actions with write permission.
- Diagnostics: group retained log records by operation ID, filter by mode, level, outcome or search, inspect correlated event fields and parent IDs, duration and error type. Live-state links only use terminal events on the root timeline; branch-local revisions are not live revisions. Counts cover the entire retained buffer, and missing terminal events are unknown, not necessarily running. Logs remain session-local and bounded.

No derived callbacks are evaluated by inspection. The server does not
expose application routes, run live actions, dispatch managed effects,
or start lifecycle hooks. No polling or live process attachment; Refresh
reads the loaded app. If another process advances the SQLite timeline,
reopen Studio. Historical state is detached, but registered schema is current.
Queries are paginated; comparisons reconstruct both snapshots and scan them in
memory. No scalability guarantee for large histories.

The tool binds to IPv4 loopback only with the Web Adapter's origin/Host
checks. There is no authentication, remote access, production security
boundary, or guarantee of secret removal. Key-name redaction is heuristic;
managed data and log messages may be sensitive. Opaque scenario trace
strings and configuration secrets are not exposed. Use only trusted code
and local data. Do not expose Studio publicly. Logs are not persisted; dropped or missing records cannot be recovered from Diagnostics.

`rtnq studio --inspect` loads the trusted project and prints a JSON
overview without serving HTTP; unlike rtnq check, it executes project code.

## Replay Studio

Start with `rtnq studio --enable-replay` or, for Time Store, append
`--enable-replay` to the Studio command above. For an existing App use
`app.studio(enable_replay=True)`. The default is inspection only; GET replay
preview never executes callbacks, and POST replay is rejected without opt-in.
Select a recorded action, then click Verify replay. The exact version must
be registered. Manual, scenario and correction commits cannot be replayed
as individual registered actions. Managed replay uses its historical parent,
recorded inputs, time and allocation IDs, and discards the branch. It does
not advance live revision or dispatch managed intents. Verification may add
in-memory diagnostic logs. Arbitrary Python callbacks and I/O are not
sandboxed; enable this only for trusted code. Raw server values determine
checks before heuristic display redaction, so a mismatch can be reported
when visible redacted outputs look identical. No batch replay or code archive.
## Scenario Studio

Start with `rtnq studio --enable-scenarios` (or append the flag to the Time Store Studio command). Add `--allow-apply` only when authorized to change live state. Both flags can be combined with `--enable-replay`. The default remains inspection-only.

Create a scenario from a live or historical revision. Select a registered action/version and enter parameters in the generated form. Auto parses JSON values or uses text if parsing fails; choose Text to preserve literal strings, JSON value for strict JSON, or Record to select an object ID from the currently displayed record page. Names ending in _id suggest Record but can be changed to any type; this is not schema inference. Blank optional inputs are omitted. Advanced JSON remains available. The results panel shows branch steps, change counts and visible field-by-field differences against the fork base, not the current live head. Record details and action history retain the original IDs and structured data. Secret-key redaction can hide field differences. One active scenario per Studio instance, up to 100 actions; drafts are in memory and lost on restart. Historical/stale branches and branches containing effect intents cannot be applied. Apply requires separate permission, exact branch ID/revision and explicit confirmation. No-op application does not create a live revision. The existing Scenario Engine provides validation, atomic application and provenance. No external Python sandbox, guaranteed argument type inference, merge/rebase, or concurrent branch workspace. Use trusted callbacks only.

## Correction Studio

Start with `rtnq studio --enable-corrections` or append the flag to the Time
Store command. Add `--allow-apply` only when authorized to write live history.
If both scenario and correction workspaces are enabled, this flag permits
explicit application in both. Select a target revision, load it and inspect
the suffix preflight. Select a registered model, record and stored field,
enter a corrected value (Text or JSON value), actor and reason. Preflight
does not execute actions; it is a structural check, not a guarantee of
successful replay. Preview verifies and re-executes the supported suffix and
compares the corrected head with the captured original head. Results show
net record changes and original/corrected action results. One active
correction plan per Studio instance; previews are ephemeral. The form edits
one field at a time; the underlying engine supports field maps. Apply requires
explicit confirmation and a matching plan identity. Stale plans and plans
with effects cannot be applied. Managed effects are not dispatched; trusted
Python code is not sandboxed. The original history remains unchanged.

Existing limitations remain: manual, scheduled and prior correction commits
in a suffix, legacy scenarios without traces and unavailable action versions
block correction. For example, test on a fresh Time Store database after
selling two laptops, before any correction or schedule is applied. Correct
R3 price to 1200; the original sale result of 2000 becomes 2400.  See [Web API](../specification/web-api-v0.1.md),
[Runtime API](../specification/runtime-api-v0.1.md) and
[ADR-0024](../decisions/0024-studio-inspection.md).

## Scheduler Studio

Start with `rtnq studio --enable-scheduler` (or append this flag to the Time Store Studio command). Preview is isolated. Add `--allow-apply` to explicitly create/cancel schedules or run due actions; that permission also applies to any other enabled write workspace. Select a registered action/version, use the generated parameter form or advanced JSON, select record IDs from the paginated live snapshot, and choose a first-run delay and optional recurrence in whole minutes. Zero delay makes the first run due immediately. All times use the application's UTC clock. The UI accepts up to 365 days and 100 occurrences per batch or preview. Future simulation includes already overdue actions, stops at the selected horizon/limit, reports truncation and net changes against the current live head. Managed effect intents are counted but never dispatched during preview. Scheduler remains cooperative: nothing runs automatically. Run due explicitly executes live actions, each occurrence in its own atomic commit; on failure earlier occurrences may already be durable, and the UI reports the revision advance without automatically retrying. Refresh and inspect Timeline and Diagnostics before a retry. Schedule creation and cancellation are metadata commits; they can block earlier historical corrections. No arbitrary Python sandbox, background worker or automatic effect dispatch. Argument form type suggestions are heuristic.

The modular template (rtnq new NAME --template modular) uses a root app.py that imports application.app.build_app and explicitly seeds in studio_app(). Existing projects and command flags are unchanged. See [Getting started](getting-started.md).
