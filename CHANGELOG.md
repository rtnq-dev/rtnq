# Changelog

## 0.1.0a1 — Alpha (2026-12-09)

First public experimental Alpha, published via [PyPI](https://pypi.org/project/rtnq/0.1.0a1/) with [GitHub release v0.1.0a1](https://github.com/rtnq-dev/rtnq/releases/tag/v0.1.0a1).

### Highlights

- Timeline-based managed state, versioned synchronous actions, isolated replay and scenario simulation, and conservative append-only correction.
- Inferred model field types, optional strict enforcement, business validation, derived values and temporal queries.
- Optional local SQLite persistence, explicit effect intents and dispatch, cooperative scheduling and diagnostic logs.
- CLI project templates, environment diagnostics, local development HTTP adapter and the nine-section RTNQ Studio.
- Compact action helpers and measured runtime optimizations within the tested candidate scope. No universal performance or productivity claim.
- Experimental schema evolution and async effect support under their documented restrictions.

### Fixes

- Allow exact matching of a declared stored field named self in Query.match and ActionContext.require_one, without changing managed equality or persistence formats.

### Release preparation and experimental work


- Publish the first alpha package for trusted local development and evaluation after qualification and explicit owner approval.
- Add restricted experimental format-2 schema evolution and migration inspection, and native asynchronous effect dispatch with explicit receipt evidence and conservative uncertainty handling.
- Reject overlapping ordinary and secret environment variable bindings.
- Add Windows/Linux validation, Python compatibility checks, distribution inspection and dependency auditing in private development. Add a hosted-only public CI workflow and validated wheel and source distribution publishing through PyPI Trusted Publishing.
- Keep the existing synchronous deterministic format-1 programming model; no production, distributed execution, or remote exactly-once guarantee.

## Development foundation (included in 0.1.0a1)

- Document the approved Time-Native direction and Python-like type inference.
- Propose State and Timeline Engine semantics, effect boundaries and scenario commit behavior.
- Establish draft project standards, roadmap, security and contribution policies.

- Adopt Apache License 2.0 and document the licensing decision.

- Configure initial GitHub Actions documentation validation with read-only permissions.

- Add an experimental synchronous memory Timeline, revision and recorded-time queries, atomic transaction staging, validation and defensive snapshots.
- Add the first runtime API contract, unittest acceptance cases and executable example.

- Add isolated state-only scenarios, local history, net comparison, terminal discard and atomic revision-checked commit.
- Add scenario API specification, ADR-0008, acceptance tests and executable example.

- Add atomic effect intent capture, scenario effect inspection, explicit live dispatch and in-process attempt tracking.
- Add effect API specification, ADR-0009, acceptance tests and fake-adapter example.

- Add optional SQLite storage, versioned JSON commits, restart reconstruction, atomic state/intent append, stale-handle protection and persistent effect claims.
- Add storage API specification, ADR-0010, acceptance tests and restart example.

- Add callable model definitions, inferred default type metadata, untracked local instances, application registration and attribute-based tracked records.
- Add read-only historical views, explicit scenario model references, implicit single-write transactions, Model API, ADR-0011 and tests.

- Add lazy read-only derived fields, snapshot-scoped dependency memoization, cycle detection, explicit derived export and cross-view tests.
- Add Derived API specification, ADR-0012 and executable example.

- Add versioned registered actions, captured inputs/time/result, stable replay identities and isolated single-action output verification.
- Add Replay API specification, ADR-0013 and executable example.

- Add historical patch previews, verified registered-action suffix execution, comparison and revision-checked append-only state reconciliation.
- Add Correction API specification, ADR-0014, tests and executable example.

- Add PEP 517 package metadata, development version, CLI new/check/run, generated application, clean-wheel installation smoke test and getting-started guide.

- Add synchronous application sessions, startup/shutdown hooks, cleanup-only resources, failure aggregation and lifecycle-managed generated applications.

- Add explicit configuration snapshots, TOML profiles, typed environment overrides, separate secret bindings and CLI structural validation.

- Add detached temporal queries, filters, stable sorting, groups, pagination, numeric aggregates and action-context integration.

- Add explicit model business rules, read-only validation views, final-state commit guards and rollback across live, scenario, replay and correction paths.

- Add cooperative journal-backed scheduling, fixed UTC recurrence, bounded catch-up, cancellation, scheduled replay and future scenario previews.

- Add bounded structured diagnostic logs, temporal operation scopes, transaction outcomes, duration, JSON Lines export and sensitive-key masking.

- Add local synchronous web adapter, decorator routes, managed JSON requests/responses, loopback development server and HTTP integration tests.

- Add Time Store browser demo, explicit trusted HTML responses and end-to-end temporal inventory tests.

- Fix Windows SQLite test cleanup by explicitly closing direct test connections.
- Run the acceptance suite, executable examples, browser JavaScript syntax check and clean-wheel CLI smoke tests on Ubuntu 24.04 and Windows Server 2025 using Python 3.12 in CI.

- Persist versioned action-only scenario evidence and verify/re-execute supported scenario applications during historical correction. Preserve legacy state-only scenarios and reject unsupported suffixes.

- Add packaged RTNQ Studio inspection UI, local CLI project loading, read-only timeline/model/action/schedule/diagnostics views, and installed-wheel verification.

- Improve Studio Model Inspector with schema cards, dynamic columns, revision slider, arbitrary snapshot comparison, changed-field highlighting, search, sorting and persistent record selection across revision changes.

- Compact Studio schema cards, add navigation icons and a bounded clickable color-coded revision ruler, improve comparison cells and status labels, and hide redundant model columns.

- Add opt-in Replay Studio with recorded action previews, exact server-side verification, side-by-side output comparison and isolated managed effect intents. No live mutation route.

- Add opt-in Scenario Studio with a single isolated action workspace, fork-base comparison, record inspection, and separately authorized application with stale and effect guards.

- Redesign Scenario Studio with a results-first layout, field-level comparison, generated action parameter forms, paginated record picker and advanced JSON input.

- Add opt-in Correction Studio with historical target selection, structural suffix preflight, detached preview, field-level consequences and guarded explicit application.

- Add opt-in Scheduler Studio with guided scheduling forms, isolated future projections, explicit live execution and cancellation, and partial-failure reporting.

- Improve Diagnostics Studio with correlated operation summaries, filters, duration/error context, paginated events and safe live-state links.

No archived code or formula versions, persistent scenarios, exactly-once external delivery or full bitemporal corrections yet.
