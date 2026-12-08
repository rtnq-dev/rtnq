# Save and reopen your application

RTNQ can keep a timeline in memory or in a local SQLite file. This guide
uses trusted synthetic data and a new file named inventory-demo.sqlite3.
Do not use an existing production database. The initial alpha is intended
for local evaluation, not a distributed production database.

## 1. Define the application once

Save this as inventory.py:

```python
from rtnq import App, field, model, require

Product = model("Product", sku=field("", nonempty=True, unique=True),
                stock=field(0, min=0)).strict()

def open_inventory(path, *, existing=False):
    app = App("Inventory", database=path,
              database_mode="existing" if existing else "open_or_create")
    app.register(Product)

    @app.action_ref("sell", "1")
    def sell(ctx, sku, quantity):
        p = ctx.require_one(Product, sku=sku)
        require(type(quantity) is int and 0 < quantity <= p.stock,
                "Invalid sale quantity")
        p.stock -= quantity
        return p.stock

    return app, sell
```

Keep the model and exact versioned action definitions available when
reopening. Registration does not create a revision. Definitions and
Python callbacks are not automatically archived in the database.

## 2. Initialize once

In a separate script or Python session in the same directory:

```python
from pathlib import Path
from inventory import open_inventory, Product

path = Path("inventory-demo.sqlite3")
if path.exists():
    raise FileExistsError("Choose a new demo database")
app, sell = open_inventory(path)
app.create(Product, sku="A", stock=10)
assert app.run(sell, sku="A", quantity=2) == 8
assert app.timeline.revision == 2
```

This is a single-user exercise; the file existence check is not a
concurrency-safe provisioning mechanism. Creation and sale become
separate committed revisions.

## 3. Reopen in a new process

```python
from inventory import open_inventory, Product

app, sell = open_inventory("inventory-demo.sqlite3", existing=True)
assert app.query(Product).match(sku="A").one().stock == 8
assert app.at(revision=1).query(Product).one().stock == 10
assert app.replay(revision=2).result == 8
assert app.simulate(sell, sku="A", quantity=3).result == 5
assert app.timeline.revision == 2
```

The existing mode never initializes a missing or unrelated file.
It is an existing writable handle, not a read-only OS permission.
SQLite operations open and close their own connections; there is
no required explicit App close call.

## 4. Understand conflicts and backup boundaries

A loaded App holds its own committed state. If another App writes to the
same file, the first handle does not automatically refresh. Stale writes
fail with StorageConflict; reopen and make a new business decision.
Do not automatically retry a sale, effect dispatch or correction.

Use SQLite's consistent backup mechanism or stop all writers before
copying a database. Never replace a file while a handle is in use.
A backup is not encryption or proof against tampering. Keep trusted
database files and backups protected by OS permissions. No automatic
general-purpose migrations, retention or external effect reconciliation.

See [Storage API](../specification/storage-api-v0.1.md),
[Correction API](../specification/correction-api-v0.1.md) and
[Troubleshooting](troubleshooting.md).

The exact three Python blocks passed automated initialization and reopening
in separate processes on the private documentation branch.
