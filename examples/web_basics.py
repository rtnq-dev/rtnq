"""A runnable local API, with a nonblocking smoke mode for CI."""

import json
import sys

from rtnq import App, HTTPError, model, require

app = App("Store")
Product = model("Product", name="Laptop", price=1000, quantity=5)


@Product.validate
def valid(p):
    require(p.price >= 0, "Invalid price")


app.register(Product)
product = app.create(Product)


@app.get("/products")
def products():
    return app.query(Product).all()


@app.get("/inventory")
def inventory():
    return {"total": app.query(Product).sum(lambda p: p.price * p.quantity)}


@app.action("price", "1")
def price(ctx, value):
    item = ctx.get(Product, product.id)
    item.price = value
    return item.price


@app.post("/price")
def update(request):
    if type(request.json) is not dict or "value" not in request.json:
        raise HTTPError(400, "Value required")
    return {"price": app.run("price", "1", value=request.json["value"])}


def smoke():
    status, body, _ = app.web.dispatch("GET", "/inventory")
    print("GET INVENTORY:", status, json.loads(body)["total"])
    status, body, _ = app.web.dispatch("POST", "/price", body=b'{"value":1200}',
                                        content_type="application/json")
    print("POST PRICE:", status, json.loads(body)["price"])
    print("REPLAY VERIFIED:", app.replay(revision=2).result)
    status, _, _ = app.web.dispatch("POST", "/price", body=b'{"value":-1}',
                                     content_type="application/json")
    print("INVALID PRICE:", status)
    assert product.price == 1200 and app.timeline.revision == 2


if __name__ == "__main__":
    if "--smoke" in sys.argv:
        smoke()
    else:
        app.serve()
