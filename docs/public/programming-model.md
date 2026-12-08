# Programming model and boundaries

RTNQ uses ordinary Python syntax with declarative models, explicit action
identities and a selected temporal view. It does not introduce a new language.

## Models and state

A model factory creates a reusable definition from field defaults.
Annotations and handwritten constructors are optional in application code;
strict inferred type enforcement is opt-in. Field rules can constrain
values, uniqueness and references. Ordinary Python variables remain dynamic.
Managed values are supported JSON-like values; returned nested data is
detached and must be reassigned to record a modification.

Use app.create, app.get, app.query, app.update and app.delete for tracked
records. Historical views and query rows are read-only. A bound model
reference belongs to a specific view; it does not switch automatically
between live and hypothetical states.

```python
app.update(product, price=150, stock=10)
row = app.query(Product).match(name="Notebook").one()
```

Exact matching is type-sensitive, including nested values. It is a memory
scan, not an index. Use a declared unique key when uniqueness is required.
Within a registered action, ctx.require_one resolves exactly one matching
record in the active transaction.

## Actions and revisions

A revision represents a committed state change or recorded action, not
a unit of elapsed time. Registered action callbacks are synchronous.
Use ctx.now and explicit recorded inputs for deterministic logic; do not
read uncontrolled time, randomness, remote state or files inside
replayable actions. Keep action versions and their input/output semantics
stable. A version string is not a cryptographic code signature.

Multiple changes inside one action or explicit transaction are committed
together. Validation runs at the existing final-state boundary.
Read-modify-write outside a transaction is not automatically atomic.
Do not await within a temporal transaction.

## Storage and history

App can use in-memory storage or a local SQLite file with explicit
database configuration. Reopening requires the relevant model and action
definitions. See [Storage API](../specification/storage-api-v0.1.md).
History is logically append-only; the current implementation retains
resident journal information and is not a distributed database or
tamper-evident archive. Back up and protect database files; never open
untrusted journals. History may contain sensitive values.

## External effects

Record an intent in a supported action, and dispatch it explicitly from
the live application. Simulations and replay do not automatically dispatch
managed effects. An arbitrary Python callback can still perform I/O:
RTNQ is not a sandbox. Do not rely on temporal isolation to prevent
untrusted code from executing.

The runtime does not guarantee external exactly-once delivery. An
interrupted or uncertain effect needs explicit domain reconciliation.
Effectful scenario commits and corrections can be rejected. The
experimental async dispatch boundary does not make ordinary actions
asynchronous. See [Effect API](../specification/effect-api-v0.1.md).

## Alpha boundary

Use trusted local development only. No production HTTP deployment,
authentication or authorization supplied by the local adapter, arbitrary
schema migration, unrestricted correction, distributed execution, hard
real-time guarantees, or full bitemporal database claim. Restricted
experimental schema evolution is separate from the normal programming
model. For precise contracts follow the [specifications](../specification/programming-model.md)
and [security policy](../../SECURITY.md).
