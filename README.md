# RTNQ

**Code the way you think.**

RTNQ (Rethink) is a Time-Native Application Framework for the Python ecosystem. Build ordinary application logic with Python, then work with its recorded past, current state and hypothetical futures through a common Timeline.

[Website](https://rtnq.dev) · [Documentation](https://rtnq.dev/docs/) · [Getting started](docs/guides/getting-started.md) · [Apache-2.0](LICENSE)

**Alpha candidate 0.1.0a1 — unreleased.** Experimental software for trusted local development using non-sensitive data. Python 3.12 or later; no third-party runtime Python dependencies. The final release is subject to owner approval and acceptance checks.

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

With access to this checkout and Python 3.12+, create an isolated environment using [the installation guide](docs/guides/getting-started.md), then run:

```sh
python -m pip install -e .
rtnq --version
rtnq new my_application
cd my_application
rtnq check
rtnq run
```

The generated demo runs with fresh in-memory data. RTNQ is not yet published on PyPI.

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

The example uses a fresh in-memory timeline, a state-only action and synthetic integer amounts. The correction actor is a label, not an authenticated identity. See the [tested full example](examples/first_temporal_application.py) and [four-mode walkthrough](docs/guides/first-temporal-application.md) for the exact supported contract.

## RTNQ Studio

Inside a generated project, run:

```sh
rtnq studio
```

Open http://127.0.0.1:8765 to inspect timeline history, models, actions and diagnostics. Replay, scenarios, corrections and scheduler operations require explicit opt-in; applying live changes requires separate authorization by configuration. See the [Studio guide](docs/guides/studio.md).

Studio and the local development HTTP adapter must not be exposed to untrusted clients. Importing a project executes trusted Python code.

## Learn and explore

- [Guides](docs/guides/README.md) and [first temporal application](docs/guides/first-temporal-application.md)
- [Core specification](docs/specification/core-v0.1.md), [Timeline](docs/specification/state-timeline.md), [architecture](docs/architecture/overview.md)
- [Runtime API](docs/specification/runtime-api-v0.1.md), [models](docs/specification/model-api-v0.1.md), [queries](docs/specification/query-api-v0.1.md), [validation](docs/specification/validation-api-v0.1.md)
- [Replay](docs/specification/replay-api-v0.1.md), [scenarios](docs/specification/scenario-api-v0.1.md), [correction](docs/specification/correction-api-v0.1.md), [effects](docs/specification/effect-api-v0.1.md), [storage](docs/specification/storage-api-v0.1.md)
- [Time Store demo](examples/time_store/README.md), [architecture decisions](docs/decisions/README.md), [roadmap](ROADMAP.md)

## Scope and limitations

Alpha APIs may change. RTNQ does not provide an operating-system sandbox, authentication, arbitrary historical code archiving, full bitemporal semantics, distributed execution, tamper-proof journals or exactly-once external effects. Use trusted projects and non-sensitive data; see [Security](SECURITY.md). Experimental schema evolution and async effect APIs have narrower documented contracts.

## Development and community

See [Contributing](CONTRIBUTING.md), [Code of conduct](CODE_OF_CONDUCT.md), [Governance](GOVERNANCE.md), [Changelog](CHANGELOG.md) and [Security](SECURITY.md).

## License

RTNQ is licensed under the [Apache License 2.0](LICENSE). The name and project identity do not imply a grant of trademark rights.

RTNQ / Rethink · [rtnq.dev](https://rtnq.dev)
