"""One versioned business action in live, simulation and replay."""

from rtnq import App, model


def main():
    Product = model("Product", quantity=5)
    app = App("Store")
    app.register(Product)

    @app.action("sell", "1")
    def sell(ctx, product_id, count):
        p = ctx.get(Product, product_id)
        p.quantity -= count
        return ctx.effect("notify", quantity=p.quantity)

    product = app.create(Product)
    sent = []
    app.register_effect("notify", sent.append)
    intent = app.run("sell", "1", product_id=product.id, count=2)
    app.dispatch(intent)
    scenario = app.fork()
    scenario.run("sell", "1", product_id=product.id, count=1)
    print("LIVE QUANTITY:", product.quantity)
    print("SIMULATED QUANTITY:", scenario.get(Product, product.id).quantity)
    scenario.discard()
    report = app.replay(revision=2)
    print("REPLAY VERIFIED:", report.name, report.version)
    print("REPLAY CHANGES:", report.changes_checked)
    print("REPLAY INTENTS:", report.effects_checked)
    print("FAKE ADAPTER CALLS:", len(sent))
    assert report.result == intent
    assert len(sent) == 1
    assert app.timeline.revision == 2


if __name__ == "__main__":
    main()
