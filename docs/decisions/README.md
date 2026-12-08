# Architecture decision records

Accepted = agreed project direction. Proposed = concrete implementation decision awaiting review. Replace decisions with new ADRs; do not silently rewrite rationale.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-time-native.md) | Time-native framework | Accepted |
| [0002](0002-python-and-types.md) | Python compatibility and inferred types | Accepted direction |
| [0003](0003-execution.md) | Four execution modes and optional history | Accepted direction |
| [0004](0004-storage-and-effects.md) | Revision-ordered event records and effect boundary | Proposed |
| [0005](0005-project-foundation.md) | Engineering standards and release process | Proposed |
| [0006](0006-license.md) | Apache License 2.0 | Accepted |
| [0007](0007-runtime-slice.md) | First executable runtime slice | Proposed |
| [0008](0008-scenario-commit.md) | State-only scenarios and strict commit | Proposed |
| [0009](0009-effect-intents.md) | Explicit effect intents and live dispatch | Proposed |
| [0010](0010-sqlite-storage.md) | SQLite event log and persistent effect claims | Proposed |
| [0011](0011-model-api.md) | Callable model definitions and explicit views | Proposed |
| [0012](0012-derived-fields.md) | Lazy snapshot-scoped derived fields | Proposed |
| [0013](0013-replay-verification.md) | Versioned actions and isolated replay | Proposed |
| [0014](0014-correction-reconciliation.md) | Conservative correction previews and reconciliation | Proposed |
| [0015](0015-package-cli.md) | Local package and explicit project CLI | Proposed |
| [0016](0016-application-lifecycle.md) | Explicit synchronous application sessions | Proposed |
| [0017](0017-configuration.md) | Explicit configuration snapshots and secret bindings | Proposed |
| [0018](0018-query-engine.md) | Detached eager temporal queries | Proposed |
| [0019](0019-validation.md) | Record invariants at the commit boundary | Proposed |
| [0020](0020-scheduler.md) | Journal-backed cooperative scheduler | Proposed |
| [0021](0021-logging.md) | Separate bounded diagnostics with temporal context | Proposed |
| [0022](0022-web-adapter.md) | Local synchronous web adapter | Proposed |
| [0023](0023-scenario-action-trace.md) | Verified correction across action-only scenarios | Proposed |
| [0024](0024-studio-inspection.md) | Read-only local Studio foundation | Proposed |

New ADRs should include context, decision, alternatives, consequences, status and date. Use sequential numbers. Link implementation PRs and test evidence when available.
