"""Bounded structured diagnostic logs, separate from temporal state."""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from threading import RLock
from time import perf_counter
from uuid import uuid4

from .timeline import ValidationError, _clone


_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_SENSITIVE = ("password", "passwd", "secret", "token", "apikey", "authorization",
              "cookie", "credential", "privatekey")


def _redact(value):
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            normalized = "".join(c for c in key.lower() if c.isalnum())
            result[key] = ("[REDACTED]" if any(word in normalized for word in _SENSITIVE)
                           else _redact(item))
        return result
    if type(value) is list:
        return [_redact(item) for item in value]
    return value


class Logger:
    """Thread-safe, bounded in-memory diagnostic stream; no implicit I/O."""

    def __init__(self, timeline_id, *, capacity=1000, level="INFO"):
        if type(capacity) is not int or not 1 <= capacity <= 100000:
            raise ValidationError("Log capacity must be an integer from 1 to 100000")
        self._timeline_id = timeline_id
        self._lock = RLock()
        self._records = deque(maxlen=capacity)
        self._scope = ContextVar("rtnq_log_scope", default=None)
        self._sequence = 0
        self._dropped = 0
        self.set_level(level)

    def set_level(self, level):
        if type(level) is not str or level not in _LEVELS:
            raise ValidationError("Unknown log level")
        with self._lock:
            self._level = level

    @property
    def dropped(self):
        with self._lock:
            return self._dropped

    def records(self):
        with self._lock:
            return tuple(_clone(item) for item in self._records)

    def to_json(self):
        """JSON Lines; callers explicitly choose where to write it."""
        return "\n".join(json.dumps(item, ensure_ascii=True, allow_nan=False)
                         for item in self.records())

    def _emit(self, level, message, fields, *, event="message"):
        if type(message) is not str:
            raise ValidationError("Log message must be a string")
        with self._lock:
            if _LEVELS[level] < _LEVELS[self._level]:
                return
            safe = _redact(_clone(fields))
            scope = self._scope.get() or {"mode": "LIVE", "timeline_id": self._timeline_id}
            self._sequence += 1
            record = {
                "sequence": self._sequence,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "level": level, "event": event, "message": message,
                **scope, "fields": safe,
            }
            if len(self._records) == self._records.maxlen:
                self._dropped += 1
            self._records.append(record)

    def debug(self, message, /, **fields):
        self._emit("DEBUG", message, fields)

    def info(self, message, /, **fields):
        self._emit("INFO", message, fields)

    def warning(self, message, /, **fields):
        self._emit("WARNING", message, fields)

    def error(self, message, /, **fields):
        self._emit("ERROR", message, fields)

    def critical(self, message, /, **fields):
        self._emit("CRITICAL", message, fields)

    @contextmanager
    def operation(self, *, mode, target, action, version="1", kind="transaction"):
        """Internal operation scope; terminal event follows commit/rollback."""
        parent = self._scope.get()
        base = target.revision
        scope = {
            "mode": mode, "timeline_id": target.id,
            "operation_id": str(uuid4()),
            "parent_operation_id": None if parent is None else parent["operation_id"],
            "base_revision": base,
            "action": action if type(action) is str else "<invalid>",
            "version": version if type(version) is str else "<invalid>",
            "kind": kind,
        }
        token = self._scope.set(scope)
        start = perf_counter()
        try:
            self._emit("DEBUG", "Operation started", {}, event="operation.start")
            try:
                yield
            except BaseException as exc:
                self._emit("ERROR", "Operation failed", {
                    "revision": target.revision,
                    "duration_ms": (perf_counter() - start) * 1000,
                    "error_type": type(exc).__name__,
                }, event="operation.failure")
                raise
            else:
                self._emit("INFO", "Operation completed", {
                    "revision": target.revision,
                    "duration_ms": (perf_counter() - start) * 1000,
                }, event="operation.success")
        finally:
            self._scope.reset(token)
