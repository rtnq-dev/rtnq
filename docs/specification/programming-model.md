# Programming model

Status: App/model/derived subset implemented; see [Model API](model-api-v0.1.md) and [Derived API](derived-api-v0.1.md).

Keep Python syntax. Infer default field types without annotations; ordinary Python variables keep dynamic typing. Managed models may optionally enforce an inferred stable schema. Do not infer a permanent type from None or infer money semantics from a field name. Lists and dictionaries need explicit managed mutation semantics. Positional model construction may be convenient but keyword construction is preferred for long-term schema evolution.

## Implemented example

```python
from rtnq import App, model, derived

app = App("store")
Product = model(
    "Product",
    name="",
    price=0,
    quantity=0,
    total=derived(lambda p: p.price * p.quantity),
)
app.register(Product, history=True)
product = app.create(Product, name="Laptop", price=1000, quantity=5)
```

The factory supplies constructors and an inferred schema. Registration and instance attachment now use App; persistence is optional SQLite. For real money use minor units or an explicit Decimal codec. Derived values use a callable rather than eval; purity is a developer contract and dependencies are tracked during each read. `history` and other framework options need a reserved namespace or separate options object to avoid field-name collisions.

## Ordinary and tracked state

For untracked models, normal in-memory mutation is allowed. Tracked writes are committed via an explicit atomic action or transaction. Direct assignment now wraps a single tracked write in an implicit transaction, but multi-field updates must have an explicit atomic boundary. No hidden effect dispatch on assignment.

```python
# Implemented API
with app.transaction():
    product.price = 1200
    product.quantity = 4

past = app.at(revision=1).get(Product, product.id)
branch = app.fork()
with branch.transaction():
    branch.get(Product, product.id).price = 1500

report = branch.compare()
branch.commit()  # only for valid state-only branches in the initial model
```

The initial API uses explicit branch-bound references rather than global mutable context switching. Scheduling, derived dependency caching, model migration, and correction APIs are later milestones.

## Ergonomics rules

- Avoid mandatory class definitions, constructors, decorators and type annotations where a factory suffices.
- Keep validation messages actionable.
- Prefer explicit safe defaults to hidden behavior.
- Preserve ordinary Python libraries, with documented restrictions inside replayable actions.
- Every documented example must be executable in CI once marked implemented.
