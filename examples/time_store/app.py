"""Local Time Store: a real temporal inventory demo."""

import argparse
from datetime import timedelta
from pathlib import Path

from rtnq import (App, HTMLResponse, HTTPError, Response, model, derived, require,
                  CorrectionUnavailable, ReplayUnavailable, ReplayMismatch,
                  RevisionConflict, EffectNotAllowed, HistoryUnavailable)


def create_app(*, database=None, clock=None):
    app = App("Time Store", database=database, clock=clock)
    Product = model("Product", name="", price=0, quantity=0, revenue=0,
                    total=derived(lambda p: p.price * p.quantity))

    @Product.validate
    def valid(p):
        require(type(p.name) is str and 0 < len(p.name.strip()) <= 80, "Name required")
        for value in (p.price, p.quantity):
            require(type(value) is int and 0 <= value <= 10**6, "Invalid integer")
        require(type(p.revenue) is int and 0 <= p.revenue <= 10**12, "Invalid revenue")

    app.register(Product)

    @app.action("product.add", "1")
    def add(ctx, name, price, quantity):
        return ctx.create(Product, name=name, price=price, quantity=quantity).id

    @app.action("product.sell", "1")
    def sell(ctx, product_id, count):
        p = ctx.get(Product, product_id)
        require(type(count) is int and 0 < count <= p.quantity, "Insufficient stock")
        p.quantity -= count
        p.revenue += p.price * count
        ctx.log.info("Sale recorded", count=count)
        return p.price * count

    @app.action("product.restock", "1")
    def restock(ctx, product_id, count):
        require(type(count) is int and 0 < count <= 10**6, "Invalid count")
        p = ctx.get(Product, product_id)
        p.quantity += count
        return p.quantity

    @app.action("product.reprice", "1")
    def reprice(ctx, product_id, price):
        p = ctx.get(Product, product_id)
        p.price = price
        return price

    if app.timeline.revision == 0:
        app.run("product.add", "1", name="Laptop", price=1000, quantity=5)
        app.run("product.add", "1", name="Monitor", price=200, quantity=10)
        app.run("product.add", "1", name="Keyboard", price=80, quantity=12)

    plans = {}

    def state(view):
        q = view.query(Product).order_by("name")
        return {"products": [{"id": p.id, **p.to_dict(include_derived=True)} for p in q],
                "inventory": q.sum("total"), "revenue": q.sum("revenue"),
                "units": q.sum("quantity")}

    def body(request, *keys):
        data = request.json
        if type(data) is not dict or set(data) != set(keys):
            raise HTTPError(400, "Expected fields: " + ", ".join(keys))
        return data

    def check_id(product_id):
        if type(product_id) is not str or not any(p.id == product_id for p in app.query(Product)):
            raise HTTPError(404, "Product not found")

    def close(kind):
        old = plans.pop(kind, None)
        if old is not None and old.status == "open":
            old.discard()

    @app.get("/")
    def home():
        return HTMLResponse(Path(__file__).with_name("index.html").read_text(encoding="utf-8"))

    @app.get("/api/state")
    def dashboard(request):
        values = request.query.get("revision", [])
        rev = None
        if values:
            if len(values) != 1 or not values[0].isascii() or not values[0].isdigit() or len(values[0]) > 12:
                raise HTTPError(400, "Invalid revision")
            rev = int(values[0])
        try:
            view = app.at(revision=rev)
        except HistoryUnavailable:
            raise HTTPError(404, "Revision unavailable") from None
        return {"revision": app.timeline.revision if rev is None else rev, **state(view)}

    @app.get("/api/history")
    def history():
        return [{"revision": c.revision, "action": c.action_id, "version": c.action_version,
                 "time": c.recorded_at.isoformat(), "changes": len(c.changes),
                 "replayable": c.action_id.startswith("action:")}
                for c in reversed(app.timeline.history())]

    @app.post("/api/products")
    def create(request):
        return Response({"id": app.run("product.add", "1", **body(request, "name", "price", "quantity"))}, 201)

    @app.post("/api/sell")
    def sale(request):
        data = body(request, "product_id", "count")
        check_id(data["product_id"])
        return {"result": app.run("product.sell", "1", **data)}

    @app.post("/api/restock")
    def receive(request):
        data = body(request, "product_id", "count")
        check_id(data["product_id"])
        return {"result": app.run("product.restock", "1", **data)}

    @app.post("/api/reprice")
    def price(request):
        data = body(request, "product_id", "price")
        check_id(data["product_id"])
        return {"result": app.run("product.reprice", "1", **data)}

    @app.post("/api/replay")
    def replay(request):
        try:
            report = app.replay(**body(request, "revision"))
        except (ReplayUnavailable, ReplayMismatch, HistoryUnavailable):
            raise HTTPError(409, "Revision cannot be verified") from None
        return {"verified": True, "revision": report.revision, "result": report.result,
                "changes": report.changes_checked, "action": report.name}

    @app.post("/api/scenario")
    def simulate(request):
        data = body(request, "product_id", "price")
        check_id(data["product_id"])
        close("scenario")
        branch = app.fork()
        try:
            branch.run("product.reprice", "1", **data)
            result = {"id": branch.id, "base": branch.compare().base_revision,
                      "live": state(app), "preview": state(branch)}
        except BaseException:
            branch.discard()
            raise
        plans["scenario"] = branch
        return result

    @app.post("/api/correction")
    def correct(request):
        data = body(request, "revision", "product_id", "price", "reason")
        check_id(data["product_id"])
        close("correction")
        try:
            plan = app.correct(revision=data["revision"], model=Product,
                               record_id=data["product_id"], changes={"price": data["price"]},
                               reason=data["reason"], actor="local-demo")
        except (CorrectionUnavailable, HistoryUnavailable, ReplayMismatch, KeyError):
            raise HTTPError(409, "Correction unavailable for this revision or suffix") from None
        plans["correction"] = plan
        report = plan.compare()
        return {"id": plan.id, "base": report.base_revision, "live": state(app),
                "preview": state(plan.at()), "replayed": sum(step.action_count for step in report.steps),
                "blocked": report.requires_effect_review}

    @app.post("/api/plan/{kind}/{operation}")
    def apply(request):
        kind, operation = request.params["kind"], request.params["operation"]
        data = body(request, "id")
        plan = plans.get(kind)
        if plan is None or data["id"] != plan.id:
            raise HTTPError(409, "Preview expired; prepare a new one")
        if operation == "discard":
            close(kind)
            return {"discarded": True}
        if operation != "commit":
            raise HTTPError(404, "Unknown operation")
        try:
            rev = plan.commit()
        except (RevisionConflict, EffectNotAllowed):
            raise HTTPError(409, "Preview cannot be applied; state changed or effects require review") from None
        plans.pop(kind)
        return {"revision": rev}

    @app.get("/api/schedules")
    def schedules():
        return [{"id": s.id, "status": s.status, "name": s.name,
                 "next": s.next_at.isoformat() if s.next_at else None,
                 "every_seconds": s.every_seconds} for s in app.schedules()]

    @app.post("/api/schedule")
    def schedule(request):
        data = body(request, "product_id", "count", "minutes")
        check_id(data["product_id"])
        count, minutes = data["count"], data["minutes"]
        if type(count) is not int or not 0 < count <= 10**6 or type(minutes) is not int or not 1 <= minutes <= 10080:
            raise HTTPError(400, "Invalid quantity or interval")
        due = app.timeline._clock() + timedelta(minutes=minutes)
        job = app.schedule("product.restock", version="1", at=due,
                           every=timedelta(minutes=minutes),
                           inputs={"product_id": data["product_id"], "count": count})
        return {"id": job.id}

    @app.post("/api/schedule/preview")
    def future(request):
        days = body(request, "days")["days"]
        if type(days) is not int or not 1 <= days <= 30:
            raise HTTPError(400, "Days must be from 1 to 30")
        preview = app.simulate_schedule(until=app.timeline._clock() + timedelta(days=days))
        return {"preview": state(preview.state), "runs": len(preview.runs), "truncated": preview.truncated}

    @app.post("/api/schedule/run")
    def due(request):
        body(request)
        return {"runs": len(app.run_due())}

    @app.post("/api/schedule/cancel")
    def cancel(request):
        schedule_id = body(request, "id")["id"]
        if type(schedule_id) is not str:
            raise HTTPError(400, "Invalid schedule ID")
        app.cancel_schedule(schedule_id)
        return {"cancelled": True}

    @app.get("/api/logs")
    def diagnostics():
        return list(reversed(app.log.records()[-100:]))

    return app


def main():
    parser = argparse.ArgumentParser(description="RTNQ Time Store local demo")
    parser.add_argument("--database", default=None, help="Optional SQLite path")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--enable-replay", action="store_true", help="Enable trusted replay in Studio")
    parser.add_argument("--enable-scenarios", action="store_true")
    parser.add_argument("--enable-corrections", action="store_true")
    parser.add_argument("--enable-scheduler", action="store_true")
    parser.add_argument("--allow-apply", action="store_true")
    parser.add_argument("--studio", action="store_true", help="Open read-only RTNQ Studio")
    args = parser.parse_args()
    app = create_app(database=args.database)
    if args.studio:
        app.studio(port=8765 if args.port is None else args.port, enable_replay=args.enable_replay,
                   enable_scenarios=args.enable_scenarios, enable_corrections=args.enable_corrections,
                   enable_scheduler=args.enable_scheduler, allow_apply=args.allow_apply)
    else:
        app.serve(port=8000 if args.port is None else args.port)


if __name__ == "__main__":
    main()
