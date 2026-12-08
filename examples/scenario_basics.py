"""Try a hypothetical price without changing live state."""

from rtnq import RevisionConflict, Timeline


def main():
    live = Timeline()
    with live.transaction() as tx:
        product = tx.create("Product", name="Laptop", price=1000, quantity=5)

    trial = live.fork()
    with trial.transaction() as tx:
        tx.update(product, price=1500)
    print("LIVE:", live.at().get(product).fields["price"])
    print("SCENARIO:", trial.at().get(product).fields["price"])
    diff = trial.compare()
    assert diff.updated[0].after.fields["price"] == 1500

    stale = live.fork()
    trial.commit()
    print("COMMITTED:", live.at().get(product).fields["price"])
    try:
        stale.commit()
    except RevisionConflict:
        print("STALE SCENARIO: rejected")
        stale.discard()
    else:
        raise AssertionError("stale scenario was applied")
    assert live.at(revision=1).get(product).fields["price"] == 1000


if __name__ == "__main__":
    main()
