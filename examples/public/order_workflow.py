"""Synthetic stock reservation and fulfillment; no external effects."""
from rtnq import App, field, model, require


def main():
    Stock = model("Stock", available=field(0, min=0),
                  reserved=field(0, min=0)).strict()
    Order = model("Order", stock_id=field(None, references="Stock"),
                  quantity=field(0, min=1),
                  status=field("RESERVED", choices=["RESERVED", "FULFILLED"])).strict()
    app = App("Order workflow demo")
    app.register_models(Stock, Order)

    @app.action_ref("reserve", "1")
    def reserve(ctx, stock_id, quantity):
        stock = ctx.require_record(Stock, stock_id)
        require(type(quantity) is int and 0 < quantity <= stock.available,
                "Insufficient stock")
        ctx.update(stock, available=stock.available - quantity,
                   reserved=stock.reserved + quantity)
        return ctx.create(Order, stock_id=stock_id, quantity=quantity).id

    @app.action_ref("fulfill", "1")
    def fulfill(ctx, order_id):
        order = ctx.require_record(Order, order_id)
        require(order.status == "RESERVED", "Order must be reserved")
        stock = ctx.require_record(Stock, order.stock_id)
        require(stock.reserved >= order.quantity, "Invalid reservation")
        stock.reserved -= order.quantity
        order.status = "FULFILLED"
        return order.status

    stock = app.create(Stock, available=10)
    order_id = app.run(reserve, stock_id=stock.id, quantity=3)
    assert app.replay(revision=2).result == order_id
    assert (stock.available, stock.reserved) == (7, 3)
    assert app.run(fulfill, order_id=order_id) == "FULFILLED"
    assert (stock.available, stock.reserved) == (7, 0)
    assert app.at(revision=2).get(Order, order_id).status == "RESERVED"
    history = app.timeline.history()
    with app.scenario() as trial:
        trial_order = trial.run(reserve, stock_id=stock.id, quantity=2)
        assert trial.get(Order, trial_order).status == "RESERVED"
        assert trial.get(Stock, stock.id).available == 5
        assert stock.available == 7
    assert app.timeline.history() == history
    assert app.replay(revision=3).result == "FULFILLED"
    print("Orders: fulfilled 3; live available 7; hypothetical available 5")


if __name__ == "__main__":
    main()
