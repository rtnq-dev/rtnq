"""HTTP adapter tests, including actual loopback requests."""

from http.client import HTTPConnection
import json
from threading import Thread
import unittest

from rtnq import App, HTTPError, Response, ValidationError, model, require


class WebTests(unittest.TestCase):
    def setUp(self):
        self.app = App("Store")
        self.Product = model("Product", price=100)

        @self.Product.validate
        def valid(p):
            require(p.price >= 0, "private rule detail")

        self.app.register(self.Product)
        self.p = self.app.create(self.Product)

        @self.app.get("/products")
        def products():
            return self.app.query(self.Product).all()

        @self.app.get("/products/{id}")
        def product(request):
            try:
                return self.app.get(self.Product, request.params["id"])
            except KeyError:
                raise HTTPError(404, "Product not found")

        @self.app.get("/query")
        def query(request):
            return request.query

        @self.app.action("price", "1")
        def price(ctx, value):
            ctx.get(self.Product, self.p.id).price = value
            return value

        @self.app.post("/price")
        def update(request):
            if type(request.json) is not dict or "value" not in request.json:
                raise HTTPError(400, "Value required")
            return {"price": self.app.run("price", "1", value=request.json["value"])}

    def dispatch(self, method, path, body=b"", content_type=None):
        status, payload, allowed = self.app.web.dispatch(method, path, body=body,
                                                         content_type=content_type)
        return status, json.loads(payload) if payload else None, allowed

    def test_model_lookup_and_get_route(self):
        self.assertEqual(self.app.get(self.Product, self.p.id).price, 100)
        self.assertEqual(self.dispatch("GET", "/products"),
                         (200, [{"id": self.p.id, "price": 100}], ()))
        self.assertEqual(self.dispatch("GET", "/products/" + self.p.id)[1]["price"], 100)
        self.assertEqual(self.app.timeline.revision, 1)

    def test_query_parameters(self):
        self.assertEqual(self.dispatch("GET", "/query?q=a+b&q=c&blank=")[1],
                         {"q": ["a b", "c"], "blank": [""]})

    def test_mutation_and_replay(self):
        self.assertEqual(self.dispatch("POST", "/price", b'{"value":120}', "application/json"),
                         (200, {"price": 120}, ()))
        self.assertEqual(self.p.price, 120)
        self.assertEqual(self.app.replay(revision=2).result, 120)

    def test_validation_rollback_and_error_redaction(self):
        status, data, _ = self.dispatch("POST", "/price", b'{"value":-1}', "application/json")
        self.assertEqual((status, data), (400, {"error": "Invalid operation"}))
        self.assertEqual(self.p.price, 100)
        self.assertEqual(self.app.timeline.revision, 1)
        self.assertNotIn("private rule detail", self.app.log.to_json())

    def test_not_found_and_wrong_method(self):
        self.assertEqual(self.dispatch("GET", "/unknown")[0], 404)
        self.assertEqual(self.dispatch("GET", "/products/unknown")[0], 404)
        self.assertEqual(self.dispatch("GET", "/price"), (405, {"error": "Method not allowed"}, ("POST",)))

    def test_bad_json(self):
        for body in (b'{', b'{"value":NaN}', b'{"value":1,"value":2}', b'\xff'):
            self.assertEqual(self.dispatch("POST", "/price", body, "application/json")[0], 400)
        self.assertEqual(self.dispatch("POST", "/price", b'{}', "text/plain")[0], 415)
        self.assertEqual(self.dispatch("POST", "/price", b'x' * (1024*1024+1), "application/json")[0], 413)
        self.assertEqual(self.dispatch("GET", "/products", b'{}', "application/json")[0], 400)

    def test_bad_targets(self):
        for path in ("//host/products", "/products/%2F", "/products/%ZZ",
                     "/products/..", "/query?a=%FF", "/products#frag"):
            self.assertEqual(self.dispatch("GET", path)[0], 400, path)

    def test_path_segment_validation(self):
        self.app.get("/segment/{value}")(
            lambda request: request.params["value"]
        )
        for value in ("abcXYZ019._~-", "a" * 4087):
            self.assertEqual(
                self.dispatch("GET", "/segment/" + value)[:2],
                (200, value)
            )
        self.assertEqual(
            self.dispatch("GET", "/segment/%41")[1], "A"
        )
        for value in ("", ".", "..", "%2F", "%00",
                      "%C3%A9", "abc!", "a" * 4088):
            self.assertEqual(
                self.dispatch("GET", "/segment/" + value)[0],
                400
            )

    def test_route_registration(self):
        for path in ("/products/{other}", "/products/fixed"):
            with self.assertRaises(ValidationError):
                self.app.get(path)(lambda: None)
        for path in ("relative", "/a//b", "/{id}/{id}", "/../x"):
            with self.assertRaises(ValidationError):
                self.app.get(path)
        with self.assertRaises(ValidationError):
            self.app.route("TRACE", "/x")
        with self.assertRaises(ValidationError):
            self.app.get("/bad")(lambda x, y: None)
        async def handler():
            return 1
        with self.assertRaises(ValidationError):
            self.app.get("/async")(handler)

    def test_response_status_and_error(self):
        self.app.post("/created")(lambda: Response({"ok": True}, 201))
        self.app.route("DELETE", "/empty")(lambda: Response(None, 204))
        self.assertEqual(self.dispatch("POST", "/created")[0], 201)
        self.assertEqual(self.dispatch("DELETE", "/empty"), (204, None, ()))

    def test_internal_error_does_not_expose_details(self):
        @self.app.get("/failure")
        def failure():
            raise RuntimeError("secret detail")
        self.assertEqual(self.dispatch("GET", "/failure"),
                         (500, {"error": "Internal server error"}, ()))
        self.assertNotIn("secret detail", self.app.log.to_json())
        self.app.get("/bad-response")(lambda: object())
        self.assertEqual(self.dispatch("GET", "/bad-response")[0], 500)

    def test_historical_and_scenario_query(self):
        self.p.price = 120
        @self.app.get("/past")
        def past():
            return self.app.at(revision=1).query(self.Product)
        @self.app.get("/preview")
        def preview():
            branch = self.app.fork()
            try:
                branch.get(self.Product, self.p.id).price = 150
                return branch.query(self.Product)
            finally:
                branch.discard()
        self.assertEqual(self.dispatch("GET", "/past")[1][0]["price"], 100)
        self.assertEqual(self.dispatch("GET", "/preview")[1][0]["price"], 150)
        self.assertEqual(self.p.price, 120)

    def test_http_round_trip_and_protection(self):
        with self.app.web.server(port=0) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def request(method, path, body=None, headers=None):
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        conn.request(method, path, body=body, headers=headers or {})
                        response = conn.getresponse()
                        return response.status, response.getheaders(), response.read()
                    finally:
                        conn.close()
                status, headers, body = request("GET", "/products")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)[0]["price"], 100)
                self.assertIn(("Cache-Control", "no-store"), headers)
                self.assertIn(("X-Content-Type-Options", "nosniff"), headers)
                self.assertEqual(request("GET", "/products", headers={"Host": "evil.test"})[0], 400)
                self.assertEqual(request("POST", "/price", '{"value":300}',
                                 {"Origin": "https://evil.test", "Content-Type": "application/json"})[0], 403)
                self.assertEqual(request("POST", "/price", "value=300",
                                 {"Content-Type": "application/x-www-form-urlencoded"})[0], 415)
                self.assertEqual(request("POST", "/price", headers={"Content-Length": "1048577"})[0], 413)
                self.assertEqual(request("POST", "/price", headers={"Transfer-Encoding": "chunked"})[0], 400)
                self.assertEqual(self.p.price, 100)
                status, _, body = request("POST", "/price", '{"value":140}',
                                           {"Content-Type": "application/json"})
                self.assertEqual((status, json.loads(body)), (200, {"price": 140}))
                self.assertEqual(self.p.price, 140)
                status, headers, _ = request("GET", "/price")
                self.assertEqual(status, 405)
                self.assertIn(("Allow", "POST"), headers)
            finally:
                server.shutdown()
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_rejected_requests_with_unread_body(self):
        revision = self.app.timeline.revision
        with self.app.web.server(port=0) as server:
            thread = Thread(
                target=server.serve_forever, daemon=True
            )
            thread.start()
            try:
                cases = (
                    (415, {
                        "Content-Type":
                            "application/x-www-form-urlencoded"
                    }),
                    (403, {
                        "Origin": "https://evil.test",
                        "Content-Type": "application/json"
                    }),
                    (400, {
                        "Host": "evil.test",
                        "Content-Type": "application/json"
                    }),
                )
                for expected, headers in cases:
                    with self.subTest(status=expected):
                        conn = HTTPConnection(
                            "127.0.0.1", server.server_port,
                            timeout=5
                        )
                        try:
                            conn.request(
                                "POST", "/price",
                                body=b"x" * (128 * 1024),
                                headers=headers
                            )
                            response = conn.getresponse()
                            self.assertEqual(
                                response.status, expected
                            )
                            self.assertEqual(
                                response.getheader("Connection"),
                                "close"
                            )
                            self.assertIn(
                                "error", json.loads(response.read())
                            )
                        finally:
                            conn.close()
                self.assertEqual(self.p.price, 100)
                self.assertEqual(
                    self.app.timeline.revision, revision
                )
            finally:
                server.shutdown()
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_bad_port(self):
        for value in (-1, 65536, True, "8000"):
            with self.assertRaises(ValidationError):
                self.app.web.server(port=value)


if __name__ == "__main__":
    unittest.main()
