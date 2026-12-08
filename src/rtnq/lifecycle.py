"""Explicit synchronous application sessions and deterministic resource cleanup."""

from contextlib import contextmanager
from inspect import isawaitable, iscoroutine, iscoroutinefunction
from threading import RLock, get_ident

from .timeline import TransactionError, ValidationError, _name


class LifecycleError(RuntimeError):
    """An operation is invalid in the current lifecycle state."""


def _validate(callback):
    if not callable(callback) or iscoroutinefunction(callback):
        raise ValidationError("Lifecycle callbacks must be synchronous callables")


def _call(callback, app):
    result = callback(app)
    if isawaitable(result):
        if iscoroutine(result):
            result.close()
        raise LifecycleError("Asynchronous lifecycle callbacks are unsupported")
    return result


class Lifecycle:
    """One active session per app; never a transaction or a replay context."""

    def __init__(self, app):
        self._app = app
        self._lock = RLock()
        self._state = "idle"
        self._owner = None
        self._start = []
        self._stop = []
        self._factories = {}
        self._resources = {}

    @property
    def state(self):
        with self._lock:
            return self._state

    def _idle(self):
        if self._state != "idle":
            raise LifecycleError(f"Application lifecycle is {self._state}")

    def add_hook(self, phase, callback):
        _validate(callback)
        with self._lock:
            self._idle()
            (self._start if phase == "start" else self._stop).append(callback)
        return callback

    def add_resource(self, name, factory):
        name = _name(name, "Resource name")
        _validate(factory)
        with self._lock:
            self._idle()
            if name in self._factories:
                raise ValidationError(f"Duplicate resource name: {name}")
            self._factories[name] = factory
        return factory

    def get_resource(self, name):
        with self._lock:
            if self._owner != get_ident() or self._state == "idle":
                raise LifecycleError("Resources belong to the active session's owning thread")
            if name not in self._resources:
                raise LifecycleError(f"Resource is not available: {name}")
            return self._resources[name]

    def _set_state(self, state):
        with self._lock:
            self._state = state

    @contextmanager
    def session(self):
        live = self._app.timeline
        with live._lock, self._lock:
            self._idle()
            if live._active or live._scenario_active:
                raise TransactionError("Start a session outside live or scenario transactions")
            self._owner = get_ident()
            self._state = "starting"

        exits = []
        errors = []
        started = False
        try:
            for name, factory in self._factories.items():
                manager = _call(factory, self._app)
                # Use special methods on the type, like Python's with protocol.
                enter = getattr(type(manager), "__enter__", None)
                exit_ = getattr(type(manager), "__exit__", None)
                if not callable(enter) or not callable(exit_):
                    raise LifecycleError(f"Resource {name} must be a synchronous context manager")
                value = enter(manager)
                exits.append((name, manager, exit_))
                with self._lock:
                    self._resources[name] = value
            for hook in self._start:
                _call(hook, self._app)
            started = True
            self._set_state("running")
            yield self._app
        except BaseException as exc:
            errors.append(exc)
        finally:
            self._set_state("stopping")
            # Stop hooks apply only after successful startup; all are attempted.
            if started:
                for hook in reversed(self._stop):
                    try:
                        _call(hook, self._app)
                    except BaseException as exc:
                        errors.append(exc)
            # Close acquired resources even after partial startup or failure.
            # Exit methods receive no exception: cleanup cannot suppress errors.
            for name, manager, exit_ in reversed(exits):
                try:
                    exit_(manager, None, None, None)
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    with self._lock:
                        self._resources.pop(name, None)
            with self._lock:
                self._owner = None
                self._state = "idle"

        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("RTNQ application and cleanup failures", errors)

    def launch(self, callback):
        _validate(callback)
        with self.session():
            return _call(callback, self._app)
