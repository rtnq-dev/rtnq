"""Derived values follow the selected record state, with no stored totals."""

from rtnq import App, model, derived


def main():
    Product = model("Product", price=1000, quantity=5,
                    total=derived(lambda p: p.price * p.quantity),
                    tax=derived(lambda p: p.total // 5),
                    gross=derived(lambda p: p.total + p.tax))
    app = App("Store")
    app.register(Product)
    product = app.create(Product)
    product.price = 1200
    past = app.at(revision=1).get(Product, product.id)
    scenario = app.fork()
    alternative = scenario.get(Product, product.id)
    alternative.price = 1500
    print("PAST TOTAL:", past.total)
    print("LIVE TOTAL:", product.total)
    print("SCENARIO TOTAL:", alternative.total)
    print("SCENARIO GROSS:", alternative.gross)
    scenario.commit()
    print("COMMITTED TOTAL:", product.total)
    assert product.total == 7500
    assert past.total == 5000
    assert "total" not in product.to_dict()


if __name__ == "__main__":
    main()
