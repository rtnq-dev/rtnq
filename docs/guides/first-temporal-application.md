# Your first time-native application

RTNQ — Code the way you think.

Learn the four temporal modes using one small inventory application and one business action. This is a trusted local development exercise, not a production shop. You need the RTNQ development checkout and an isolated Python environment; follow [Getting started](getting-started.md) first. Python 3.12 is the established baseline.

## 1. Run the complete example

From the framework checkout with RTNQ installed:

```sh
python examples/first_temporal_application.py
```

The [complete executable source](../../examples/first_temporal_application.py) uses a fresh in-memory App on each run, with no real network requests or persistent database. All prices and revenue in this example are integer minor units; the data is synthetic.

## 2. Define a model and a business action

```python
from rtnq import App, field, model, require

Product = model("Product", name=field("", nonempty=True),
                price=field(0, min=0), stock=field(0, min=0),
                revenue=field(0, min=0)).strict()
app = App("First temporal application")
app.register_models(Product)

@app.action_ref("sell", "1")
def sell(ctx, product_id, quantity):
    require(type(quantity) is int and quantity > 0,
            "Positive integer quantity required")
    product = ctx.require_record(Product, product_id)
    require(product.stock >= quantity, "Insufficient stock")
    amount = product.price * quantity
    product.stock -= quantity
    product.revenue += amount
    return amount
```

The model factory infers field types from defaults, with exact type enforcement enabled by strict(). Field rules and business checks protect the final state. There is no mandatory model class, constructor or type annotation. The decorator registers an exact action identity and returns an ActionRef; it is not a callable function that automatically mutates live state. ctx is the active action context, resolving the correct live or hypothetical records. The two updates are atomic within a successful action.

## 3. LIVE — perform the sale

```python
product = app.create(Product, name="Notebook", price=100, stock=5)
product_id = product.id
amount = app.run(sell, product_id=product_id, quantity=2)
```

Creation records revision 1. Selling two units records revision 2: stock 3, revenue 200, return value 200. A revision is a committed change or recorded action, not a unit of wall-clock time. The action records its inputs, runtime clock, identities, changes and result. An invalid sale raises an error and leaves no action commit.

## 4. REPLAY — verify what happened

```python
report = app.replay(revision=2)
assert report.result == 200
```

RTNQ reconstructs the original parent state and runs the registered version of the recorded action with its original inputs, time and identity allocations. It compares the observed outputs. This is not a second sale: no live revision is added, and managed effects are not dispatched. Keep compatible historical action implementations and model definitions; the runtime does not automatically archive your Python code.

## 5. SIMULATE — ask what would happen

```python
scenario = app.fork()
try:
    scenario.run(sell, product_id=product_id, quantity=1)
    hypothetical = scenario.get(Product, product_id)
    assert hypothetical.stock == 2
    assert hypothetical.revenue == 300
    assert product.stock == 3
finally:
    scenario.discard()
```

The same sell action runs against the branch. The live Product reference still resolves against the live App. The branch has its own state and is discarded in this example; it is not automatically applied. State-only, nonstale supported branches can be explicitly applied. Branches with managed effects cannot be applied.

## 6. CORRECT — review a historical mistake

The initial price should have been 120, not 100. A direct live price assignment would not recompute the earlier sale. Prepare a historical correction instead:

```python
plan = app.correct(revision=1, model=Product, record_id=product_id,
                   changes={"price": 120}, reason="Incorrect initial price",
                   actor="demo-operator")
assert plan.at().get(Product, product_id).revenue == 240
assert product.revenue == 200
plan.commit()
assert product.revenue == 240
assert app.at(revision=2).get(Product, product_id).revenue == 200
```

The correction verifies and recomputes the supported suffix from the patched historical state. Preview does not change live state. Explicit commit adds revision 3; the original revision 2 remains intact. The actor label is supplied by trusted code, not an authenticated user. This example has a state-only replayable suffix; unsupported revisions, stale plans and effectful correction plans can prevent application. Correct is not unrestricted time travel or automatic reversal of external operations.

## Expected output

```text
LIVE R2: stock=3, revenue=200
REPLAY R2: verified sale=200
SIMULATE: stock=2, revenue=300; LIVE unchanged
CORRECT preview: revenue=240; LIVE unchanged
CORRECT applied R3: revenue=240; original R2 revenue=200
```

| View | Stock | Revenue | Meaning |
| --- | ---: | ---: | --- |
| R1 | 5 | 0 | Original creation |
| R2 | 3 | 200 | Recorded sale, preserved |
| Replay R2 | 3 | 200 | Verified outputs, no new commit |
| Simulation | 2 | 300 | Hypothetical second sale, discarded |
| Correction preview | 3 | 240 | Proposed recomputation |
| R3 | 3 | 240 | Explicit applied correction |

## Continue learning

- [Models](../specification/model-api-v0.1.md), [validation](../specification/validation-api-v0.1.md) and [queries](../specification/query-api-v0.1.md): design domain rules and read state.
- [Replay](../specification/replay-api-v0.1.md), [scenarios](../specification/scenario-api-v0.1.md) and [corrections](../specification/correction-api-v0.1.md): understand precise temporal restrictions.
- [Storage](../specification/storage-api-v0.1.md): opt into a local SQLite database. Reopen with the same definitions and action versions. Do not simply rerun the example against an existing persistent file; it deliberately creates a new Product each run.
- [Effects](../specification/effect-api-v0.1.md): record durable intent before explicit dispatch; external observations and receipts are explicit inputs, not implicit history.
- [Studio](studio.md): inspect a generated or existing trusted project locally. This standalone memory example is a terminal exercise, not a generated Studio project.
- [Security](../../SECURITY.md): local trusted code and non-sensitive data only.

Keep business actions synchronous and deterministic. Use ctx.now and explicit recorded inputs, not unrecorded random values, wall-clock reads or network calls inside the action. Async external integrations are a separately documented experimental candidate; no await inside temporal transactions. RTNQ is not a sandbox.

## Compact alternative (DX09 research candidate)

The [compact executable example](../../examples/first_temporal_application_compact.py)
combines exact lookup, atomic updates and one-action preview. It is a separate
fresh-memory application, not an upgrade of a persisted version-1 action.

```python
@app.action_ref("sell", "2")
def sell(ctx, name, quantity):
    require(type(quantity) is int and quantity > 0, "Positive integer quantity required")
    product = ctx.require_one(Product, name=name)
    require(product.stock >= quantity, "Insufficient stock")
    amount = product.price * quantity
    ctx.update(product, stock=product.stock - quantity,
               revenue=product.revenue + amount)
    return amount

product = app.create(Product, name="Notebook", price=100, stock=5)
app.run(sell, name="Notebook", quantity=2)
app.replay(revision=2)
preview = app.simulate(sell, name="Notebook", quantity=1)
hypothetical = preview.state.get(Product, product.id)
```

Use the same model and application setup as above. Exact name lookup is valid
for this single-product fixture; in a real inventory use a stable unique
business key (e.g. SKU with a declared uniqueness rule), or an opaque ID.
Zero and duplicate matches are errors. The action is version 2 because its
inputs and ordered change evidence differ from version 1; do not replace a
historical version-1 callback. The correction section remains unchanged in
meaning. Both executable examples run the full four-mode demonstration
and verify their outputs; this is not a timing or human productivity study.
