# Practical examples

These runnable examples use trusted synthetic data. Install the private
candidate and run the commands from the framework checkout with your
virtual environment active. All examples below use fresh memory state;
they are not production applications.

| Example | What it demonstrates | Run from the checkout |
| --- | --- | --- |
| [Inventory management](../../examples/first_temporal_application_compact.py) | Validated sale, exact lookup and atomic update | `python examples/first_temporal_application_compact.py` |
| [Balance ledger](../../examples/public/balance_ledger.py) | Atomic transfer between records, rejected transfer, historical opening-balance correction | `python examples/public/balance_ledger.py` |
| [Order management](../../examples/public/order_workflow.py) | Reservation, fulfillment, versioned replay and branch isolation | `python examples/public/order_workflow.py` |
| [What-if simulation](../../examples/scenario_basics.py) | Compare price changes, explicit application and stale-branch rejection | `python examples/scenario_basics.py` |
| [Historical error correction](../../examples/correction_basics.py) | Recompute recorded sales and preserve old revenue | `python examples/correction_basics.py` |
| [Scheduled business operations](../../examples/scheduler_basics.py) | Forecast restocks, explicitly run a due action and verify it | `python examples/scheduler_basics.py` |

## Expected results

The inventory example records a two-unit sale from five available units.
Replay verifies the original result. A simulated additional sale changes
only the hypothetical state. Correcting the original price changes
current revenue from 200 to 240 while retaining the original revision.

The balance ledger starts with synthetic balances 10000 and 0 in integer
minor units. A transfer of 2500 changes them to 7500 and 2500. An invalid
transfer rolls back. A preview transfers another 1000 without changing
live balances. A correction of the opening balance to 12000 produces
9500 and 2500 after explicit application; original history remains.
This is a balance-transfer exercise, not double-entry accounting,
banking, payment processing or financial compliance.

The order workflow starts with ten units. Reserving three leaves seven
available and three reserved. Fulfillment consumes the reserved units.
A branch-only two-unit reservation would leave five available while
LIVE remains seven. The example has no real payment, shipping or other
external operation. For a fuller business example, see [Commerce](commerce.md).

The price scenario uses the lower-level Timeline API to compare a
hypothetical price of 1500 with a live price of 1000. Explicitly applying
the eligible branch produces a new revision and invalidates a stale
branch. Historical revision 1 remains unchanged.

The correction example recomputes three units sold at the corrected
price of 120 instead of 100. Current revenue becomes 360, while
original recorded revenue remains 300. No external effects are involved.

The scheduler example previews daily UTC restocks using a controlled
clock. The preview does not modify live stock. Moving the clock to
the first due time and calling run_due() records one restock; replay
verifies it. Calling run_due again at the same time finds no duplicate
occurrence. The scheduler is cooperative, not a background worker.

## Persistent data

Use the [SQLite guide](persistence.md) to run initialization and reopening
in separate processes. It uses a disposable database for validation.
Keep model definitions and exact action versions when reopening.

All six scripts and the exact SQLite guide snippets passed executable
validation on the private documentation branch. A successful teaching example is
not a production qualification or a developer productivity study.
