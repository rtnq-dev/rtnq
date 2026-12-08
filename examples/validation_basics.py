"""Business invariants work in implicit, grouped and simulated transactions."""

from rtnq import App, RuleViolation, derived, model, require


def main():
    Product = model("Product", name="", price=0, quantity=0,
                    total=derived(lambda p: p.price * p.quantity))

    @Product.validate
    def rules(p):
        require(bool(p.name), "Name is required")
        require(p.price >= 0, "Invalid price")
        require(p.quantity >= 0, "Invalid quantity")
        require(p.total <= 10000, "Inventory limit")

    app = App("Store")
    app.register(Product)
    p = app.create(Product, name="Laptop", price=1000, quantity=5)
    try:
        p.price = -100
    except RuleViolation as error:
        print("REJECTED:", error)
    with app.transaction():
        p.price = 3000
        p.quantity = 3
    print("VALID TOTAL:", p.total)
    branch = app.fork()
    try:
        branch.get(Product, p.id).quantity = 10
    except RuleViolation as error:
        print("SCENARIO REJECTED:", error)
    print("LIVE TOTAL:", p.total)
    print("LIVE REVISION:", app.timeline.revision)
    branch.discard()
    assert p.total == 9000
    assert app.timeline.revision == 2


if __name__ == "__main__":
    main()
