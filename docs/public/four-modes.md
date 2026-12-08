# Your first time-native application

Use one versioned inventory action in four temporal modes. This is a
fresh-memory example, not an existing application's migration. Prices
are synthetic integer minor units. The [tested compact example](../../examples/first_temporal_application_compact.py)
includes assertions and an exact expected output.

## 1. Define your model and action

```python
from rtnq import App, field, model, require

Product = model("Product", name=field("", nonempty=True),
                price=field(0, min=0), stock=field(0, min=0),
                revenue=field(0, min=0)).strict()
app = App("First temporal application")
app.register_models(Product)

@app.action_ref("sell", "2")
def sell(ctx, name, quantity):
    require(type(quantity) is int and quantity > 0,
            "Positive integer quantity required")
    product = ctx.require_one(Product, name=name)
    require(product.stock >= quantity, "Insufficient stock")
    amount = product.price * quantity
    ctx.update(product, stock=product.stock - quantity,
               revenue=product.revenue + amount)
    return amount

product = app.create(Product, name="Notebook", price=100, stock=5)
```

Defaults provide inferred field types; strict() enforces exact types for
non-None stored defaults. The action reference identifies an exact registered
name and version. It does not call the function or mutate live state by
itself. The context resolves the record in the chosen temporal view.

The name lookup is deliberately simple because this fixture contains one
product. In a real inventory use an opaque record ID or a stable unique
business key, such as SKU. Zero and duplicate matches are rejected.

## 2. LIVE

```python
amount = app.run(sell, name="Notebook", quantity=2)
assert amount == 200
assert product.stock == 3
assert product.revenue == 200
```

Creation is revision 1. A successful sale is revision 2. Both fields are
updated atomically with one ordered update change. Failed actions do not
publish their staged state.

## 3. REPLAY

```python
report = app.replay(revision=2)
assert report.result == 200
assert product.stock == 3
```

Replay reconstructs the original parent state, runs the recorded action
version with recorded inputs, time and allocated identities, and checks
the observed evidence. It is not a second sale. Keep historical executable
versions available: RTNQ does not automatically archive Python source.

## 4. SIMULATE

```python
preview = app.simulate(sell, name="Notebook", quantity=1)
hypothetical = preview.state.get(Product, product.id)
assert preview.result == 100
assert hypothetical.stock == 2
assert hypothetical.revenue == 300
assert product.stock == 3
```

The one-action helper discards its temporary branch and returns detached
results, a read-only state view and a diff. It does not apply changes. For
multiple actions use app.scenario() or app.fork(), with an explicit commit
only when applicable.

## 5. CORRECT

The initial price should have been 120 instead of 100. A normal LIVE
assignment changes the price now; it does not recompute the old sale.

```python
plan = app.correct(revision=1, model=Product, record_id=product.id,
                   changes={"price": 120}, reason="Incorrect initial price",
                   actor="demo-operator")
assert plan.at().get(Product, product.id).revenue == 240
assert product.revenue == 200
plan.commit()
assert product.revenue == 240
assert app.at(revision=2).get(Product, product.id).revenue == 200
```

The supported action suffix is verified and recomputed from the patched
state. Explicit application creates revision 3, preserving original
revision 2. This is a state-only correction; external effects, unavailable
versions, unsupported revisions or stale plans can prevent application.
The actor is a label, not an authenticated identity.

| View | Stock | Revenue |
| --- | ---: | ---: |
| Creation, R1 | 5 | 0 |
| Original sale, R2 | 3 | 200 |
| Replay R2 | 3 | 200 |
| Simulation | 2 | 300 |
| Correction preview | 3 | 240 |
| Applied correction, R3 | 3 | 240 |

Next: [Programming model and boundaries](programming-model.md).
