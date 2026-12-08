# Troubleshooting

Start with the exact command, interpreter, source version, traceback and
the operation you were attempting. Use only trusted local synthetic data
when preparing a reproduction. Remove secrets and private data.

## Installation and CLI

Run `rtnq doctor` to check the imported package and interpreter.
If the shell cannot find rtnq, activate the intended virtual environment
or invoke its executable directly. `rtnq check` validates the project
structure; it does not run business logic. A matching version string is
not proof of the exact Git commit.

## Model and query errors

| Symptom | Check |
| --- | --- |
| ValidationError | Registered model identity, stored field names and supported values. |
| RuleViolation | Business invariants, strict inferred types and declared field constraints. |
| QueryError from one or require_one | Exactly one matching record is required. Inspect the captured query and use an appropriate unique business key. |
| KeyError from a bound reference | The record may be deleted, absent in the selected revision or created in a rolled-back transaction. |
| TransactionError | Read-only historical view, nested transaction, expired action context or incompatible active operation. |

A QueryRow is detached and read-only. Resolve its ID in the intended
writable view or use ctx.require_one inside a registered action.
Do not mutate a nested list returned by a field and expect a recorded write.

## Replay does not verify

VersionUnavailable means the exact registered action version is missing.
Restore the compatible action implementation and model definitions.
ReplayMismatch means observed execution failed or did not reproduce
the recorded evidence. Check recorded inputs, action version, derived
formulas, original time, allocated identities and ordered changes.
Do not rewrite the journal or change a historic action in place just
to make verification pass. Arbitrary Python I/O is outside the managed
replay boundary.

## A scenario or correction cannot be applied

A stale plan must not be committed against a changed live head.
Review current state and prepare a new preview when appropriate.
ScenarioClosed indicates the branch is terminal. EffectNotAllowed
may indicate captured effect intents; do not bypass the restriction.
Corrections require compatible recorded action versions and a supported
suffix; prior corrections, manual writes, unsupported scheduler or
effect history may block application. See the precise
[Scenario API](../specification/scenario-api-v0.1.md) and
[Correction API](../specification/correction-api-v0.1.md).

## Storage and effects

StorageConflict means the local handle cannot safely write against
the current database head. Reopen, inspect and reconsider the operation.
StorageError may indicate malformed history, unsupported format or
a failed storage operation. Preserve the original file and backups;
do not edit SQLite journal rows as a repair strategy.
An interrupted or uncertain external effect is not proof that a remote
operation failed. Do not blindly redispatch. Reconcile using external
evidence and domain-specific policy.

## Studio

Studio loads trusted project code in a separate interpreter; it is not
a remote debugger attached to a running process. If another process
advanced the database, reopen Studio. Replay, scenarios, correction
and scheduling require explicit opt-in, and applying state changes
requires additional permission. Keep Studio on loopback.
See the [Studio guide](../guides/studio.md).

For security findings follow the [security policy](../../SECURITY.md).
Do not post sensitive journal contents or credentials.
