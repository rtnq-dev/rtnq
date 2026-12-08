"""One business operation in live and hypothetical state; fake adapter only."""

from rtnq import EffectNotAllowed, Timeline


def sell(target, product):
    with target.transaction(action="sale") as tx:
        tx.update(product, quantity=tx.get(product).fields["quantity"] - 1)
        return tx.effect("notify", message="Product sold")


def main():
    live = Timeline()
    sent = []
    live.register_effect("notify", sent.append)
    with live.transaction() as tx:
        product = tx.create("Product", quantity=5)

    branch = live.fork()
    sell(branch, product)
    print("SIMULATED INTENTS:", len(branch.compare().effect_intents))
    print("LIVE MESSAGES:", len(sent))
    assert live.at().get(product).fields["quantity"] == 5
    try:
        branch.commit()
    except EffectNotAllowed:
        print("EFFECTFUL SCENARIO: rejected")
        branch.discard()
    else:
        raise AssertionError("Effectful branch should not commit")

    intent_id = sell(live, product)
    assert not sent
    print("LIVE INTENT:", live.effects()[0].status)
    live.dispatch(intent_id)
    print("FAKE ADAPTER MESSAGES:", len(sent))
    assert len(sent) == 1
    assert live.at().get(product).fields["quantity"] == 4


if __name__ == "__main__":
    main()
