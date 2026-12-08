"""Persist history and effect dispatch status, using a temporary local database."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import EffectDispatchError, Timeline


def main():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "store.sqlite3"
        live = Timeline(database=path)
        with live.transaction() as tx:
            product = tx.create("Product", price=1000)
        with live.transaction() as tx:
            tx.update(product, price=1200)
            intent = tx.effect("notify", message="Price changed")
        reopened = Timeline(database=path)
        assert reopened.id == live.id
        print("RESTORED REVISION:", reopened.revision)
        print("PAST PRICE:", reopened.at(revision=1).get(product).fields["price"])
        print("LIVE PRICE:", reopened.at().get(product).fields["price"])
        sent = []
        reopened.register_effect("notify", sent.append)
        reopened.dispatch(intent)
        again = Timeline(database=path)
        print("RESTORED EFFECT:", again.effects()[0].status)
        again.register_effect("notify", sent.append)
        try:
            again.dispatch(intent)
        except EffectDispatchError:
            print("DUPLICATE DISPATCH: rejected")
        else:
            raise AssertionError("Duplicate dispatch")
        assert len(sent) == 1


if __name__ == "__main__":
    main()
