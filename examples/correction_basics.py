"""Correct a historical price and recompute later recorded sales."""

from rtnq import App, model


def main():
    Product = model("Product", price=100, quantity=5, revenue=0)
    app = App("Store")
    app.register(Product)

    @app.action("sell", "1")
    def sell(ctx, product_id, count):
        p = ctx.get(Product, product_id)
        p.quantity -= count
        p.revenue += p.price * count
        return p.price * count

    product = app.create(Product)
    app.run("sell", "1", product_id=product.id, count=2)
    app.run("sell", "1", product_id=product.id, count=1)
    plan = app.correct(revision=1, model=Product, record_id=product.id,
                       changes={"price": 120}, reason="Incorrect original price",
                       actor="demo-operator")
    print("ORIGINAL REVENUE:", product.revenue)
    print("CORRECTED REVENUE:", plan.at().get(Product, product.id).revenue)
    print("REPLAYED ACTIONS:", len(plan.compare().steps))
    plan.commit()
    print("LIVE REVENUE:", product.revenue)
    print("ORIGINAL HISTORY:", app.at(revision=3).get(Product, product.id).revenue)
    print("CORRECTION REVISION:", app.timeline.revision)
    assert product.revenue == 360
    assert app.at(revision=3).get(Product, product.id).revenue == 300


if __name__ == "__main__":
    main()
