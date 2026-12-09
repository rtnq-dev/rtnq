# RTNQ

**Code the way you think.**

RTNQ (Rethink) is a Time-Native Application Framework for the Python ecosystem. Build ordinary application logic with Python, then work with its recorded past, current state and hypothetical futures through a common Timeline.

[Website](https://rtnq.dev) · [Documentation](https://rtnq.dev/docs/) · [Getting started](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/getting-started.md) · [Apache-2.0](https://github.com/rtnq-dev/rtnq/blob/main/LICENSE)

**Experimental Alpha 0.1.0a1.** Experimental software for trusted local development using non-sensitive data. Python 3.12 or later; no third-party runtime Python dependencies.

## Why RTNQ?

Application code often grows around infrastructure for transactions, history, replay and testing alternative outcomes. RTNQ brings those capabilities into its programming model, instead of requiring each application to design them independently.

| Mode | What you can do |
| --- | --- |
| LIVE | Execute a registered action and record its managed changes. |
| REPLAY | Verify a recorded action against its original parent state. |
| SIMULATE | Run supported actions against an isolated scenario. |
| CORRECT | Preview a historical change and explicitly reconcile supported consequences in a new revision. |

RTNQ uses Python, not a replacement language. Temporal guarantees apply to managed state and supported operations, not arbitrary Python I/O.

## Quick start

Use Python 3.12 or later and an isolated virtual environment. See [the installation guide](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/getting-started.md).

Install the exact alpha version from [PyPI](https://pypi.org/project/rtnq/0.1.0a1/):

```sh
python -m pip install rtnq==0.1.0a1
```

Alternatively, install from a local source checkout:

```sh
python -m pip install -e .
```

Then create and run your first application:

```sh
rtnq --version
rtnq new my_application
cd my_application
rtnq check
rtnq run
```

The generated demo runs with fresh in-memory data.

## One action, four ways to work with time

```python
from rtnq import App, model, require

Product = model("Product", price=0, stock=0, revenue=0).strict()
app = App("Inventory")
app.register_models(Product)

@app.action_ref("sell", "1")
def sell(ctx, product_id, quantity):
    require(type(quantity) is int and quantity > 0, "Positive quantity required")
    product = ctx.require_record(Product, product_id)
    require(product.stock >= quantity, "Insufficient stock")
    amount = product.price * quantity
    product.stock -= quantity
    product.revenue += amount
    return amount

product = app.create(Product, price=100, stock=5)
app.run(sell, product_id=product.id, quantity=2)
report = app.replay(revision=2)

scenario = app.fork()
try:
    scenario.run(sell, product_id=product.id, quantity=1)
    assert scenario.get(Product, product.id).revenue == 300
    assert product.revenue == 200
finally:
    scenario.discard()

plan = app.correct(revision=1, model=Product, record_id=product.id,
                   changes={"price": 120}, reason="Incorrect initial price",
                   actor="demo-operator")
assert plan.at().get(Product, product.id).revenue == 240
plan.commit()
assert product.revenue == 240
assert app.at(revision=2).get(Product, product.id).revenue == 200
```

The example uses a fresh in-memory timeline, a state-only action and synthetic integer amounts. The correction actor is a label, not an authenticated identity. See the [tested full example](https://github.com/rtnq-dev/rtnq/blob/main/examples/first_temporal_application.py) and [four-mode walkthrough](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/first-temporal-application.md) for the exact supported contract.

## RTNQ Studio

Inside a generated project, run:

```sh
rtnq studio
```

Open http://127.0.0.1:8765 to inspect timeline history, models, actions and diagnostics. Replay, scenarios, corrections and scheduler operations require explicit opt-in; applying live changes requires separate authorization by configuration. See the [Studio guide](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/studio.md).

Studio and the local development HTTP adapter must not be exposed to untrusted clients. Importing a project executes trusted Python code.

## Learn and explore

- [Guides](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/README.md) and [first temporal application](https://github.com/rtnq-dev/rtnq/blob/main/docs/guides/first-temporal-application.md)
- [Core specification](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/core-v0.1.md), [Timeline](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/state-timeline.md), [architecture](https://github.com/rtnq-dev/rtnq/blob/main/docs/architecture/overview.md)
- [Runtime API](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/runtime-api-v0.1.md), [models](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/model-api-v0.1.md), [queries](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/query-api-v0.1.md), [validation](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/validation-api-v0.1.md)
- [Replay](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/replay-api-v0.1.md), [scenarios](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/scenario-api-v0.1.md), [correction](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/correction-api-v0.1.md), [effects](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/effect-api-v0.1.md), [storage](https://github.com/rtnq-dev/rtnq/blob/main/docs/specification/storage-api-v0.1.md)
- [Time Store demo](https://github.com/rtnq-dev/rtnq/blob/main/examples/time_store/README.md), [architecture decisions](https://github.com/rtnq-dev/rtnq/blob/main/docs/decisions/README.md), [roadmap](https://github.com/rtnq-dev/rtnq/blob/main/ROADMAP.md)

## Scope and limitations

Alpha APIs may change. RTNQ does not provide an operating-system sandbox, authentication, arbitrary historical code archiving, full bitemporal semantics, distributed execution, tamper-proof journals or exactly-once external effects. Use trusted projects and non-sensitive data; see [Security](https://github.com/rtnq-dev/rtnq/blob/main/SECURITY.md). Experimental schema evolution and async effect APIs have narrower documented contracts.

## Development and community

See [Contributing](https://github.com/rtnq-dev/rtnq/blob/main/CONTRIBUTING.md), [Code of conduct](https://github.com/rtnq-dev/rtnq/blob/main/CODE_OF_CONDUCT.md), [Governance](https://github.com/rtnq-dev/rtnq/blob/main/GOVERNANCE.md), [Changelog](https://github.com/rtnq-dev/rtnq/blob/main/CHANGELOG.md) and [Security](https://github.com/rtnq-dev/rtnq/blob/main/SECURITY.md).

## License

RTNQ is licensed under the [Apache License 2.0](https://github.com/rtnq-dev/rtnq/blob/main/LICENSE). The name and project identity do not imply a grant of trademark rights.

RTNQ / Rethink · [rtnq.dev](https://rtnq.dev)
