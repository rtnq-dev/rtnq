"""Use the same query across current, historical and simulated state."""

from rtnq import App, derived, model


def main():
    Product = model("Product", name="", price=0, quantity=0, category="",
                    total=derived(lambda p: p.price * p.quantity))
    app = App("Store")
    app.register(Product)
    laptop = app.create(Product, name="Laptop", price=1000, quantity=5, category="hardware")
    app.create(Product, name="Monitor", price=200, quantity=10, category="hardware")
    app.create(Product, name="Cable", price=10, quantity=0, category="accessories")
    past = app.at()
    laptop.price = 1200
    scenario = app.fork()
    scenario.get(Product, laptop.id).price = 1500

    def inventory(view):
        return view.query(Product).where(lambda p: p.quantity > 0).sum("total")

    print("PAST INVENTORY:", inventory(past))
    print("LIVE INVENTORY:", inventory(app))
    print("SCENARIO INVENTORY:", inventory(scenario))
    print("AVAILABLE:", app.query(Product).where(lambda p: p.quantity > 0)
          .order_by("price", descending=True).values("name"))
    for group in app.query(Product).order_by("category").group_by("category"):
        print("GROUP:", group.key, group.rows.sum("total"))
    scenario.discard()
    assert inventory(app) == 8000


if __name__ == "__main__":
    main()
