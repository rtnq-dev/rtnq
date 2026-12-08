# Query API — detached temporal queries

Status: experimental synchronous implementation.

```python
available = app.query(Product).where(lambda p: p.quantity > 0)
top = available.order_by("total", descending=True).limit(5)
rows = top.all()
total = available.sum("total")

for group in available.group_by("category"):
    print(group.key, group.rows.sum("total"))
```

- App, historical views, scenarios, correction preview views and active
  ActionContext expose query(model). Each invocation captures detached
  records from the selected state, including staged state inside a
  transaction. Query rows survive later updates, rollback or scenario closure
  as hypothetical snapshots, not current or necessarily committed state.
- QueryRow has id, field access, derived fields and to_dict(include_derived=False).
  Public row attributes are read-only; nested data and exports are copies.
  To mutate a record, explicitly resolve its ID in a writable model view.
  Derived fields use the registered formulas at read time, with their existing
  purity and versioning limitations.
- Query operations are eager and chainable, returning new collections.
  Initial order is ascending opaque record ID; order_by is stable for ties.
  where requires a synchronous predicate returning exactly bool.
  Selectors for order_by, values, group_by and numeric aggregates are field
  names (including derived and id) or synchronous functions receiving a row.
  Unknown named fields fail even for empty input. No string eval or SQL.
- Sort keys must be mutually compatible numbers (int/float), strings or
  booleans. None and mixed categories are rejected. limit and offset require
  nonnegative integers. all returns a tuple; first returns a row or None;
  count and len return length. values returns a tuple of detached managed values.
- group_by returns a tuple of QueryGroup(key, rows), ordered by first occurrence.
  Keys are managed scalars (including None); grouping distinguishes bool,
  int and float even for numerically equal values.
- sum, avg, min and max accept numeric values only, excluding bool. Empty sum
  is zero; empty avg/min/max return None. Numeric operations use Python
  arithmetic; nonfinite results are rejected. No decimal financial precision
  guarantee.
- Queries themselves do not commit or dispatch effects. Predicates and derived
  callbacks are trusted Python, not sandboxed: use pure callbacks and explicit
  captured inputs inside replayable actions. A query does not automatically
  refresh stale SQLite handles. No indexing, SQL pushdown, joins, lazy streaming
  or cross-record computed dependency tracking yet. This is a memory scan.

See [example](../../examples/query_basics.py), [tests](../../tests/test_query.py)
and [Model API](model-api-v0.1.md).

## Grouped stored-field reads

```python
for record_id, price, quantity in app.select(Product, "id", "price", "quantity"):
    print(record_id, price * quantity)
```

Model views and active ActionContext support select(model, *fields). It returns a tuple of row tuples, in the same captured record order as all(model), with columns in requested order. Fields must be distinct stored names or id; derived fields, unknown names and empty selections raise ValidationError even for empty models. An empty model yields (). It captures one stable batch of runtime-owned records (staged inside a transaction) and checks schema once per record. Immutable validated scalars are reused and selected containers are detached; returned rows are not bound model instances and survive later changes/rollback/branch closure as captured data. A closed action context rejects reads. No implicit sorting/filtering, derived evaluation, indexing, multi-model snapshot or native dependency. Use query() for query operators and derived fields; use get() for writes. This is a generic stored-field API, not an automatic replacement for all() semantics (bound reads may observe subsequent writes).

## Exactly one result

```python
row = app.query(Product).where(lambda p: p.sku == "A").one()
```

`one()` requires exactly one row in the captured query; otherwise it raises QueryError with the model name and actual count. It does not select the first matching row or silently return None. The result remains a detached, read-only QueryRow; use an explicit bound lookup to modify it, preferably within a registered action or transaction:

```python
row = ctx.query(Product).where(lambda p: p.sku == sku).one()
product = ctx.require_record(Product, row.id)
product.stock -= quantity
```

The query and bound lookup are separate operations. Outside a transaction the captured data may differ from current live data. No indexes, joins or new persistence semantics. See [lookup tests](../../tests/test_lookup_helpers.py).

## Exact stored-field matching and bound action lookup (DX07 candidate)

```python
row = app.query(Product).match(sku="A", warehouse="Main").one()
```

`Query.match(**fields)` returns a new detached query containing rows that
match every supplied field. At least one filter is required. Filter names
must be stored fields or `id`; unknown and derived fields raise QueryError
even on an empty query. Values must be supported managed values. Matching
uses recursive type-sensitive equality (True, 1 and 1.0 are distinct);
lists preserve order, dictionaries compare keys and values. No callbacks,
SQL translation, implicit coercion or uniqueness constraint is introduced.
The existing query order and captured-state semantics are preserved.
The method receiver is positional-only, so a declared stored field named
`self` is accepted just like other stored fields. This also applies to
`ctx.require_one` through its exact-match delegation.

Within an active registered action, use:

```python
product = ctx.require_one(Product, sku=sku)
product.stock -= quantity
```

This is equivalent to matching a detached query, requiring exactly one
result, then resolving its ID in the same active transaction.
Zero or multiple matches raise QueryError, and an unhandled error rolls
back the action through the existing transaction mechanism. The returned
ModelInstance is bound to the action's selected view, not to a global LIVE
context. The ActionContext must be active; the method is not provided on
App or historical views. A bound model handle has the same lifetime and
view semantics as ctx.get; it is not a transaction-lifetime capability.
Matching is a memory scan, not an index or database uniqueness guarantee.

See [exact lookup tests](../../tests/test_exact_lookup.py) and [lookup helper tests](../../tests/test_lookup_helpers.py).
