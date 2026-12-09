"""One action produces different diagnostic modes without changing history."""

from rtnq import App, model


def main():
    app = App("Store")
    Product = model("Product", price=100)
    app.register(Product)
    p = app.create(Product)

    @app.action("price", "1")
    def price(ctx, value):
        ctx.log.info("Repricing", api_token="demo-secret")
        ctx.get(Product, p.id).price = value
        return value

    app.run("price", "1", value=120)
    app.replay(revision=2)
    branch = app.fork()
    branch.run("price", "1", value=150)
    branch.discard()
    plan = app.correct(revision=1, model=Product, record_id=p.id,
                       changes={"price": 110}, reason="Fix", actor="operator")
    plan.commit()
    messages = [r for r in app.log.records() if r["event"] == "message"]
    print("LOG MODES:", ", ".join(r["mode"] for r in messages))
    if not messages or any(
        r["fields"]["api_token"] != "[REDACTED]" for r in messages
    ):
        raise RuntimeError("Token redaction failed")
    if "demo-secret" in app.log.to_json():
        raise RuntimeError("Sensitive data exported")
    print("TOKEN MASKED:", "[REDACTED]")
    print("LIVE REVISION:", app.timeline.revision)
    print("SECRET EXPORTED:", "demo-secret" in app.log.to_json())
    assert app.timeline.revision == 3


if __name__ == "__main__":
    main()
