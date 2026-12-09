"""Small synchronous loopback-only development HTTP adapter."""

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from inspect import signature, isawaitable, iscoroutine, iscoroutinefunction
import json
import re
from socket import SHUT_WR
from time import monotonic
from urllib.parse import unquote, parse_qs, urlsplit

from .models import ModelInstance
from .derived import _Evaluation
from .query import Query, QueryRow
from .timeline import ValidationError, _clone


_MAX_BODY = 1024 * 1024
_REJECT_DRAIN_TIMEOUT = 0.5
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_SEGMENT_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ""abcdefghijklmnopqrstuvwxyz""0123456789._~-")
_PARAM = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)\}\Z")


class HTTPError(Exception):
    """An explicitly public client error."""

    def __init__(self, status, message):
        if type(status) is not int or not 400 <= status <= 499 or type(message) is not str:
            raise ValidationError("HTTPError requires a 4xx status and public message")
        self.status, self.message = status, message
        super().__init__(message)


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    params: dict
    query: dict
    json: object


@dataclass(frozen=True)
class Response:
    data: object
    status: int = 200


@dataclass(frozen=True)
class HTMLResponse:
    """Explicit trusted HTML; never interpolate unescaped request data."""

    html: str


def _parts(path, *, template=False):
    if type(path) is not str or not path.startswith("/") or len(path) > 4096:
        raise ValidationError("Invalid route path")
    if path == "/":
        return ()
    if not template and re.search(r"%(?![0-9A-Fa-f]{2})", path):
        raise ValidationError("Invalid path encoding")
    parts = path[1:].split("/")
    if not template:
        try:
            parts = [unquote(p, errors="strict") for p in parts]
        except UnicodeError:
            raise ValidationError("Invalid path encoding") from None
    if any(p in (".", "..") or not ((p and all(c in _SEGMENT_CHARS for c in p)) or
           (template and _PARAM.fullmatch(p))) for p in parts):
        raise ValidationError("Invalid path segment")
    return tuple(parts)


def _decode(body):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def constant(value):
        raise ValueError("Nonfinite JSON value")

    try:
        return _clone(json.loads(body.decode("utf-8"), object_pairs_hook=pairs,
                                 parse_constant=constant))
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPError(400, "Invalid JSON body") from None


def project(source, /, *fields):
    """Return detached JSON-ready data with only explicitly selected fields.

    A Query yields a list; a QueryRow or ModelInstance yields one dict.
    Validate the selection even for an empty query. Do not evaluate
    unselected derived fields or expose record IDs implicitly.
    """
    if not isinstance(source, (Query, QueryRow, ModelInstance)):
        raise ValidationError("Projection requires a query or model record")
    definition = source._definition
    if (not fields or any(type(name) is not str for name in fields)
            or len(set(fields)) != len(fields)):
        raise ValidationError("Projection requires distinct field names")
    if any(name != "id" and name not in definition.field_types for name in fields):
        raise ValidationError("Unknown projection field")

    def select(row):
        # One coherent stored post-image per row, not per-field live reads.
        data = row.to_dict()
        evaluation = None
        result = {}
        for name in fields:
            if name == "id":
                result[name] = row.id
            elif name in data:
                result[name] = data[name]
            else:
                if evaluation is None:
                    evaluation = _Evaluation(definition, data, row.id)
                result[name] = evaluation.get(name)
        return _clone(result)

    if isinstance(source, Query):
        return [select(row) for row in source]
    return select(source)


def _export(value, depth=0, *, explicit=False):
    if depth > 100:
        raise ValidationError("Response nesting limit exceeded")
    if explicit and isinstance(value, (Query, QueryRow, ModelInstance)):
        raise ValidationError("Explicit projection required for model responses")
    if isinstance(value, (QueryRow, ModelInstance)):
        return _clone({"id": value.id, **value.to_dict()})
    if isinstance(value, Query):
        value = value.all()
    if type(value) in (tuple, list):
        return [_export(item, depth + 1, explicit=explicit) for item in value]
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValidationError("Response keys must be strings")
        return {key: _export(item, depth + 1, explicit=explicit) for key, item in value.items()}
    return _clone(value)


def _encode(response, *, explicit=False):
    if type(response.status) is not int or not 200 <= response.status <= 599:
        raise ValidationError("Invalid HTTP response status")
    if response.status in (204, 304):
        if response.data is not None:
            raise ValidationError("Bodyless response must contain None")
        return response.status, b""
    return response.status, json.dumps(_export(response.data, explicit=explicit), ensure_ascii=True,
                                       allow_nan=False, separators=(",", ":")).encode("utf-8")


class WebAdapter:
    """Literal and single-segment parameter routes, no implicit transactions."""

    def __init__(self, app):
        self.app = app
        self._routes = []
        self._explicit_projections = False

    def require_projections(self):
        """Opt in to rejecting automatic serialization of model objects."""
        self._explicit_projections = True

    def route(self, method, path):
        if method not in _METHODS:
            raise ValidationError("Unsupported route method")
        parts = _parts(path, template=True)
        names = [m.group(1) for p in parts if (m := _PARAM.fullmatch(p))]
        if len(set(names)) != len(names):
            raise ValidationError("Duplicate path parameter")

        def decorate(callback):
            if not callable(callback) or iscoroutinefunction(callback):
                raise ValidationError("Routes require synchronous callables")
            try:
                sig = signature(callback)
                try:
                    sig.bind(object())
                    takes_request = True
                except TypeError:
                    sig.bind()
                    takes_request = False
            except (ValueError, TypeError):
                raise ValidationError("Route must accept zero arguments or one Request") from None
            # Reject ambiguous overlapping patterns for the same method.
            for old_method, old_parts, _, _ in self._routes:
                if method == old_method and len(parts) == len(old_parts) and all(
                    a == b or _PARAM.fullmatch(a) or _PARAM.fullmatch(b)
                    for a, b in zip(parts, old_parts)
                ):
                    raise ValidationError("Overlapping route")
            self._routes.append((method, parts, callback, takes_request))
            return callback
        return decorate

    def dispatch(self, method, target, *, body=b"", content_type=None):
        return self._dispatch_response(method, target, body, content_type)[:3]

    def _dispatch_response(self, method, target, body, content_type):
        """Return status, JSON bytes and allowed methods (for 405)."""
        try:
            return self._dispatch(method, target, body, content_type)
        except HTTPError as exc:
            status, payload = _encode(Response({"error": exc.message}, exc.status))
            return status, payload, (), "application/json; charset=utf-8"
        except Exception as exc:
            # Never return internal exception messages or tracebacks.
            self.app.log.error("HTTP request failed", error_type=type(exc).__name__)
            status, payload = _encode(Response({"error": "Internal server error"}, 500))
            return status, payload, (), "application/json; charset=utf-8"

    def _dispatch(self, method, target, body, content_type):
        try:
            if type(target) is not str or len(target) > 8192 or any(ord(c) < 32 for c in target):
                raise ValueError
            url = urlsplit(target)
            if url.scheme or url.netloc or url.fragment or not target.startswith("/") or target.startswith("//"):
                raise ValueError
            parts = _parts(url.path)
            if re.search(r"%(?![0-9A-Fa-f]{2})", url.query):
                raise ValueError
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=100, errors="strict")
        except (ValueError, UnicodeError):
            raise HTTPError(400, "Invalid request target") from None
        if type(body) is not bytes or len(body) > _MAX_BODY:
            raise HTTPError(413, "Request body too large")
        if method == "GET" and body:
            raise HTTPError(400, "GET body not supported")
        data = None
        if body:
            if content_type != "application/json":
                raise HTTPError(415, "Expected application/json")
            data = _decode(body)
        allowed = []
        for route_method, pattern, callback, takes_request in self._routes:
            if len(pattern) != len(parts):
                continue
            params = {}
            for expected, actual in zip(pattern, parts):
                match = _PARAM.fullmatch(expected)
                if match:
                    params[match.group(1)] = actual
                elif expected != actual:
                    break
            else:
                allowed.append(route_method)
                if method != route_method:
                    continue
                request = Request(method, url.path, params, query, data)
                try:
                    result = callback(request) if takes_request else callback()
                except ValidationError:
                    raise HTTPError(400, "Invalid operation") from None
                if isawaitable(result):
                    if iscoroutine(result):
                        result.close()
                    raise ValidationError("Asynchronous route results are unsupported")
                if isinstance(result, HTMLResponse):
                    if type(result.html) is not str:
                        raise ValidationError("HTML response must be a string")
                    return 200, result.html.encode("utf-8"), (), "text/html; charset=utf-8"
                if not isinstance(result, Response):
                    result = Response(result)
                status, payload = _encode(result, explicit=self._explicit_projections)
                return status, payload, (), "application/json; charset=utf-8"
        if allowed:
            status, payload = _encode(Response({"error": "Method not allowed"}, 405))
            return status, payload, tuple(sorted(set(allowed))), "application/json; charset=utf-8"
        raise HTTPError(404, "Route not found")

    def server(self, *, port=8000):
        """Create a local single-threaded development server; caller closes it."""
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValidationError("Port must be an integer from 0 to 65535")
        adapter = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def setup(self):
                self.request.settimeout(5)
                super().setup()

            def log_message(self, *args):
                pass  # Never log URLs, query values or headers by default.

            def _reply(self, status, payload, allowed=(), content_type="application/json; charset=utf-8"):
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                if allowed:
                    self.send_header("Allow", ", ".join(allowed))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            def _error(self, status, message):
                code, payload = _encode(Response({"error": message}, status))
                self._reply(code, payload)
                self._finish_rejection()

            def _finish_rejection(self):
                # Deliver the response before discarding unread input.
                # Never dispatch or parse rejected request bodies.
                try:
                    self.wfile.flush()
                    self.connection.shutdown(SHUT_WR)
                    deadline = monotonic() + _REJECT_DRAIN_TIMEOUT
                    remaining = _MAX_BODY
                    while remaining:
                        timeout = deadline - monotonic()
                        if timeout <= 0:
                            break
                        self.connection.settimeout(timeout)
                        chunk = self.connection.recv(
                            min(65536, remaining)
                        )
                        if not chunk:
                            break
                        remaining -= len(chunk)
                except OSError:
                    # A disconnected peer or expired drain is final.
                    pass

            def _handle(self):
                port = self.server.server_port
                hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
                if port == 80:
                    hosts.update(("127.0.0.1", "localhost"))
                host = self.headers.get_all("Host") or []
                if len(host) != 1 or host[0] not in hosts:
                    return self._error(400, "Invalid Host")
                origins = self.headers.get_all("Origin") or []
                if origins and origins != ["http://" + host[0]]:
                    return self._error(403, "Cross-origin request rejected")
                if self.headers.get_all("Transfer-Encoding"):
                    return self._error(400, "Transfer encoding unsupported")
                lengths = self.headers.get_all("Content-Length") or []
                if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
                    return self._error(400, "Invalid Content-Length")
                length = int(lengths[0]) if lengths else 0
                if length > _MAX_BODY:
                    return self._error(413, "Request body too large")
                if self.command == "GET" and length:
                    return self._error(400, "GET body not supported")
                types = self.headers.get_all("Content-Type") or []
                if len(types) > 1:
                    return self._error(400, "Multiple Content-Type headers")
                if length and (not types or self.headers.get_content_type() != "application/json"):
                    return self._error(415, "Expected application/json")
                # Disallow form-based cross-site mutations, even with an empty body.
                if self.command in ("POST", "PUT", "PATCH", "DELETE") and (
                    not types or self.headers.get_content_type() != "application/json"
                ):
                    return self._error(415, "Expected application/json")
                body = self.rfile.read(length) if length else b""
                if len(body) != length:
                    return self._error(400, "Incomplete body")
                self._reply(*adapter._dispatch_response(self.command, self.path, body,
                             self.headers.get_content_type() if types else None))

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle
            do_HEAD = do_OPTIONS = _handle

        return HTTPServer(("127.0.0.1", port), Handler)

    def serve(self, *, port=8000):
        with self.server(port=port) as server, self.app.session():
            print(f"RTNQ development server: http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
