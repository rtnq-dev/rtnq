"""Synthetic balance transfer and opening-balance correction; not banking."""
from rtnq import App, field, model, require, RuleViolation


def main():
    Account = model("Account", code=field("", nonempty=True, unique=True),
                    balance=field(0, min=0)).strict()
    app = App("Balance ledger demo")
    app.register(Account)

    @app.action_ref("transfer", "1")
    def transfer(ctx, source, destination, amount):
        require(source != destination, "Choose different accounts")
        debit = ctx.require_one(Account, code=source)
        credit = ctx.require_one(Account, code=destination)
        require(type(amount) is int and 0 < amount <= debit.balance,
                "Invalid transfer")
        debit.balance -= amount
        credit.balance += amount
        return amount

    with app.transaction():
        a = app.create(Account, code="A", balance=10000)
        b = app.create(Account, code="B", balance=0)
    assert app.timeline.revision == 1
    assert app.run(transfer, source="A", destination="B", amount=2500) == 2500
    assert (a.balance, b.balance) == (7500, 2500)
    history = app.timeline.history()
    try:
        app.run(transfer, source="A", destination="B", amount=8000)
    except RuleViolation:
        pass
    else:
        raise AssertionError("Invalid transfer accepted")
    assert app.timeline.history() == history
    assert app.replay(revision=2).result == 2500

    preview = app.simulate(transfer, source="A", destination="B", amount=1000)
    assert preview.state.get(Account, a.id).balance == 6500
    assert preview.state.get(Account, b.id).balance == 3500
    assert (a.balance, b.balance) == (7500, 2500)

    plan = app.correct(revision=1, model=Account, record_id=a.id,
                       changes={"balance": 12000}, reason="Incorrect opening balance",
                       actor="demo")
    assert plan.at().get(Account, a.id).balance == 9500
    assert plan.at().get(Account, b.id).balance == 2500
    assert app.timeline.history() == history
    assert plan.commit() == 3
    assert app.timeline.history()[:2] == history
    assert (a.balance, b.balance) == (9500, 2500)
    assert app.at(revision=2).get(Account, a.id).balance == 7500
    print("Ledger: original balances 7500/2500; corrected 9500/2500")


if __name__ == "__main__":
    main()
