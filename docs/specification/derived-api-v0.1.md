# Derived API — snapshot-scoped computed fields

Status: experimental implementation contract. See [Model API](model-api-v0.1.md).

```python
from rtnq import App, model, derived

Product = model("Product", price=1000, quantity=5,
                total=derived(lambda p: p.price * p.quantity),
                tax=derived(lambda p: p.total // 5),
                gross=derived(lambda p: p.total + p.tax))
app = App("Store")
app.register(Product)
product = app.create(Product)
assert product.gross == 6000
product.price = 1200
assert product.total == 6000
assert app.at(revision=1).get(Product, product.id).total == 5000
```

- A derived declaration is a synchronous callable receiving a detached
  read-only record facade. It may read stored and derived attributes of that
  same record and its id. Use pure functions; arbitrary Python callbacks are
  trusted and not sandboxed. External reads, writes, closure references to
  other managed objects and nondeterministic inputs are outside the contract.
- Calculations are lazy, on attribute read or explicit export. One evaluation
  captures one record state, including staged state within a transaction,
  and memoizes dependencies during that evaluation only. Dependencies are
  discovered via actual attribute reads, including conditional branches.
  No cross-read cache or eager recalculation is implemented.
- Circular dependencies raise DerivedCycle with the evaluated dependency
  chain. Unused cyclic branches do not raise until evaluated. Callback
  exceptions propagate; invalid managed results are rejected. Failed
  calculations do not poison later reads. Async callbacks are unsupported.
- Derived fields cannot be assigned, deleted or passed to constructors.
  Nested values are defensive copies. Results must be supported managed
  values. No eval, implicit effect dispatch or stored result fields.
- Model.defaults contains stored defaults only. Model.field_types includes
  derived names with unknown type (None); Model.derived_fields lists names.
  Instance.to_dict() exports stored fields only; include_derived=True
  evaluates all declared computed fields in one snapshot-scoped session.
- Standalone objects, live views, staged transactions, historical snapshots
  and scenario views use the same mechanism. Only stored fields appear in
  commits, diffs and SQLite; comparison of derived values is explicit.
- Historical values use the model definition registered in the current
  application, not an archived formula. Reopening with changed formulas
  changes historical computed results. Exact historical formula fidelity
  requires later versioned model/logic registration and replay support.
  No automatic schema migration, cross-record dependency graph or
  persistent cache is provided.

See [example](../../examples/derived_basics.py) and
[tests](../../tests/test_derived.py).
