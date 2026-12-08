# RTNQ Commerce

Commerce is a complete local reference application that demonstrates
how the RTNQ programming model can be used in a realistic business domain.
It combines a catalog, inventory, customers, multi-line orders, a browser
operator interface and temporal workflows. It is a demonstration, not
a production store or payment platform.

## What it demonstrates

| Workspace | Purpose |
| --- | --- |
| Dashboard | Committed order totals, inventory, recent timeline and activity. |
| Products | Product and category management, prices and availability. |
| Inventory | Physical stock, reservations and recorded stock movements. |
| Customers | Customer records and associated order history. |
| Orders | Reservation, mock payment, mock fulfillment and cancellation. |
| Temporal | Historical reports, replay, order forecasts and price corrections. |

Seven model definitions describe the domain. Stored prices are integer
EUR minor units. The browser interface is separate from RTNQ Studio;
the former is for the business operator, the latter for the developer.

## Run the private reference application

Access to the private Commerce repository and its authorized framework
dependency is required. Use Python 3.12 in a virtual environment and
the exact framework pin supplied in the Commerce checkout. Follow its
README installation instructions; public installation is not available yet.

After installing Commerce, choose a new disposable database:

```sh
python -m commerce --database commerce-demo.sqlite3 seed
python -m commerce --database commerce-demo.sqlite3 summary
python -m commerce --database commerce-demo.sqlite3 serve
```

Open http://127.0.0.1:8000. The seed creates synthetic records; repeating
it on a nonempty timeline fails. Never point this example at production data.
Stop the server with Ctrl+C when finished.

## Follow one order through time

Create a reservation for an existing synthetic customer and available
product. Inspect the committed revision and reserved stock. Use the mock
payment and fulfillment operations to complete the order. These do not
contact a real payment or shipping provider.

In the temporal workspace, inspect the order's earlier revision and
verify one recorded action using its exact version. Create a hypothetical
new order at a chosen base revision and compare the projected available
stock with LIVE stock. Discard the preview to leave committed data unchanged.

Commerce also demonstrates a constrained price correction. A normal live
price change does not retroactively alter a captured order price. A
supported correction of an earlier creation or repricing revision
recomputes affected order totals in a preview while checking that record
identities, quantities, statuses and unrelated fields remain consistent.

Explicit application appends a new revision. Old order totals remain
available at their original revisions. Unsupported suffixes, stale plans
and affected effect intents can block application.

## A concrete compatibility fixture

An original-alpha synthetic database contained a fulfilled two-unit order
at EUR 1,000 per unit. Its committed total was EUR 2,000. The optimized
framework reopened a disposable copy, verified original actions, simulated
a new reservation and corrected the original price to EUR 1,100. After
explicit application, the current fulfilled order total was EUR 2,200,
the old revision still recorded EUR 2,000, and physical stock remained
eight units. The original database and its recorded history remained
unchanged. This is an automated Linux fixture, not evidence for arbitrary
database upgrades or real payment reconciliation.

## Scope

Commerce is a local trusted operator prototype without production
authentication, multi-user isolation, real payment processing or public
hosting. Monetary display is intended for small synthetic totals.
The normal application uses the format-1 journal. Experimental migration
fixtures are not instructions for upgrading a deployed database.
Use [Studio](studio.md) for generic framework inspection, and the
[programming model](programming-model.md) for the runtime boundaries.
