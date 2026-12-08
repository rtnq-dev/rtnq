"""Isolated in-memory state scenarios with strict revision-checked application."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass

from .timeline import Change, EffectNotAllowed, Record, Timeline, TransactionError, ValidationError
from .storage import SQLiteStore, StorageError


class RevisionConflict(RuntimeError):
    """Live state has advanced beyond the scenario's base revision."""

    def __init__(self, base_revision, live_revision):
        self.base_revision = base_revision
        self.live_revision = live_revision
        super().__init__(
            f"Scenario based on revision {base_revision}; live revision is {live_revision}"
        )


class ScenarioClosed(RuntimeError):
    """A committed or discarded scenario cannot be reused."""


def _same_value(left, right):
    # Python considers True == 1 == 1.0, but these are distinct managed types.
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            _same_value(left[key], right[key]) for key in left
        )
    if type(left) is list:
        return len(left) == len(right) and all(
            _same_value(a, b) for a, b in zip(left, right)
        )
    return left == right


@dataclass(frozen=True)
class RecordDiff:
    record_id: str
    before: Record | None
    after: Record | None


@dataclass(frozen=True)
class ScenarioDiff:
    base_revision: int
    live_revision: int
    scenario_revision: int
    created: tuple
    updated: tuple
    deleted: tuple
    effect_intents: tuple = ()

    @property
    def stale(self):
        return self.base_revision != self.live_revision


class Scenario:
    """Private branch with its own revision history; not a Python sandbox."""

    def __init__(self, live, base, *, clock=None):
        self._live = live
        self._base_revision = base.revision
        self._base = dict(base._records)
        self._branch = Timeline(clock=clock)
        self._branch._is_scenario = True
        # A single shared lock serializes the root and its branches. No second
        # lock is taken while committing, so there is no lock-order inversion.
        self._branch._lock = live._lock
        self._branch._validate_records = live._validate_records
        self._branch._validate_state = live._validate_state
        self._branch._initial_records = dict(self._base)
        self._branch._records = dict(self._base)
        self._status = "open"

    @property
    def id(self):
        return self._branch.id

    @property
    def base_revision(self):
        return self._base_revision

    @property
    def status(self):
        with self._live._lock:
            return self._status

    def _check_open(self):
        if self._status != "open":
            raise ScenarioClosed(f"Scenario is {self._status}")

    def _check_idle(self):
        self._check_open()
        if self._branch._active or self._live._active or self._live._scenario_active:
            raise TransactionError("Finish the active transaction before closing the scenario")

    @property
    def revision(self):
        with self._live._lock:
            self._check_open()
            return self._branch.revision

    @contextmanager
    def transaction(self, *, action="manual", version="1", inputs=None):
        with self._live._lock:
            self._check_open()
            if self._live._active or self._live._scenario_active:
                raise TransactionError("Finish the active live or scenario transaction first")
            self._live._scenario_active = True
            try:
                with self._branch.transaction(action=action, version=version, inputs=inputs) as tx:
                    yield tx
            finally:
                self._live._scenario_active = False

    def at(self, *, revision=None):
        """Branch revision zero is the detached fork base, not empty state."""
        with self._live._lock:
            self._check_open()
            return self._branch.at(revision=revision)

    def _record_ref(self, record_id):
        with self._live._lock:
            self._check_open()
            return self._branch._record_ref(record_id)

    def _get_current(self, record_id):
        with self._live._lock:
            self._check_open()
            return self._branch._get_current(record_id)

    def _all_current(self, model=None):
        with self._live._lock:
            self._check_open()
            return self._branch._all_current(model)

    def _record_refs(self, model=None):
        with self._live._lock:
            self._check_open()
            return self._branch._record_refs(model)

    def _commit_ref(self, revision):
        # Internal verification only; never return this reference to callers.
        with self._live._lock:
            self._check_open()
            return self._branch._commit_ref(revision)

    def _commit_at(self, revision):
        with self._live._lock:
            self._check_open()
            return self._branch._commit_at(revision)

    def history(self, *, after=0, through=None):
        """Return detached branch-local commits in (after, through]."""
        with self._live._lock:
            self._check_open()
            return self._branch.history(after=after, through=through)

    def compare(self):
        """Net committed changes since the fork, plus current live revision."""
        with self._live._lock:
            self._check_open()
            current = self._branch._records
            created, updated, deleted = [], [], []
            for key in sorted(self._base.keys() | current.keys()):
                before, after = self._base.get(key), current.get(key)
                if before is None:
                    created.append(RecordDiff(key, None, after))
                elif after is None:
                    deleted.append(RecordDiff(key, before, None))
                elif before is not after and (before.model != after.model or not _same_value(before.fields, after.fields)):
                    updated.append(RecordDiff(key, before, after))
            return deepcopy(ScenarioDiff(
                self._base_revision, self._live.revision, self._branch.revision,
                tuple(created), tuple(updated), tuple(deleted),
                tuple(intent for commit in self._branch._commits
                      for intent in commit.effect_intents),
            ))

    def discard(self):
        with self._live._lock:
            self._check_idle()
            self._status = "discarded"

    def commit(self):
        """Apply net state changes atomically; return resulting live revision."""
        with self._live._lock:
            self._check_idle()
            diff = self.compare()
            if diff.stale:
                raise RevisionConflict(diff.base_revision, diff.live_revision)
            if diff.effect_intents:
                raise EffectNotAllowed("Cannot commit a scenario containing effect intents")
            provenance = {"scenario_id": self.id, "base_revision": self.base_revision,
                          "scenario_revision": diff.scenario_revision}
            history = self.history()
            # Only ordinary action-only branches can provide replay evidence.
            # Use the journal JSON codec, without a database, so nesting a trace
            # does not reduce the existing managed-value depth limit.
            if history and all(c.action_id.startswith("action:")
                               and c.inputs.keys() == {"arguments", "result"}
                               and type(c.inputs["arguments"]) is dict
                               and not c.effect_intents for c in history):
                try:
                    trace = [SQLiteStore._encode(c) for c in history]
                except StorageError:
                    # Preserve state-only application for non-JSON in-memory values.
                    pass
                else:
                    provenance.update(trace_version=1, action_trace=trace)
            # No user-provided callbacks run here except the root clock.
            # A branch transaction cannot be started by that clock while
            # the root transaction is active.
            with self._live.transaction(
                action="scenario.commit",
                inputs=provenance,
            ) as tx:
                for entry in diff.deleted:
                    tx.delete(entry.record_id)
                for entry in diff.created:
                    if entry.record_id in tx._records:
                        raise ValidationError("Scenario record identity collision")
                    record = deepcopy(entry.after)
                    tx._records[entry.record_id] = record
                    tx._changes.append(Change("create", entry.record_id, record))
                for entry in diff.updated:
                    record = deepcopy(entry.after)
                    tx._records[entry.record_id] = record
                    tx._changes.append(Change("update", entry.record_id, record))
            self._status = "committed"
            return self._live.revision
