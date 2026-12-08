"""The first high-level RTNQ programming example."""

from rtnq import App, model


def main():
    Product = model("Product", name="", price=0, quantity=0)
    app = App("Store")
    app.register(Product)
    product = app.create(Product, name="Laptop", price=1000, quantity=5)
    product.price = 1200
    with app.transaction():
        product.price = 1300
        product.quantity = 4

    print("INFERRED TYPE:", Product.field_types["price"].__name__)
    print("PAST PRICE:", app.at(revision=1).get(Product, product.id).price)
    trial = app.fork()
    alternative = trial.get(Product, product.id)
    alternative.price = 1500
    print("LIVE PRICE:", product.price)
    print("SCENARIO PRICE:", alternative.price)
    trial.commit()
    print("COMMITTED PRICE:", product.price)
    assert product.price == 1500
    assert app.timeline.revision == 4

    local = Product(name="Untracked", price=20)
    local.price = 22
    assert local.id is None
    assert app.timeline.revision == 4
    print("UNTRACKED PRICE:", local.price)


if __name__ == "__main__":
    main()
