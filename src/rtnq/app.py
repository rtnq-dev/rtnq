"""High-level application API over Timeline, snapshots and scenarios."""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from inspect import isawaitable, iscoroutine, iscoroutinefunction
from threading import local

from .models import Model, ModelInstance
from .validation import RuleViolation, _validate_relationships
from .lifecycle import Lifecycle
from .config import Config
from .query import Query
from .scheduler import Scheduler
from .logging import Logger
from .web import WebAdapter
from .replay import (ActionRef, _MISSING_VERSION, _action_identity,
                     register_action, execute_action, replay_action)
from .correction import CorrectionReview, prepare_correction
from .timeline import Timeline, TransactionError, ValidationError, _clone, _name


def _validate_records_for(definitions, records):
    for record in records:
        definition = definitions.get(record.model)
        if definition is not None:
            definition._validate_record(record)


class ModelView:
    """Explicit model context. References never implicitly switch timelines."""

    def __init__(self, target, definitions, *, readonly=False, actions=None):
        self._target = target
        self._definitions = dict(definitions)
        self._readonly = readonly
        self._local = local()
        self._actions = dict(actions or {})
        self._logger = None
        self._mode = "LIVE"

    def _definition(self, definition):
        if not isinstance(definition, Model):
            raise ValidationError("Expected a model definition")
        if self._definitions.get(definition.name) is not definition:
            raise ValidationError(f"Model {definition.name} is not registered in this view")
        return definition

    def _tx(self):
        return getattr(self._local, "tx", None)

    def _read_records(self, model_name):
        tx = self._tx()
        # all() uses IDs and shape checks; QueryRow copies fields itself.
        # Neither consumer returns internal post-images to application code.
        if tx is not None:
            return tx._record_refs(model_name)
        return self._target._record_refs(model_name)

    def _read(self, definition, record_id):
        self._definition(definition)
        tx = self._tx()
        if tx is not None:
            record = tx.get(record_id)
        elif self._readonly:
            record = self._target.get(record_id)
        else:
            record = self._target._get_current(record_id)
        definition._check_record(record)
        return record

    def _read_ref(self, definition, record_id):
        # Only internal consumers may read shared post-images. Bound fields
        # copy the selected value, not the surrounding record.
        self._definition(definition)
        tx = self._tx()
        record = (tx if tx is not None else self._target)._record_ref(record_id)
        definition._check_record(record)
        return record

    def _read_field(self, definition, record_id, name):
        return _clone(self._read_ref(definition, record_id).fields[name])

    def get(self, definition, record_id, /):
        self._read_ref(definition, record_id)
        return ModelInstance(definition, view=self, record_id=record_id)

    def require_record(self, definition, record_id, /):
        """Resolve a bound record or raise a business-rule error if absent."""
        self._definition(definition)
        _name(record_id, "Record ID")
        try:
            return self.get(definition, record_id)
        except KeyError:
            raise RuleViolation(f"{definition.name} not found") from None

    def all(self, definition, /):
        self._definition(definition)
        records = self._read_records(definition.name)
        for record in records:
            definition._check_record(record)
        return tuple(ModelInstance(definition, view=self, record_id=r.id)
                     for r in records)

    def query(self, definition, /):
        """Capture detached records from the selected view or staged transaction."""
        self._definition(definition)
        return Query(definition, self._read_records(definition.name))

    def select(self, definition, /, *fields):
        """Capture selected stored values (or id) as detached row tuples."""
        self._definition(definition)
        if (not fields or any(type(name) is not str for name in fields)
                or len(set(fields)) != len(fields)
                or any(name != "id" and name not in definition._defaults for name in fields)):
            raise ValidationError("Select distinct stored fields or id")
        records = self._read_records(definition.name)
        output = []
        for record in records:
            definition._check_record(record)
            values = []
            for name in fields:
                value = record.id if name == "id" else record.fields[name]
                # Runtime-owned post-images contain validated exact builtins.
                # Immutable scalars need no copy; containers never escape.
                values.append(_clone(value) if type(value) in (list, dict) else value)
            output.append(tuple(values))
        return tuple(output)

    @contextmanager
    def transaction(self, *, action="manual", version="1", inputs=None):
        if self._readonly:
            raise TransactionError("Historical model views are read-only")
        if self._tx() is not None:
            raise TransactionError("Nested application transactions are not supported")
        target = self._target
        lock = target._live._lock if hasattr(target, "_live") else target._lock
        with lock:
            scope = (self._logger.operation(mode=self._mode, target=target,
                                            action=action, version=version)
                     if self._logger is not None else nullcontext())
            with scope, target.transaction(action=action, version=version, inputs=inputs) as tx:
                self._local.tx = tx
                try:
                    yield self
                finally:
                    self._local.tx = None

    def _write(self, action, operation):
        if self._readonly:
            raise TransactionError("Historical model views are read-only")
        tx = self._tx()
        if tx is not None:
            return operation(tx)
        with self.transaction(action=action):
            return operation(self._tx())

    def create(self, definition, /, **fields):
        self._definition(definition)
        values = definition._values(fields)
        record_id = self._write("model.create", lambda tx: tx.create(definition.name, **values))
        return ModelInstance(definition, view=self, record_id=record_id)

    def _update(self, definition, record_id, fields):
        self._definition(definition)
        definition._check_fields(fields)

        def update(tx):
            definition._check_record(tx._record_ref(record_id))
            tx.update(record_id, **fields)

        self._write("model.update", update)

    def update(self, instance, /, **fields):
        """Set multiple stored fields together in the selected view."""
        if not isinstance(instance, ModelInstance) or instance._view is not self:
            raise ValidationError("Update requires a record reference belonging to this view")
        if not fields:
            raise ValidationError("Update requires at least one field")
        self._update(instance._definition, instance.id, fields)

    def delete(self, instance, /):
        if not isinstance(instance, ModelInstance) or instance._view is not self:
            raise ValidationError("Delete requires a record reference belonging to this view")
        definition, record_id = instance._definition, instance.id
        self._definition(definition)

        def delete(tx):
            definition._check_record(tx._record_ref(record_id))
            tx.delete(record_id)

        self._write("model.delete", delete)

    def run(self, name, version=_MISSING_VERSION, /, **inputs):
        name, version = _action_identity(name, version)
        return execute_action(self, name, version, inputs)

    def effect(self, name, /, **payload):
        tx = self._tx()
        if tx is None:
            raise TransactionError("Effect intents require an explicit application transaction")
        return tx.effect(name, **payload)


@dataclass(frozen=True)
class SimulationPreview:
    """Detached result, read-only state view and net scenario changes."""

    result: object
    state: ModelView
    diff: object


class App(ModelView):
    """Owns registered models and a live timeline."""

    def __init__(self, name, /, *, database=None, clock=None, database_mode="open_or_create"):
        self._name = _name(name, "Application name")
        super().__init__(Timeline(database=database, clock=clock, database_mode=database_mode), {})
        self._correction_policies = []
        self._correction_policy_ids = []
        self._lifecycle = Lifecycle(self)
        self._config = Config(guard=self._config_guard)
        self.timeline._validate_records = self._validate_records
        self.timeline._validate_state = self._validate_state
        self._scheduler = Scheduler(self)
        self._logger = Logger(self.timeline.id)
        self._web = WebAdapter(self)

    @property
    def name(self):
        return self._name

    @property
    def timeline(self):
        return self._target

    @property
    def log(self):
        return self._logger

    @property
    def web(self):
        return self._web

    def route(self, method, path, /):
        return self.web.route(method, path)

    def get(self, definition, record_id=None, /):
        # Preserve the existing model lookup API and add a route decorator.
        if type(definition) is str and record_id is None:
            return self.web.route("GET", definition)
        return super().get(definition, record_id)

    def post(self, path, /):
        return self.web.route("POST", path)

    def serve(self, *, port=8000):
        return self.web.serve(port=port)

    def studio(self, *, port=8765, enable_replay=False, enable_scenarios=False, enable_corrections=False, enable_scheduler=False, allow_apply=False):
        """Inspect this App locally; optionally enable isolated replay of trusted actions."""
        from .studio import Studio
        return Studio(self, enable_replay=enable_replay, enable_scenarios=enable_scenarios,
                      enable_corrections=enable_corrections, enable_scheduler=enable_scheduler,
                      allow_apply=allow_apply).serve(port=port)

    @property
    def config(self):
        return self._config

    @contextmanager
    def _config_guard(self):
        with self.timeline._lock:
            if (self.timeline._active or self.timeline._scenario_active
                    or self.lifecycle_state != "idle"):
                raise TransactionError("Load configuration outside sessions and transactions")
            yield

    @property
    def lifecycle_state(self):
        return self._lifecycle.state

    def on_start(self, callback, /):
        return self._lifecycle.add_hook("start", callback)

    def on_stop(self, callback, /):
        return self._lifecycle.add_hook("stop", callback)

    def resource(self, name, /):
        """Register a synchronous context-manager factory as a decorator."""
        return lambda factory: self._lifecycle.add_resource(name, factory)

    def get_resource(self, name, /):
        return self._lifecycle.get_resource(name)

    def session(self):
        """Manage a synchronous application session without changing action semantics."""
        return self._lifecycle.session()

    def launch(self, callback, /):
        """Run a synchronous entry point inside a managed application session."""
        return self._lifecycle.launch(callback)

    def _validate_records(self, records):
        _validate_records_for(self._definitions, records)

    def _validate_state(self, records):
        _validate_relationships(self._definitions, records)

    def register(self, definition, /, *, history=True):
        if not isinstance(definition, Model):
            raise ValidationError("Expected a model definition")
        if history is not True:
            raise ValidationError("Registered models are tracked; use Model(...) for standalone untracked values")
        with self.timeline._lock:
            if self.timeline._active or self.timeline._scenario_active:
                raise TransactionError("Register models outside transactions")
            existing = self._definitions.get(definition.name)
            if existing is not None and existing is not definition:
                raise ValidationError(f"Duplicate model name: {definition.name}")
            definition._seal()
            candidate = {**self._definitions, definition.name: definition}
            for rule in definition._field_rules.values():
                if rule.references is not None and rule.references not in candidate:
                    raise ValidationError(
                        f"Register referenced model {rule.references} before {definition.name}"
                    )
            self.timeline._active = True
            try:
                for record in self.timeline.at().all(definition.name):
                    definition._validate_record(record)
                _validate_relationships(candidate, self.timeline._records)
            finally:
                self.timeline._active = False
            self._definitions[definition.name] = definition
        return definition

    def register_models(self, /, *definitions):
        """Register a complete ordered set of tracked models atomically."""
        with self.timeline._lock:
            if self.timeline._active or self.timeline._scenario_active:
                raise TransactionError("Register models outside transactions")
            if not definitions:
                raise ValidationError("Expected at least one model definition")
            candidate = dict(self._definitions)
            names = set()
            for definition in definitions:
                if not isinstance(definition, Model):
                    raise ValidationError("Expected a model definition")
                name = definition.name
                if name in names or (name in candidate and candidate[name] is not definition):
                    raise ValidationError(f"Duplicate model name: {name}")
                names.add(name)
                candidate[name] = definition
            for definition in definitions:
                for rule in definition._field_rules.values():
                    if rule.references is not None and rule.references not in candidate:
                        raise ValidationError(
                            f"Register referenced model {rule.references} with or before {definition.name}"
                        )

            # Freeze definitions during callbacks, just as single registration
            # does. Restore previously unsealed definitions on failure.
            # Validators are trusted and must not configure other applications.
            unsealed = tuple(d for d in definitions if not d._sealed)
            self.timeline._active = True
            try:
                for definition in definitions:
                    definition._seal()
                for record in self.timeline.at().all():
                    if record.model in names:
                        candidate[record.model]._validate_record(record)
                _validate_relationships(candidate, self.timeline._records)
            except BaseException:
                for definition in unsealed:
                    object.__setattr__(definition, "_sealed", False)
                raise
            finally:
                self.timeline._active = False
            self._definitions = candidate
        return definitions

    def at(self, *, revision=None, recorded_at=None):
        with self.timeline._lock:
            return ModelView(self.timeline.at(revision=revision, recorded_at=recorded_at),
                             self._definitions, readonly=True)

    def fork(self, *, revision=None, clock=None):
        with self.timeline._lock:
            branch = AppScenario(self.timeline.fork(revision=revision, clock=clock),
                                 self._definitions, actions=self._actions)
            branch._logger = self._logger
            branch._mode = "SIMULATE"
            return branch

    @contextmanager
    def scenario(self, *, revision=None, clock=None):
        """Scope a scenario; discard it on exit unless explicitly closed."""
        branch = self.fork(revision=revision, clock=clock)
        try:
            yield branch
        finally:
            with self.timeline._lock:
                if branch.status == "open":
                    branch.discard()

    def simulate(self, name, version=_MISSING_VERSION, /, **inputs):
        """Preview one registered action at the live head; never apply it."""
        with self.scenario() as branch:
            result = branch.run(name, version, **inputs)
            return SimulationPreview(result, branch.at(), branch.compare())

    def register_action(self, name, version, callback, /):
        return register_action(self, name, version, callback)

    def action(self, name, version, /):
        return lambda callback: self.register_action(name, version, callback)

    def action_ref(self, name, version, /):
        """Register a callback and expose only its explicit versioned identity."""
        ref = ActionRef(name, version)

        def decorate(callback):
            self.register_action(ref.name, ref.version, callback)
            return ref

        return decorate

    def replay(self, *, revision):
        with self.timeline._lock, self.log.operation(
            mode="REPLAY", target=self.timeline, action="replay.verify", kind="verification",
        ):
            return replay_action(self, revision)

    def correction_policy(self, callback, /):
        """Register a legacy unversioned synchronous correction policy."""
        return self._register_correction_policy(callback, None)

    def versioned_correction_policy(self, name, version, /):
        """Register a policy with an explicit identity, preserving review order."""
        identity = (_name(name, "Policy name"), _name(version, "Policy version"))
        return lambda callback: self._register_correction_policy(callback, identity)

    def _register_correction_policy(self, callback, identity):
        if not callable(callback) or iscoroutinefunction(callback):
            raise ValidationError("Correction policies must be synchronous callables")
        with self.timeline._lock:
            if self.timeline._active or self.timeline._scenario_active:
                raise TransactionError("Register correction policies outside transactions and reviews")
            if identity is not None and identity in self._correction_policy_ids:
                raise ValidationError("Correction policy version already registered")
            self._correction_policies.append(callback)
            self._correction_policy_ids.append(identity)
        return callback

    def _declared_policy_ids(self):
        if (len(self._correction_policy_ids) != len(self._correction_policies)
                or any(identity is None for identity in self._correction_policy_ids)):
            raise ValidationError("All correction policies require explicit versions")
        return tuple(self._correction_policy_ids)

    def _review_correction(self, plan, phase):
        if not self._correction_policies:
            return
        live = self.timeline
        with live._lock:
            if live._active or live._scenario_active:
                raise TransactionError("Correction review requires an idle timeline")
            live._active = True
            try:
                for callback in self._correction_policies:
                    result = callback(CorrectionReview(plan, phase))
                    if isawaitable(result):
                        if iscoroutine(result):
                            result.close()
                        raise ValidationError("Asynchronous correction policies are unsupported")
                    if result is not None:
                        raise ValidationError("Correction policies must return None; use require()")
            finally:
                live._active = False

    def correct(self, *, revision, model, record_id, changes, reason, actor):
        with self.timeline._lock, self.log.operation(
            mode="CORRECT", target=self.timeline, action="correction.preview", kind="preview",
        ):
            return prepare_correction(self, revision, model, record_id, changes, reason, actor)

    def schedule(self, name, /, *, version=_MISSING_VERSION, at, every=None, inputs=None):
        name, version = _action_identity(name, version)
        return self._scheduler.add(name, version, at, every, inputs)

    def schedules(self):
        return self._scheduler.list()

    def cancel_schedule(self, schedule_id, /):
        self._scheduler.cancel(schedule_id)

    def run_due(self, *, limit=100):
        return self._scheduler.run_due(limit=limit)

    def simulate_schedule(self, *, until, limit=100):
        return self._scheduler.simulate(until, limit=limit)

    def register_effect(self, name, handler):
        self.timeline.register_effect(name, handler)

    def dispatch(self, effect_id):
        return self.timeline.dispatch(effect_id)

    def register_async_effect(self, name, handler):
        self.timeline.register_async_effect(name, handler)

    async def dispatch_async(self, effect_id):
        return await self.timeline.dispatch_async(effect_id)


class AppScenario(ModelView):
    """Model references bound to a scenario; use get() to bind an existing ID."""

    def __init__(self, target, definitions, *, readonly=False, actions=None):
        super().__init__(target, definitions, readonly=readonly, actions=actions)
        # The branch owns the same definition set for reads and validation.
        # Applying its state still runs the current live Timeline validators.
        # Low-level Timeline.fork() keeps its existing callback contract.
        pinned = dict(self._definitions)
        target._branch._validate_records = lambda records: _validate_records_for(pinned, records)
        target._branch._validate_state = lambda records: _validate_relationships(pinned, records)

    @property
    def status(self):
        return self._target.status

    @property
    def id(self):
        return self._target.id

    def compare(self):
        return self._target.compare()

    def commit(self):
        live = self._target._live
        with live._lock:
            scope = (self._logger.operation(mode="SIMULATE", target=live,
                                            action="scenario.commit", kind="application")
                     if self._logger is not None else nullcontext())
            with scope:
                return self._target.commit()

    def discard(self):
        self._target.discard()

    def at(self, *, revision=None):
        return ModelView(self._target.at(revision=revision), self._definitions, readonly=True)
