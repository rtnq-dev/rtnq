"""Schedule and preview future business operations without a background worker."""

from datetime import datetime, timedelta, timezone
from rtnq import App, model


def main():
    now = datetime(2026, 11, 29, 7, tzinfo=timezone.utc)
    app = App("Store", clock=lambda: now)
    Stock = model("Stock", quantity=0)
    app.register(Stock)
    stock = app.create(Stock)

    @app.action("restock", "1")
    def restock(ctx, record_id):
        item = ctx.get(Stock, record_id)
        item.quantity += 5
        return item.quantity

    job = app.schedule("restock", version="1", at="08:00", every="1 day",
                       inputs={"record_id": stock.id})
    preview = app.simulate_schedule(until=now + timedelta(days=2))
    print("PREVIEW RUNS:", len(preview.runs))
    print("PREVIEW STOCK:", preview.state.get(Stock, stock.id).quantity)
    print("LIVE BEFORE:", stock.quantity)
    now += timedelta(hours=1)
    run, = app.run_due()
    print("LIVE AFTER:", stock.quantity)
    print("REPLAY RESULT:", app.replay(revision=run.revision).result)
    print("DUPLICATE RUNS:", len(app.run_due()))
    print("NEXT UTC:", app.schedules()[0].next_at.isoformat())
    assert stock.quantity == 5 and job.id == run.schedule_id


if __name__ == "__main__":
    main()
