# Storage API — SQLite event log

Status: experimental implementation contract; API is unstable.
See [Runtime API](runtime-api-v0.1.md) and [Effect API](effect-api-v0.1.md).

## Usage

```python
from rtnq import Timeline

live = Timeline(database="store.sqlite3")
with live.transaction() as tx:
    product = tx.create("Product", price=1000)

reopened = Timeline(database="store.sqlite3")
assert reopened.at().get(product).fields["price"] == 1000
```

This example assumes a new database. The record ID can also be recovered from
`reopened.at().all("Product")`. Omitting database keeps the memory backend.

## Contract

- One live timeline per file, with persistent identity, numbered commits and
  effect status index. Each operation opens and closes a SQLite connection;
  no explicit close is needed. Database path is resolved to an absolute path.
  A nonexistent file is created only on Timeline initialization. Do not
  delete, restore or modify a database while a handle is in use.
- SQLite application ID and schema version 1 distinguish RTNQ files from
  unrelated databases. Unsupported format versions fail closed. No migrations
  exist yet. Commit envelopes use JSON, with UTC ISO timestamps; no pickle.
  Python JSON integer conversion limits apply. Sensitive data is not encrypted.
- Append and pending-effect inserts share one SQLite transaction with
  BEGIN IMMEDIATE, foreign keys and synchronous=FULL. The database revision
  must match the local parent revision before writing. Local state is
  published only after successful append. No separate persisted projection:
  reconstruction on reopen applies the ordered log and validates sequence,
  identity, supported values, operations and the effect index.
  The format-1 decoder rejects duplicate JSON object keys (including nested
  keys), malformed envelope/change/record/intent shapes, and non-integer
  revision, parent revision or schema version metadata. Malformed history
  raises StorageError on reopen without automatic repair. Valid format-1
  databases need no migration; JSON whitespace and key order are immaterial.
- Each Timeline handle owns a local committed snapshot. Reads of state and
  history do not automatically refresh another handle's changes. Reopen to
  refresh. Writes check the database head at entry and commit; a stale handle
  raises StorageConflict without overwriting the database. Empty transactions
  check the head too. SQLite errors raise StorageError. A failed or ambiguous
  storage operation requires reopening before trusting local state.
- Scenarios remain in memory. Applying a state-only scenario persists its net
  changes as one live commit. Cross-handle staleness raises StorageConflict;
  same-handle revision conflicts still raise RevisionConflict. Scenario
  inspection reports local live revision, not a database refresh. Simulated
  effect intents and discarded branch history never enter the live database.
- Live effects have persistent pending/running/succeeded/uncertain states.
  Claims use a conditional SQLite update under a write transaction and require
  a current local head. Handlers are registered per handle, not persisted.
  A claim is committed before invoking its handler, and completion status is
  written afterward. Status inspection refreshes the index for known intents.
  Another handle cannot claim a running or completed intent. A process exit
  after claim leaves running persisted; it means running or interrupted with
  unknown outcome, and cannot be retried by RTNQ. No automatic reset or
  recovery/reconciliation API yet. If final status persistence fails, do not
  retry; consult external system records. This is not exactly-once delivery.
- Single-process trusted synchronous API remains the primary use case.
  Cross-handle write conflict detection and effect claims are conservative,
  not full distributed runtime support. Arbitrary Python I/O is not sandboxed.
  The entire log is loaded into memory, with linear historical reconstruction.
  No encryption, retention, backup tooling, checkpoints or production migration
  support. Do not use this experimental backend for irreversible operations.

See [executable example](../../examples/storage_basics.py) and
[acceptance tests](../../tests/test_storage.py).

## Explicit existing database mode

Use Timeline(database=path, database_mode="existing") or App("Store", database=path, database_mode="existing"). SQLite opens the file with mode=rw, never creates a missing file and never initializes an empty or unrelated file. Full format and history validation still run. This is an open-existing **writable** handle, not a read-only mode. The default open_or_create behavior remains compatible. The mode must be an exact supported string; existing requires a database path. No schema migration or OS-level access-control guarantee.
