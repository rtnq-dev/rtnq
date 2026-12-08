"""Lazy derived values evaluated against one detached record snapshot."""

from dataclasses import dataclass
from inspect import isawaitable, iscoroutine, iscoroutinefunction

from .timeline import ValidationError, _clone


class DerivedCycle(ValidationError):
    """A computed field depends recursively on itself."""


@dataclass(frozen=True)
class Derived:
    callback: object

    def __post_init__(self):
        if not callable(self.callback) or iscoroutinefunction(self.callback):
            raise ValidationError("Derived fields require a synchronous callable")


def derived(callback):
    """Declare a read-only computed field from a synchronous Python function."""
    return Derived(callback)


class _Evaluation:
    """Per-read memoization and dependency stack; never shared across reads."""

    def __init__(self, definition, data, record_id):
        self.definition = definition
        self.data = _clone(data)
        self.record_id = record_id
        self.cache = {}
        self.stack = []
        self.view = _ReadOnlyRecord(self)

    def get(self, name):
        if name in self.data:
            return _clone(self.data[name])
        if name not in self.definition._derived:
            raise AttributeError(f"{self.definition.name} has no field {name!r}")
        if name in self.cache:
            return _clone(self.cache[name])
        if name in self.stack:
            chain = " -> ".join([*self.stack, name])
            raise DerivedCycle(f"{self.definition.name}: {chain}")
        self.stack.append(name)
        try:
            value = self.definition._derived[name].callback(self.view)
            if isawaitable(value):
                if iscoroutine(value):
                    value.close()
                raise ValidationError("Asynchronous derived results are not supported")
            self.cache[name] = _clone(value)
            return _clone(self.cache[name])
        finally:
            self.stack.pop()


class _ReadOnlyRecord:
    """Only detached values and same-record derived reads via the public API."""

    __slots__ = ("_evaluation",)

    def __init__(self, evaluation):
        object.__setattr__(self, "_evaluation", evaluation)

    @property
    def id(self):
        return self._evaluation.record_id

    def __getattr__(self, name):
        return self._evaluation.get(name)

    def __setattr__(self, name, value):
        raise AttributeError("Derived calculations receive a read-only record")

    def __delattr__(self, name):
        raise AttributeError("Derived calculations receive a read-only record")
