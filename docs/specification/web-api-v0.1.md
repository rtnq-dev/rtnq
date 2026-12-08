# Web API — local development HTTP adapter

Status: experimental, local-only. Not a production HTTP server.

```python
from rtnq import App, model

app = App("Store")
Product = model("Product", price=1000)
app.register(Product)
app.create(Product)

@app.get("/products")
def products():
    return app.query(Product).all()

@app.post("/products")
def add_product(request):
    return app.create(Product, **request.json)

if __name__ == "__main__":
    app.serve(port=8000)
```

- app.get(path) and app.post(path) register route decorators. Existing
  app.get(Model, record_id) continues to resolve models. app.route(method,
  path) also supports PUT, PATCH and DELETE. Handlers are synchronous and
  accept either zero arguments or one Request. Route patterns support literal
  ASCII segments and single-segment named parameters, e.g. /products/{id}.
  Overlapping patterns for the same method are rejected. Paths are exact;
  no implicit trailing slash redirects. Request has method, path, params,
  query (lists of strings per key), and json (decoded body or None).
- Return managed JSON values, tuples/lists, Query, QueryRow or ModelInstance.
  Model/row exports include ID and all stored fields, not derived fields.
  Explicitly select public fields for applications with sensitive data;
  automatic serialization does not redact data. Response(data, status)
  sets an HTTP status; HTTPError(4xx, public_message) returns a deliberate
  client error. ValidationError from handlers becomes generic 400;
  unexpected exceptions become generic 500 with error class in diagnostics.
  No implicit exposure of stack traces. 404 and 405 are supported.
- Handlers choose their own transaction boundaries. A request is not an
  automatic transaction; use app.run for replayable business actions or
  app.transaction for grouped mutations. A response serialization or network
  failure may happen after a committed action. No automatic idempotency or
  retries. GET handlers should not mutate state. HTTP request metadata is
  not automatically recorded as action inputs. Use explicit action arguments.
- app.serve(port=8000) starts a single-threaded stdlib HTTPServer bound only
  to IPv4 loopback (127.0.0.1), within an App lifecycle session, until Ctrl+C.
  app.web.server(port=0) creates an ephemeral-port server for tests; caller
  manages lifecycle and closure. app.web.dispatch is a direct in-process
  adapter test API, not a network security boundary.
- Network requests require a matching localhost/127.0.0.1 Host and port.
  Origin, if present, must match the HTTP Host. No CORS headers; JSON
  content type required for mutation methods. Reject transfer encoding,
  ambiguous content lengths and bodies above 1 MiB. JSON rejects duplicate
  keys and nonfinite numbers. Responses are no-store and nosniff. Requests
  have a socket timeout; the server is not hardened against resource exhaustion.
- No authentication, authorization, TLS, CSRF tokens, sessions, static assets,
  HTML templating, multipart uploads, streaming, WebSocket, async handlers,
  middleware or production concurrency. Local processes can access the server.
  Never expose it through a reverse proxy or tunnel to untrusted clients.
  Do not use it for sensitive production data.
- Run [the example](../../examples/web_basics.py) from the checkout:
  PYTHONPATH=src python3 examples/web_basics.py, then visit
  http://127.0.0.1:8000/products. Use --smoke to run a nonblocking example.
  See [tests](../../tests/test_web.py) and [Replay API](replay-api-v0.1.md).

The adapter now also accepts explicit HTMLResponse(html) for trusted local pages. The network layer emits text/html and a restrictive same-origin CSP (inline scripts/styles permitted for the demo). Never interpolate unescaped request data into HTML. The dispatch test API retains its three-element return tuple. See [Time Store](../../examples/time_store/README.md). This is not a template engine or production security boundary.

## Explicit response projections

```python
from rtnq import project

app.web.require_projections()

@app.get("/products")
def products():
    return project(app.query(Product), "id", "price")
```

project(source, *fields) accepts a ModelInstance, QueryRow or Query. It returns a detached dictionary or a list of dictionaries in query order. Only explicitly named fields are returned, including id only if requested (None for standalone values). Stored and derived fields can be selected; only selected derived fields and their dependencies are evaluated using one coherent stored snapshot per row. Unknown, duplicate, empty or non-string field selections raise ValidationError, including empty queries. No wildcard or automatic relation traversal. Nested managed containers are copied as complete selected values, not recursively redacted. For bound rows the selection reflects one record snapshot per row, not a multi-row transaction; use a Query for a coherent captured collection.

Optional app.web.require_projections() disables automatic serialization of ModelInstance, QueryRow and Query objects for that adapter, including nested values and empty queries. Raw objects in a handler response fail closed with generic 500 (response programming error). Explicit JSON dictionaries and lists remain permitted; HTMLResponse is unaffected. Legacy behavior is unchanged without opt-in. Select fields in trusted route code rather than passing arbitrary client-controlled names. This prevents accidental automatic exposure, not intentional disclosure via explicit dictionaries, derived values or HTML; no authentication, authorization, nested redaction or production security boundary.
