"""One versioned action across LIVE, REPLAY, SIMULATE and CORRECT.

Uses synthetic in-memory data, no server, database file or external service.
See docs/guides/first-temporal-application.md.
"""
from rtnq import App, field, model, require


def main():
    Product = model("Product", name=field("", nonempty=True),
                    price=field(0, min=0), stock=field(0, min=0),
                    revenue=field(0, min=0)).strict()
    app = App("First temporal application")
    app.register_models(Product)

    @app.action_ref("sell", "1")
    def sell(ctx, product_id, quantity):
        require(type(quantity) is int and quantity > 0, "Positive integer quantity required")
        product = ctx.require_record(Product, product_id)
        require(product.stock >= quantity, "Insufficient stock")
        amount = product.price * quantity
        product.stock -= quantity
        product.revenue += amount
        return amount

    product = app.create(Product, name="Notebook", price=100, stock=5)
    product_id = product.id
    assert app.timeline.revision == 1

    # LIVE: the same business action records inputs, changes and result.
    amount = app.run(sell, product_id=product_id, quantity=2)
    assert amount == 200
    assert (product.stock, product.revenue, app.timeline.revision) == (3, 200, 2)
    original_history = app.timeline.history()
    print("LIVE R2: stock=3, revenue=200")

    # REPLAY: verify the recorded sale from its original parent state.
    report = app.replay(revision=2)
    assert report.result == 200
    assert app.timeline.history() == original_history
    print("REPLAY R2: verified sale=200")

    # SIMULATE: run the same action in a separate branch.
    scenario = app.fork()
    try:
        scenario.run(sell, product_id=product_id, quantity=1)
        hypothetical = scenario.get(Product, product_id)
        assert (hypothetical.stock, hypothetical.revenue) == (2, 300)
        assert (product.stock, product.revenue) == (3, 200)
        assert app.timeline.history() == original_history
        print("SIMULATE: stock=2, revenue=300; LIVE unchanged")
    finally:
        scenario.discard()

    # CORRECT: preview a wrong initial price, verify/recompute the sale.
    plan = app.correct(revision=1, model=Product, record_id=product_id,
                       changes={"price": 120}, reason="Incorrect initial price",
                       actor="demo-operator")
    corrected = plan.at().get(Product, product_id)
    assert (corrected.price, corrected.stock, corrected.revenue) == (120, 3, 240)
    assert product.revenue == 200
    assert app.timeline.history() == original_history
    print("CORRECT preview: revenue=240; LIVE unchanged")

    plan.commit()
    assert app.timeline.revision == 3
    assert app.timeline.history()[:2] == original_history
    assert (product.price, product.stock, product.revenue) == (120, 3, 240)
    assert app.at(revision=2).get(Product, product_id).revenue == 200
    assert app.replay(revision=2).result == 200
    print("CORRECT applied R3: revenue=240; original R2 revenue=200")


if __name__ == "__main__":
    main()
