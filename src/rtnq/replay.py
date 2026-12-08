"""Registered synchronous actions and isolated single-commit verification."""

from dataclasses import asdict, dataclass
from datetime import datetime
from inspect import isawaitable, iscoroutine, iscoroutinefunction

from .scenario import _same_value
from .timeline import (
    HistoryUnavailable, TransactionError, ValidationError, _clone, _name, _utc,
)


_PREFIX = "action:"
_MISSING_VERSION = object()


@dataclass(frozen=True, slots=True)
class ActionRef:
    """Explicit action identity, independent of an application or callback."""

    name: str
    version: str

    def __post_init__(self):
        _name(self.name, "Action name")
        _name(self.version, "Action version")


def _action_identity(name, version):
    if type(name) is ActionRef:
        if version is not _MISSING_VERSION:
            raise ValidationError("ActionRef already specifies a version")
        return name.name, name.version
    if version is _MISSING_VERSION:
        raise ValidationError("An explicit action version is required")
    return _name(name, "Action name"), _name(version, "Action version")


class VersionUnavailable(LookupError):
    """The requested action/version has not been registered."""


class ReplayUnavailable(ValidationError):
    """The selected revision is not a recorded registered action."""


class ReplayMismatch(RuntimeError):
    """Re-execution failed or did not reproduce the recorded outputs."""


@dataclass(frozen=True)
class ReplayReport:
    revision: int
    name: str
    version: str
    result: object
    changes_checked: int
    effects_checked: int


class ActionContext:
    """Narrow synchronous action interface bound to one active transaction."""

    __slots__ = ("_view", "_tx")

    def __init__(self, view, tx):
        self._view = view
        self._tx = tx

    def _check(self):
        self._tx._check()
        if self._view._tx() is not self._tx:
            raise TransactionError("Action context is no longer active")

    @property
    def now(self):
        self._check()
        return self._tx._action_time

    @property
    def log(self):
        self._check()
        return self._view._logger

    @property
    def scheduled_for(self):
        self._check()
        return getattr(self._tx, "_scheduled_for", None)

    def get(self, definition, record_id, /):
        self._check()
        return self._view.get(definition, record_id)

    def require_record(self, definition, record_id, /):
        self._check()
        return self._view.require_record(definition, record_id)

    def require_one(self, definition, /, **fields):
        """Resolve exactly one matching staged record in this action."""
        self._check()
        row = self._view.query(definition).match(**fields).one()
        return self._view.require_record(definition, row.id)

    def all(self, definition, /):
        self._check()
        return self._view.all(definition)

    def query(self, definition, /):
        self._check()
        return self._view.query(definition)

    def select(self, definition, /, *fields):
        self._check()
        return self._view.select(definition, *fields)

    def create(self, definition, /, **fields):
        self._check()
        return self._view.create(definition, **fields)

    def update(self, instance, /, **fields):
        self._check()
        self._view.update(instance, **fields)

    def delete(self, instance, /):
        self._check()
        self._view.delete(instance)

    def effect(self, name, /, **payload):
        self._check()
        return self._view.effect(name, **payload)


def register_action(app, name, version, callback):
    name, version = _name(name, "Action name"), _name(version, "Action version")
    if not callable(callback) or iscoroutinefunction(callback):
        raise ValidationError("Actions require a synchronous callable")
    with app.timeline._lock:
        if app.timeline._active or app.timeline._scenario_active:
            raise TransactionError("Register actions outside transactions")
        key = (name, version)
        if key in app._actions:
            raise ValidationError(f"Action version already registered: {name}@{version}")
        app._actions[key] = callback
    return callback


def _lookup(view, name, version):
    name, version = _name(name, "Action name"), _name(version, "Action version")
    try:
        return view._actions[(name, version)]
    except KeyError as exc:
        raise VersionUnavailable(f"Action version unavailable: {name}@{version}") from exc


def execute_action(view, name, version, inputs, *, expected=None, scheduled=None, action_time=None):
    callback = _lookup(view, name, version)
    arguments = _clone(inputs)
    if type(arguments) is not dict:
        raise ValidationError("Action arguments must be a string-keyed map")
    if expected is not None:
        scheduled = expected.inputs.get("schedule")
    metadata = {"arguments": arguments}
    if scheduled is not None:
        metadata["schedule"] = _clone(scheduled)
    with view.transaction(action=_PREFIX + name, version=version,
                          inputs=metadata) as active:
        tx = active._tx()
        tx._scheduled_for = (None if scheduled is None else
                             _utc(datetime.fromisoformat(scheduled["due_at"])))
        # One runtime-controlled time per action; also used for commit time.
        target = view._target
        if expected is None:
            clock = target._branch._clock if hasattr(target, "_branch") else target._clock
            tx._action_time = _utc(clock() if action_time is None else action_time)
        else:
            tx._action_time = expected.recorded_at
            tx._replay_ids = {
                "record": iter(c.record_id for c in expected.changes if c.kind == "create"),
                "effect": iter(i.id for i in expected.effect_intents),
            }
        result = callback(ActionContext(view, tx), **_clone(arguments))
        if isawaitable(result):
            if iscoroutine(result):
                result.close()
            raise ValidationError("Asynchronous action results are not supported")
        tx._action_result = _clone(result)
        return _clone(tx._action_result)


def _change_view(change):
    """Internal comparison view; never return its nested references to callers."""
    record = change.record
    return {"kind": change.kind, "record_id": change.record_id,
            "record": None if record is None else
            {"id": record.id, "model": record.model, "fields": record.fields}}


def _effect_view(intent):
    return {"id": intent.id, "name": intent.name, "payload": intent.payload}


def _verification_checks(original, actual, result):
    # Managed fields and payloads are exact builtins. Compare recursively with
    # type-sensitive equality, without detaching data solely for comparison.
    return [
        ("ordered changes", _same_value(
            [_change_view(c) for c in original.changes],
            [_change_view(c) for c in actual.changes])),
        ("ordered effect intents", _same_value(
            [_effect_view(i) for i in original.effect_intents],
            [_effect_view(i) for i in actual.effect_intents])),
        ("return value", _same_value(original.inputs["result"], result)),
    ]


def replay_action(app, revision, *, inspection=False, epoch_digest=None):
    """Re-run one registered action from its parent, never apply the result."""
    return _replay_action(app, revision, inspection=inspection, epoch_digest=epoch_digest)


def _replay_action(app, revision, *, inspection=False, epoch_digest=None, original=None):
    """Internal replay; correction may supply its already detached history commit."""
    with app.timeline._lock:
        if app.timeline._active or app.timeline._scenario_active:
            raise TransactionError("Replay requires an idle live timeline")
        if type(revision) is not int or not 1 <= revision <= app.timeline.revision:
            raise HistoryUnavailable(f"Action revision {revision!r} is unavailable")
        if original is None:
            original = app.timeline._commit_at(revision)
        elif original.revision != revision or original.timeline_id != app.timeline.id:
            raise ReplayUnavailable("Preloaded commit does not match the requested timeline revision")
        allowed_inputs = ({"arguments", "result"}, {"arguments", "result", "schedule"})
        if epoch_digest is not None:
            allowed_inputs = ({"arguments", "result", "epoch_digest"},)
        if (not original.action_id.startswith(_PREFIX)
                or original.inputs.keys() not in allowed_inputs
                or (epoch_digest is not None and original.inputs["epoch_digest"] != epoch_digest)
                or type(original.inputs["arguments"]) is not dict):
            raise ReplayUnavailable("Revision is not a recorded registered action")
        name = original.action_id[len(_PREFIX):]
        _lookup(app, name, original.action_version)
        branch = app.fork(revision=original.parent_revision)
        branch._mode = "REPLAY"
        try:
            try:
                result = execute_action(
                    branch, name, original.action_version, original.inputs["arguments"],
                    expected=original,
                )
                actual = branch._target._commit_ref(1)
            except Exception as exc:
                raise ReplayMismatch(f"Revision {revision}: action execution failed") from exc
            checks = _verification_checks(original, actual, result)
            detail = {"checks": [{"name": label, "match": match} for label, match in checks],
                      "actual": {"result": result,
                                 "changes": [asdict(c) for c in actual.changes],
                                 "effects": [asdict(i) for i in actual.effect_intents]}} if inspection else None
            for label, match in checks:
                if not match:
                    error = ReplayMismatch(f"Revision {revision}: {label} differ")
                    if inspection:
                        error.inspection = detail
                    raise error
            if inspection:
                return detail
            return ReplayReport(revision, name, original.action_version, _clone(result),
                                len(original.changes), len(original.effect_intents))
        finally:
            branch.discard()
