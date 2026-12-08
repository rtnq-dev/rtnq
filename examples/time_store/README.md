# RTNQ Time Store

A local browser-based inventory demonstration, not a production commerce app.
Run from the repository root after installing RTNQ in your environment:

```sh
python examples/time_store/app.py
```

Open http://127.0.0.1:8000. Use --port 8001 to change port, or
--database time-store.sqlite3 to persist the demo. With no database, each
restart starts fresh. No frontend dependencies or external services.

To inspect the same persistent database in the separate read-only RTNQ Studio,
stop the normal server and run `python examples/time_store/app.py --studio --database time-store.sqlite3`.
See [Studio guide](../../docs/guides/studio.md).

## Suggested walkthrough

1. Dashboard starts with three products, inventory value 7960 and revision 3.
2. In Products choose Laptop and sell 2 units. Revenue becomes 2000.
3. In Timeline inspect revision 3. Its revenue is still zero.
4. In Replay verify revision 4. Result is 2000 and live state is unchanged.
5. In Scenarios preview a Laptop price of 1500, then discard.
6. In Corrections choose Laptop, revision 3, corrected price 1200 and reason.
   Preview revenue 2400, then explicitly apply. Revision 4 still records 2000.
7. In Scheduler register a restock every 1440 minutes; simulate the next seven
   days. Run due operations explicitly when due or cancel the schedule.
8. In Diagnostics examine LIVE, REPLAY, SIMULATE and CORRECT events.

The walkthrough assumes a fresh database. New action-only scenario
applications support correction across their recorded actions. For example,
apply a Laptop price of 1500 after selling two at 1000, then correct revision 3
to 1200: revenue becomes 2400, current price remains 1500 and inventory 7460.
Older scenario applications lack the evidence required for correction.
Scheduler metadata still blocks correction; do correction before creating
schedules. There is one ephemeral preview per kind and one local
operator. Currency is illustrative integer units, not a financial ledger.
No authentication, production hosting, payments, automatic scheduler worker
or browser session isolation. Logs and uncommitted previews are memory-only.
Do not expose the local server publicly.

See [Web API](../../docs/specification/web-api-v0.1.md) and
[acceptance tests](../../tests/test_time_store.py).
