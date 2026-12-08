"""Executable example for the initial temporal core."""

from rtnq import Timeline


def main():
    timeline = Timeline()
    with timeline.transaction(action="add_product") as tx:
        product = tx.create("Product", name="Laptop", price=1000, quantity=5)
    with timeline.transaction(action="reprice") as tx:
        tx.update(product, price=1200)
    past = timeline.at(revision=1).get(product)
    now = timeline.at().get(product)
    assert past.fields["price"] == 1000
    assert now.fields["price"] == 1200
    print(f"Revision 1: {past.fields['price']}")
    print(f"Revision {timeline.revision}: {now.fields['price']}")


if __name__ == "__main__":
    main()
