"""Synchronous memory or SQLite timeline; recorded-state replay."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from inspect import isawaitable, iscoroutine, iscoroutinefunction
from threading import RLock, get_ident
from uuid import uuid4

from .effects import EffectDispatchError, EffectIntent, EffectStatus
from .storage import SQLiteStore, StorageError


class ValidationError(ValueError):
    """Invalid managed operation or argument."""


class EffectNotAllowed(ValidationError):
    """An effect operation is not allowed in this execution context."""


class UnsupportedValue(ValidationError):
    """Value cannot be represented by the first storage format."""


class HistoryUnavailable(LookupError):
    """Requested committed revision does not exist."""


class TransactionError(RuntimeError):
    """Transaction is nested, closed or used from the wrong thread."""


def _clone(value, ancestors=None, depth=0):
    """Validate exact builtins and copy; reject cycles and deep input."""
    if depth > 100:
        raise UnsupportedValue("Managed values may nest at most 100 levels")
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return value
    if kind is float:
        if not isfinite(value):
            raise UnsupportedValue("Managed floats must be finite")
        return value
    if kind not in (list, dict):
        raise UnsupportedValue(f"Unsupported managed value: {kind.__name__}")
    if ancestors is None:
        ancestors = set()
    identity = id(value)
    if identity in ancestors:
        raise UnsupportedValue("Cyclic managed values are not supported")
    ancestors.add(identity)
    try:
        if kind is list:
            return [_clone(v, ancestors, depth + 1) for v in value]
        if any(type(k) is not str for k in value):
            raise UnsupportedValue("Managed map keys must be strings")
        return {k: _clone(v, ancestors, depth + 1) for k, v in value.items()}
    finally:
        ancestors.remove(identity)


def _name(value, label):
    if type(value) is not str or not value.strip():
        raise ValidationError(f"{label} must be a nonempty string")
    return value


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValidationError("Time must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Record:
    id: str
    model: str
    fields: dict


def _copy_record(record):
    """Detach scalar-only runtime records; retain generic deepcopy otherwise."""
    if (type(record) is Record and type(record.id) is str
            and type(record.model) is str and type(record.fields) is dict
            and all(type(key) is str and
                    (value is None or type(value) in (bool, int, float, str))
                    for key, value in record.fields.items())):
        return Record(record.id, record.model, record.fields.copy())
    return deepcopy(record)


@dataclass(frozen=True)
class Change:
    kind: str
    record_id: str
    record: Record | None


@dataclass(frozen=True)
class Commit:
    commit_id: str
    timeline_id: str
    revision: int
    parent_revision: int
    recorded_at: datetime
    effective_at: datetime
    action_id: str
    action_version: str
    schema_version: int
    inputs: dict
    changes: tuple
    effect_intents: tuple = ()


class Snapshot:
    """A detached committed state at a particular revision."""

    def __init__(self, revision, records):
        self._revision = revision
        self._records = deepcopy(records)

    @classmethod
    def _from_records(cls, revision, records):
        # Only runtime-owned post-images may be shared. Public construction
        # still deep-copies arbitrary caller-owned records.
        snapshot = cls.__new__(cls)
        snapshot._revision = revision
        snapshot._records = dict(records)
        return snapshot

    def _record_refs(self, model=None):
        return tuple(record for record in self._records.values()
                     if model is None or record.model == model)

    @property
    def revision(self):
        return self._revision

    def _record_ref(self, record_id):
        # Runtime-owned post-images are never mutated in place.
        return self._records[record_id]

    def get(self, record_id):
        return deepcopy(self._records[record_id])

    def all(self, model=None):
        return tuple(
            deepcopy(record)
            for record in self._records.values()
            if model is None or record.model == model
        )


class _Transaction:
    def __init__(self, records):
        # Copy only the mapping. Create/update replace record post-images;
        # incoming values and public reads are copied, never mutated in place.
        self._records = dict(records)
        self._changes = []
        self._effect_intents = []
        self._force_commit = False
        self._action_time = None
        self._action_result = None
        self._replay_ids = None
        self._owner = get_ident()
        self._active = True

    def _check(self):
        if not self._active or get_ident() != self._owner:
            raise TransactionError("Use the transaction only in its active owning context")

    def _record_ref(self, record_id):
        self._check()
        return self._records[record_id]

    def get(self, record_id):
        self._check()
        return _copy_record(self._records[record_id])

    def all(self, model=None):
        """Detached records from the staged state."""
        self._check()
        return tuple(_copy_record(record) for record in self._records.values()
                     if model is None or record.model == model)

    def _record_refs(self, model=None):
        self._check()
        return tuple(record for record in self._records.values()
                     if model is None or record.model == model)

    def create(self, model, /, **fields):
        self._check()
        model = _name(model, "Model")
        values = _clone(fields)
        record_id = self._allocate_id("record")
        while record_id in self._records:
            if self._replay_ids is not None:
                raise ValidationError("Replayed record identity already exists")
            record_id = self._allocate_id("record")
        record = Record(record_id, model, values)
        self._records[record_id] = record
        self._changes.append(Change("create", record_id, record))
        return record_id

    def update(self, record_id, /, **fields):
        self._check()
        old = self._records[record_id]
        if not fields:
            return
        values = {**old.fields, **_clone(fields)}
        record = Record(record_id, old.model, values)
        self._records[record_id] = record
        self._changes.append(Change("update", record_id, record))

    def _allocate_id(self, kind):
        if self._replay_ids is None:
            return str(uuid4())
        try:
            return next(self._replay_ids[kind])
        except StopIteration as exc:
            raise ValidationError(f"Replay generated an unexpected {kind} identity") from exc

    def effect(self, name, /, **payload):
        """Stage an intent; never call a handler inside a transaction."""
        self._check()
        name = _name(name, "Effect name")
        values = _clone(payload)
        intent = EffectIntent(self._allocate_id("effect"), name, values)
        self._effect_intents.append(intent)
        return intent.id

    def delete(self, record_id):
        self._check()
        del self._records[record_id]
        self._changes.append(Change("delete", record_id, None))


class Timeline:
    """Committed state, revisions and recorded-time queries."""

    def __init__(self, *, clock=None, database=None, database_mode="open_or_create"):
        if type(database_mode) is not str or database_mode not in ("open_or_create", "existing"):
            raise ValidationError("Unknown database mode")
        if database is None and database_mode == "existing":
            raise ValidationError("Existing mode requires a database path")
        self._id = str(uuid4())
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        if not callable(self._clock):
            raise ValidationError("Clock must be callable")
        self._lock = RLock()
        self._active = False
        self._scenario_active = False
        self._initial_records = {}
        self._records = {}
        self._commits = []
        self._historical_projection = None
        self._historical_checkpoints = {}
        self._effect_handlers = {}
        self._async_effect_handlers = {}
        self._effect_status = {}
        self._is_scenario = False
        self._validate_records = None
        self._validate_state = None
        self._storage = None
        if database is not None:
            self._storage = SQLiteStore(database, self._id, existing=database_mode == "existing")
            self._id = self._storage.timeline_id
            self._commits, self._records = self._storage.load()

    @property
    def id(self):
        return self._id

    @property
    def revision(self):
        with self._lock:
            return len(self._commits)

    @contextmanager
    def transaction(self, *, action="manual", version="1", inputs=None):
        """Stage writes; publish only on successful context exit."""
        with self._lock:
            if self._active or self._scenario_active:
                raise TransactionError("Nested or cross-scenario transactions are not supported")
            action = _name(action, "Action")
            version = _name(version, "Action version")
            metadata = _clone({} if inputs is None else inputs)
            if type(metadata) is not dict:
                raise ValidationError("Action inputs must be a string-keyed map")
            if self._storage is not None:
                self._storage.check_head(len(self._commits))
            tx = _Transaction(self._records)
            self._active = True
            try:
                yield tx
                # Close the public transaction handle before invoking validation or clock callbacks.
                tx._active = False
                if self._validate_records is not None and tx._changes:
                    changed = {change.record_id for change in tx._changes}
                    self._validate_records(tuple(_copy_record(tx._records[key])
                        for key in sorted(changed) if key in tx._records))
                if self._validate_state is not None and tx._changes:
                    self._validate_state(tx._records)
                if tx._changes or tx._effect_intents or tx._action_time is not None or tx._force_commit:
                    stamp = tx._action_time if tx._action_time is not None else _utc(self._clock())
                    if tx._action_time is not None:
                        metadata = {**metadata, "result": _clone(tx._action_result)}
                    if self._commits and stamp < self._commits[-1].recorded_at:
                        raise ValidationError("Recorded clock moved backwards")
                    parent = len(self._commits)
                    commit = Commit(
                        commit_id=str(uuid4()),
                        timeline_id=self._id,
                        revision=parent + 1,
                        parent_revision=parent,
                        recorded_at=stamp,
                        effective_at=stamp,
                        action_id=action,
                        action_version=version,
                        schema_version=1,
                        inputs=metadata,
                        changes=tuple(tx._changes),
                        effect_intents=tuple(tx._effect_intents),
                    )
                    if self._storage is not None:
                        self._storage.append(commit)
                    self._commits.append(commit)
                    self._records = tx._records
                elif self._storage is not None:
                    self._storage.check_head(len(self._commits))
            finally:
                tx._active = False
                self._active = False

    def _record_ref(self, record_id):
        with self._lock:
            return self._records[record_id]

    def _get_current(self, record_id):
        """Read a detached committed record without copying the projection."""
        with self._lock:
            return _copy_record(self._records[record_id])

    def _all_current(self, model=None):
        """Capture matching committed records at one lock-protected instant."""
        with self._lock:
            return tuple(_copy_record(record) for record in self._records.values()
                         if model is None or record.model == model)

    def _record_refs(self, model=None):
        # Internal consumers only: capture post-images under lock, then read
        # without exposing their mutable field dictionaries to callers.
        with self._lock:
            return tuple(record for record in self._records.values()
                         if model is None or record.model == model)

    def _commit_ref(self, revision):
        """Internal read-only access to a runtime-owned committed post-image."""
        with self._lock:
            if type(revision) is not int or not 1 <= revision <= len(self._commits):
                raise HistoryUnavailable(f"Revision {revision!r} is unavailable")
            return self._commits[revision - 1]

    def _commit_at(self, revision):
        with self._lock:
            if type(revision) is not int or not 1 <= revision <= len(self._commits):
                raise HistoryUnavailable(f"Revision {revision!r} is unavailable")
            return deepcopy(self._commits[revision - 1])

    def history(self, *, after=0, through=None):
        """Return detached commits in the interval (after, through]."""
        with self._lock:
            head = len(self._commits)
            if through is None:
                through = head
            if (type(after) is not int or type(through) is not int
                    or not 0 <= after <= through <= head):
                raise HistoryUnavailable("History interval is unavailable")
            return tuple(deepcopy(self._commits[after:through]))

    def at(self, *, revision=None, recorded_at=None):
        """Reconstruct committed state without re-running application code."""
        with self._lock:
            if revision is not None and recorded_at is not None:
                raise ValidationError("Choose revision or recorded_at, not both")
            head = len(self._commits)
            if recorded_at is not None:
                stamp = _utc(recorded_at)
                revision = 0
                for commit in self._commits:
                    if commit.recorded_at > stamp:
                        break
                    revision = commit.revision
            elif revision is None:
                revision = head
            if type(revision) is not int or not 0 <= revision <= head:
                raise HistoryUnavailable(f"Revision {revision!r} is unavailable")
            if revision == head:
                return Snapshot._from_records(revision, self._records)
            return Snapshot._from_records(revision, self._historical_records(revision))

    def _historical_records(self, revision):
        """Reconstruct under the lock from bounded, append-only checkpoints."""
        # Small histories do not need cache bookkeeping.
        if len(self._commits) < 64:
            records = dict(self._initial_records)
            for commit in self._commits[:revision]:
                for change in commit.changes:
                    if change.kind == "delete":
                        del records[change.record_id]
                    else:
                        records[change.record_id] = change.record
            return records

        cached = self._historical_projection
        start = 0
        previous = self._initial_records
        if cached is not None and cached[0] <= revision:
            start, previous = cached
        checkpoints = self._historical_checkpoints
        if start != revision:
            best = max((point for point in checkpoints if start < point <= revision),
                       default=start)
            if best != start:
                start, previous = best, checkpoints[best]
        if start == revision:
            return previous

        records = dict(previous)
        # Scale the spacing for longer histories; retain at most 16 maps and
        # 4096 map entries in total, separately from the recent projection.
        stride = max(64, (len(self._commits) + 15) // 16)
        while start < revision:
            boundary = min(revision, (start // stride + 1) * stride)
            for commit in self._commits[start:boundary]:
                for change in commit.changes:
                    if change.kind == "delete":
                        del records[change.record_id]
                    else:
                        records[change.record_id] = change.record
            start = boundary
            if start % stride == 0 and start not in checkpoints and len(records) <= 4096:
                # Evict oldest insertion(s) to bound memory as the journal grows.
                while checkpoints and (len(checkpoints) >= 16 or
                        sum(len(value) for value in checkpoints.values()) + len(records) > 4096):
                    del checkpoints[next(iter(checkpoints))]
                checkpoints[start] = dict(records)
        self._historical_projection = (revision, records) if len(records) <= 4096 else None
        return records

    def fork(self, *, revision=None, clock=None):
        """Create an isolated state-only scenario at a committed revision."""
        from .scenario import Scenario

        with self._lock:
            if self._active or self._scenario_active:
                raise TransactionError("Finish the active transaction before forking")
            return Scenario(self, self.at(revision=revision), clock=clock)

    def effects(self):
        """Detached committed live intents and their current dispatch status."""
        with self._lock:
            if self._is_scenario:
                raise EffectNotAllowed("Use scenario.compare() to inspect simulated intents")
            statuses = self._storage.statuses() if self._storage is not None else self._effect_status
            if self._storage is not None and any(
                intent.id not in statuses for commit in self._commits for intent in commit.effect_intents
            ):
                raise StorageError("Missing persisted effect status")
            return tuple(
                EffectStatus(deepcopy(intent), commit.revision,
                             statuses.get(intent.id, "pending"))
                for commit in self._commits for intent in commit.effect_intents
            )

    def _check_effect_context(self):
        if self._is_scenario or self._scenario_active or self._active:
            raise EffectNotAllowed("Effect dispatch/configuration requires an idle live timeline")

    def register_effect(self, name, handler):
        """Register one trusted synchronous live handler."""
        self._register_effect(name, handler, asynchronous=False)

    def register_async_effect(self, name, handler):
        """Register a trusted coroutine function for explicit async dispatch."""
        self._register_effect(name, handler, asynchronous=True)

    def _register_effect(self, name, handler, *, asynchronous):
        with self._lock:
            self._check_effect_context()
            name = _name(name, "Effect name")
            if not callable(handler) or iscoroutinefunction(handler) != asynchronous:
                kind = "coroutine function" if asynchronous else "synchronous callable"
                raise ValidationError(f"Effect handler must be a {kind}")
            if name in self._effect_handlers or name in self._async_effect_handlers:
                raise ValidationError(f"Effect handler already registered: {name}")
            registry = self._async_effect_handlers if asynchronous else self._effect_handlers
            registry[name] = handler

    def _claim_effect(self, effect_id, *, asynchronous):
        """Resolve and claim before any handler execution or await."""
        with self._lock:
            self._check_effect_context()
            item = next((item for item in self.effects() if item.intent.id == effect_id), None)
            if item is None:
                raise EffectDispatchError("Unknown committed live effect")
            if item.status != "pending":
                raise EffectDispatchError(f"Effect is {item.status}; dispatch not permitted")
            registry = self._async_effect_handlers if asynchronous else self._effect_handlers
            other = self._effect_handlers if asynchronous else self._async_effect_handlers
            handler = registry.get(item.intent.name)
            if handler is None:
                if item.intent.name in other:
                    method = "dispatch" if asynchronous else "dispatch_async"
                    raise EffectDispatchError(f"Use {method} for effect: {item.intent.name}")
                raise EffectDispatchError(f"No handler for effect: {item.intent.name}")
            self._transition_effect(effect_id, "pending", "running", claim=True)
            return item, handler

    def _finish_effect(self, item, status):
        # Do not re-check the head or active context: a claimed external
        # operation may finish after unrelated state commits.
        with self._lock:
            self._transition_effect(item.intent.id, "running", status)
        return EffectStatus(item.intent, item.revision, status)

    def dispatch(self, effect_id):
        """Explicit synchronous attempt outside the state transaction."""
        item, handler = self._claim_effect(effect_id, asynchronous=False)
        try:
            result = handler(deepcopy(item.intent))
            if isawaitable(result):
                if iscoroutine(result):
                    result.close()
                raise EffectDispatchError("Asynchronous effect handlers are not supported by dispatch")
        except BaseException:
            self._finish_effect(item, "uncertain")
            raise
        return self._finish_effect(item, "succeeded")

    async def dispatch_async(self, effect_id):
        """Explicit native async attempt, with no temporal lock across await.

        Cancellation after claim is an uncertain remote outcome. No automatic
        retry, timeout, task creation, thread offload or receipt action.
        """
        item, handler = self._claim_effect(effect_id, asynchronous=True)
        try:
            result = await handler(deepcopy(item.intent))
            # Handler return values are deliberately not recorded. Reject a
            # nested awaitable rather than accidentally acknowledge unrun work.
            if isawaitable(result):
                if iscoroutine(result):
                    result.close()
                raise EffectDispatchError("Async handler returned an unexecuted awaitable")
        except BaseException as primary:
            try:
                self._finish_effect(item, "uncertain")
            except BaseException as completion:
                raise BaseExceptionGroup(
                    "Async effect handler and uncertainty persistence failed",
                    [primary, completion],
                ) from None
            raise
        return self._finish_effect(item, "succeeded")

    def _transition_effect(self, effect_id, previous, target, *, claim=False):
        if self._storage is None:
            if self._effect_status.get(effect_id, "pending") != previous:
                raise EffectDispatchError("Effect status changed")
            self._effect_status[effect_id] = target
        elif not self._storage.transition(
            effect_id, previous, target,
            expected_revision=len(self._commits) if claim else None,
        ):
            raise EffectDispatchError("Persisted effect status changed")
