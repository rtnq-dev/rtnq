"""M05a: internal, detached epoch-aware inspection and execution.

A restricted internal action writer is provided below; no full format-2 App is constructed. Persisted manifests identify supplied
trusted code, not executable code loaded from the database. Legacy replay is
explicitly unverified as to provenance even when its outputs match.
"""
from bisect import bisect_right
from contextlib import contextmanager, closing
from copy import deepcopy
from uuid import uuid4
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from pathlib import Path
from inspect import isawaitable, iscoroutine
import sqlite3
from types import MappingProxyType, SimpleNamespace

from .app import App, AppScenario, ModelView
from .correction import (CorrectionUnavailable, CorrectionClosed, CorrectionReport, CorrectionReview,
                         CorrectionStep, _diff, _execute_step)
from .replay import ActionRef, ReplayMismatch, ReplayUnavailable, replay_action, _MISSING_VERSION, _action_identity, _lookup
from .schema import SchemaManifest, SchemaMismatch, SchemaUnavailable, _canonical
from .storage import StorageError, StorageConflict, SQLiteStore, _APP_ID
from .timeline import (Timeline, TransactionError, ValidationError, EffectNotAllowed,
                       Change, Commit, Snapshot, _clone, _name, _utc)
from ._storage_evolution import _inspect_epochs, _check_shapes, _FORMAT
from .validation import _validate_relationships
from .scenario import RevisionConflict


@dataclass(frozen=True, slots=True)
class _Binding:
    manifest: SchemaManifest
    definitions: object
    actions: object
    policies: tuple


def _capture_binding(manifest, app):
    if type(manifest) is not SchemaManifest or not isinstance(app, App):
        raise ValidationError("Expected a manifest and a configured in-memory App")
    with app.timeline._lock:
        if (app.timeline._storage is not None or app.timeline.revision != 0
                or app.timeline._active or app.timeline._scenario_active
                or app.lifecycle_state != "idle"):
            raise TransactionError("Epoch binding requires an empty idle in-memory App")
        candidate = SchemaManifest(
            *app._definitions.values(), build_id=manifest.descriptor["build_id"],
            actions=[ActionRef(name, version) for name, version in app._actions],
            policies=app._declared_policy_ids(),
        )
        manifest.require_match(candidate)
        return _Binding(manifest, MappingProxyType(dict(app._definitions)),
                        MappingProxyType(dict(app._actions)),
                        tuple(app._correction_policies))


class _DetachedScenario(AppScenario):
    def commit(self):
        raise TransactionError("Epoch inspection scenarios cannot publish state")


class _EpochExecution:
    """Capture a validated format-2 journal and explicitly supplied code bindings."""

    def __init__(self, path, bindings=()):
        commits, head, epochs = _inspect_epochs(path)
        self._epochs = epochs
        self._starts = tuple(start for start, _, _ in epochs)
        self._bindings = {}
        recorded = {digest: descriptor for _, digest, descriptor in epochs}
        for manifest, app in bindings:
            binding = _capture_binding(manifest, app)
            if manifest.digest not in recorded:
                raise SchemaMismatch("Supplied manifest is not recorded in this timeline")
            if manifest.canonical_bytes() != _canonical(recorded[manifest.digest]):
                raise SchemaMismatch("Supplied manifest differs from recorded descriptor")
            if manifest.digest in self._bindings:
                raise ValidationError("Duplicate epoch binding")
            self._bindings[manifest.digest] = binding

        # A private memory-only root is used for existing snapshot, branch and
        # replay machinery. No SQLite store/handlers are installed on it.
        root = Timeline()
        root._id = commits[-1].timeline_id
        root._commits = list(commits)
        root._records = {record.id: record for record in head.all()}
        self._root = root
        self._enrollment = next(c.revision for c in commits if c.action_id == "schema.enroll")

    @property
    def revision(self):
        return self._root.revision

    def raw_at(self, *, revision=None, recorded_at=None):
        return self._root.at(revision=revision, recorded_at=recorded_at)

    def _epoch(self, revision):
        return self._epochs[bisect_right(self._starts, revision) - 1]

    def _binding(self, revision):
        start, digest, descriptor = self._epoch(revision)
        try:
            return self._bindings[digest]
        except KeyError as exc:
            raise SchemaUnavailable(
                f"Executable schema binding unavailable at revision {revision} (epoch {start})"
            ) from exc

    def at(self, *, revision=None, recorded_at=None):
        snapshot = self.raw_at(revision=revision, recorded_at=recorded_at)
        binding = self._binding(snapshot.revision)
        _check_shapes(snapshot._records, binding.manifest.descriptor)
        return ModelView(snapshot, binding.definitions, readonly=True)

    def fork(self, *, revision=None, clock=None):
        snapshot = self.raw_at(revision=revision)
        binding = self._binding(snapshot.revision)
        _check_shapes(snapshot._records, binding.manifest.descriptor)
        branch = _DetachedScenario(
            self._root.fork(revision=snapshot.revision, clock=clock),
            binding.definitions, actions=binding.actions,
        )
        branch._mode = "SIMULATE"
        return branch

    def replay(self, *, revision, allow_unverified_legacy=False):
        if type(allow_unverified_legacy) is not bool:
            raise ValidationError("Legacy replay opt-in must be bool")
        self.raw_at(revision=revision)
        if revision == 0:
            raise ReplayUnavailable("Revision zero has no action")
        original = self._root._commit_at(revision)
        if not original.action_id.startswith("action:"):
            raise ReplayUnavailable("Revision is not an ordinary recorded action")
        if revision < self._enrollment and not allow_unverified_legacy:
            raise ReplayUnavailable("Legacy executable provenance is unverified; explicit opt-in required")
        if self._epoch(original.parent_revision)[1] != self._epoch(revision)[1]:
            raise ReplayUnavailable("Action crosses a schema boundary")
        binding = self._binding(revision)
        # Reuse normal replay's exact action lookup, recorded time/IDs and
        # output comparison. It operates only on our detached branch.
        adapter = SimpleNamespace(timeline=self._root, _actions=binding.actions,
                                  fork=self.fork)
        return replay_action(adapter, revision, epoch_digest=(
            None if revision < self._enrollment else binding.manifest.digest))

    def correct(self, *, revision):
        self.raw_at(revision=revision)
        if revision < self._enrollment or self._epoch(revision)[1] != self._epoch(self.revision)[1]:
            raise CorrectionUnavailable("Correction crosses an enrollment or migration boundary")
        raise CorrectionUnavailable("Epoch-bound correction apply is not implemented")


class _EpochLive(_EpochExecution):
    """Restricted internal format-2 LIVE writer: registered state-only actions.

    Each run stages an isolated action, validates it under the active epoch,
    and appends exactly one manifest-bound commit. No manual transactions,
    effect dispatch or scheduler. Restricted scenario/correction application is explicit.
    Trusted synchronous callbacks are required; this is not a Python sandbox.
    """
    def __init__(self, path, bindings=(), *, clock=None):
        self._path = Path(path).resolve()
        super().__init__(self._path, bindings)
        self._clock = clock
        self._running = False
        self._invalid = False
        binding = self._binding(self.revision)
        self._validate_projection(self._root._records, binding)

    @staticmethod
    def _validate_projection(records, binding):
        _check_shapes(records, binding.manifest.descriptor)
        for record in records.values():
            binding.definitions[record.model]._validate_record(record)
        _validate_relationships(binding.definitions, records)

    def _check_source(self, db, head, epoch):
        if (db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != _FORMAT
                or db.execute("SELECT timeline_id FROM metadata WHERE id=1").fetchone()
                != (self._root.id,)):
            raise StorageError("Database identity or format changed")
        SQLiteStore._check_head(db, head.revision)
        for expected in (head, epoch):
            row = db.execute("SELECT commit_id, body FROM commits WHERE revision=?",
                             (expected.revision,)).fetchone()
            if (row is None or row[0] != expected.commit_id
                    or SQLiteStore._encode(SQLiteStore._decode(row[1]))
                    != SQLiteStore._encode(expected)):
                raise StorageConflict("Epoch or source commit changed; reopen")
        if db.execute("SELECT 1 FROM effects WHERE status != 'succeeded' LIMIT 1").fetchone():
            raise StorageError("Unresolved effects block epoch execution")

    def _connection(self):
        return sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True,
                               timeout=5, isolation_level=None)

    def run(self, name, version=_MISSING_VERSION, /, **inputs):
        name, version = _action_identity(name, version)
        with self._root._lock:
            if self._running or self._invalid:
                raise TransactionError("Nested execution or invalidated handle; reopen if necessary")
            self._running = True
            branch = None
            db = None
            try:
                head = self._root._commits[-1]
                binding = self._binding(head.revision)
                start, _, _ = self._epoch(head.revision)
                epoch = self._root._commits[(start or self._enrollment) - 1]
                # Check staleness before invoking trusted application code.
                # Another writer may still win; check again under write lock.
                db = self._connection()
                db.execute("BEGIN")
                self._check_source(db, head, epoch)
                db.commit()
                db.close()
                db = None
                branch = self.fork(clock=self._clock)
                branch._mode = "LIVE"
                result = branch.run(name, version, **inputs)
                staged = branch._target._commit_at(1)
                if staged.effect_intents:
                    raise EffectNotAllowed("Format-2 LIVE effects are not enabled")
                if staged.recorded_at < head.recorded_at:
                    raise ValidationError("Recorded clock moved backwards")
                snapshot = branch._target.at()
                self._validate_projection(snapshot._records, binding)
                commit = replace(staged, timeline_id=self._root.id,
                                 revision=head.revision + 1, parent_revision=head.revision,
                                 inputs={**staged.inputs, "epoch_digest": binding.manifest.digest})
                body = SQLiteStore._encode(commit)
                db = self._connection()
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                self._check_source(db, head, epoch)
                db.execute("INSERT INTO commits VALUES (?, ?, ?)",
                           (commit.revision, commit.commit_id, body))
                # A failed or ambiguous durable write requires a fresh open.
                self._invalid = True
                db.commit()
                self._root._commits.append(commit)
                self._root._records = dict(snapshot._records)
                self._invalid = False
                return result
            except sqlite3.Error as exc:
                self._invalid = True
                raise StorageError(f"SQLite epoch action failed: {exc}") from exc
            except StorageError:
                self._invalid = True
                raise
            finally:
                if db is not None:
                    if db.in_transaction:
                        db.rollback()
                    db.close()
                if branch is not None:
                    branch.discard()
                self._running = False


    @contextmanager
    def _apply_operation(self):
        with self._root._lock:
            if self._running or self._invalid or self._root._active or self._root._scenario_active:
                raise TransactionError("Active operation or invalidated handle")
            self._running = True
            try:
                head = self._root._commits[-1]
                binding = self._binding(head.revision)
                start, _, _ = self._epoch(head.revision)
                epoch = self._root._commits[(start or self._enrollment) - 1]
                with closing(self._connection()) as db:
                    db.execute("BEGIN")
                    self._check_source(db, head, epoch)
                    db.commit()
                yield head, epoch, binding
            except sqlite3.Error as exc:
                self._invalid = True
                raise StorageError(f"SQLite epoch operation failed: {exc}") from exc
            except StorageError:
                self._invalid = True
                raise
            finally:
                self._running = False

    def _publish_state(self, head, epoch, binding, snapshot, action, provenance, recorded_at):
        # Full validation under the pinned schema; no callbacks run within
        # the SQLite write transaction. State is published only after commit.
        self._root._active = True
        try:
            self._validate_projection(snapshot._records, binding)
            stamp = _utc(recorded_at if recorded_at is not None else
                         (self._clock() if self._clock is not None else datetime.now(timezone.utc)))
        finally:
            self._root._active = False
        if stamp < head.recorded_at:
            raise ValidationError("Recorded clock moved backwards")
        created, updated, deleted = _diff(self._root.at(), snapshot)
        changes = tuple(
            [Change("delete", item.record_id, None) for item in deleted]
            + [Change("create", item.record_id, item.after) for item in created]
            + [Change("update", item.record_id, item.after) for item in updated]
        )
        commit = Commit(str(uuid4()), self._root.id, head.revision + 1,
                        head.revision, stamp, stamp, action, "1", 1,
                        {**provenance, "epoch_digest": binding.manifest.digest}, changes)
        body = SQLiteStore._encode(commit)
        with closing(self._connection()) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._check_source(db, head, epoch)
            db.execute("INSERT INTO commits VALUES (?, ?, ?)",
                       (commit.revision, commit.commit_id, body))
            self._invalid = True
            db.commit()
            self._root._commits.append(commit)
            self._root._records = dict(snapshot._records)
            self._invalid = False
        return commit.revision

    def apply_scenario(self, branch, /, *, recorded_at=None):
        """Publish only an action-only, state-only branch of this captured head."""
        with self._apply_operation() as (head, epoch, binding):
            if type(branch) is not _DetachedScenario or branch._target._live is not self._root:
                raise ValidationError("Scenario must belong to this epoch runtime")
            branch._target._check_idle()
            if branch._target.base_revision != head.revision:
                raise RevisionConflict(branch._target.base_revision, head.revision)
            history = branch._target.history()
            if any(c.effect_intents for c in history):
                raise EffectNotAllowed("Epoch scenario contains effects")
            if not history or any(
                not c.action_id.startswith("action:")
                or c.inputs.keys() != {"arguments", "result"}
                or (c.action_id[len("action:"):], c.action_version) not in binding.actions
                for c in history
            ):
                raise ValidationError("Only nonempty registered action traces can be applied")
            snapshot = branch._target.at()
            # Trace labels alone do not prove that registered callbacks ran.
            # Independently replay all steps before accepting their net state.
            scratch = self.fork(revision=head.revision, clock=self._clock)
            scratch._mode = "REPLAY"
            try:
                for step in history:
                    _execute_step(scratch, step, label=f"scenario action {step.revision}",
                                  verify=True)
                if any(_diff(snapshot, scratch._target.at())):
                    raise ReplayMismatch("Scenario trace final state differs")
            finally:
                scratch.discard()
            provenance = {"scenario_id": branch.id, "base_revision": head.revision,
                          "scenario_revision": len(history), "trace_version": 1,
                          "action_trace": [SQLiteStore._encode(c) for c in history]}
            revision = self._publish_state(head, epoch, binding, snapshot,
                                           "scenario.commit", provenance, recorded_at)
            branch._target._status = "committed"
            return revision

    def correct(self, *, revision, model, record_id, changes, reason, actor):
        """Prepare a state-only correction with an ordinary-action-only suffix."""
        with self._apply_operation() as (head, epoch, binding):
            self.raw_at(revision=revision)
            if revision <= epoch.revision:
                raise CorrectionUnavailable("Correction crosses or targets an epoch boundary")
            if binding.definitions.get(getattr(model, "name", None)) is not model:
                raise ValidationError("Model must be bound to the active epoch")
            record_id, reason, actor = (_name(record_id, "Record ID"),
                                        _name(reason, "Reason"), _name(actor, "Actor"))
            patch = _clone(changes)
            if type(patch) is not dict or not patch:
                raise ValidationError("Correction requires nonempty field changes")
            model._check_fields(patch)
            history = self._root.history(after=revision - 1)
            target, suffix = history[0], history[1:]
            # Preflight the complete interval, before any replay or patch.
            for step in history:
                if (not step.action_id.startswith("action:") or step.effect_intents
                        or step.inputs.get("epoch_digest") != binding.manifest.digest):
                    raise CorrectionUnavailable("Correction requires ordinary actions in one epoch")
                _lookup(SimpleNamespace(_actions=binding.actions),
                        step.action_id[len("action:"):], step.action_version)
            model._check_record(self.raw_at(revision=revision).get(record_id))
            for step in suffix:
                self.replay(revision=step.revision)
            branch = self.fork(revision=revision, clock=lambda: target.recorded_at)
            branch._mode = "CORRECT"
            snapshots, steps = {}, []
            try:
                with branch.transaction(action="correction.preview"):
                    row = branch.require_record(model, record_id)
                    for key, value in patch.items():
                        setattr(row, key, value)
                snapshots[revision] = branch._target.at()
                for step in suffix:
                    result, effects = _execute_step(branch, step, label=f"revision {step.revision}")
                    if effects:
                        raise EffectNotAllowed("Epoch correction introduces effects")
                    steps.append(CorrectionStep(step.revision, step.inputs["result"],
                                                result, (), effects))
                    snapshots[step.revision] = branch._target.at()
                created, updated, deleted = _diff(self._root.at(), snapshots[head.revision])
                report = CorrectionReport(revision, head.revision, created, updated,
                                          deleted, tuple(steps), ())
                provenance = {"correction_id": str(uuid4()), "target_revision": revision,
                              "target_commit_id": target.commit_id, "base_revision": head.revision,
                              "record_id": record_id, "model": model.name, "changes": patch,
                              "reason": reason, "actor": actor,
                              "replayed_revisions": [step.revision for step in suffix]}
                plan = _EpochCorrection(self, head.commit_id, binding, report,
                                        snapshots, provenance)
                self._review_epoch_correction(plan, binding, "preview")
                return plan
            finally:
                branch.discard()

    def _review_epoch_correction(self, plan, binding, phase):
        if not binding.policies:
            return
        if self._root._active or self._root._scenario_active or plan._reviewing:
            raise TransactionError("Correction review requires idle state")
        self._root._active = True
        plan._reviewing = True
        try:
            review = CorrectionReview(plan, phase)
            for callback in binding.policies:
                result = callback(review)
                if isawaitable(result):
                    if iscoroutine(result):
                        result.close()
                    raise ValidationError("Asynchronous correction policies are unsupported")
                if result is not None:
                    raise ValidationError("Correction policies must return None; use require()")
        finally:
            plan._reviewing = False
            self._root._active = False

    def _apply_correction(self, plan, recorded_at):
        with self._apply_operation() as (head, epoch, binding):
            plan._check_open()
            if (head.revision != plan._report.base_revision or head.commit_id != plan._head_id
                    or binding is not plan._binding):
                raise RevisionConflict(plan._report.base_revision, head.revision)
            self._review_epoch_correction(plan, binding, "apply")
            revision = self._publish_state(head, epoch, binding,
                                           plan._snapshots[head.revision],
                                           "correction.apply", plan._provenance, recorded_at)
            plan._status = "committed"
            return revision


class _EpochCorrection:
    """Detached same-epoch preview; apply only against its captured head."""
    def __init__(self, runtime, head_id, binding, report, snapshots, provenance):
        self._runtime = runtime
        # CorrectionReview uses the same original/preview protocol as App.
        self._app = SimpleNamespace(timeline=runtime._root, at=runtime.at)
        self._reviewing = False
        self._head_id = head_id
        self._binding = binding
        self._report = deepcopy(report)
        self._snapshots = dict(snapshots)
        self._provenance = _clone(provenance)
        self._status = "open"

    @property
    def status(self):
        return self._status

    def _check_open(self):
        if self._status != "open":
            raise CorrectionClosed(f"Correction is {self._status}")

    def compare(self):
        with self._runtime._root._lock:
            self._check_open()
            return deepcopy(self._report)

    def at(self, *, revision=None):
        with self._runtime._root._lock:
            self._check_open()
            revision = self._report.base_revision if revision is None else revision
            if type(revision) is not int or revision not in self._snapshots:
                raise ValidationError("Revision outside correction interval")
            return ModelView(self._snapshots[revision], self._binding.definitions, readonly=True)

    def commit(self, *, recorded_at=None):
        return self._runtime._apply_correction(self, recorded_at)

    def discard(self):
        with self._runtime._root._lock:
            self._check_open()
            if self._reviewing:
                raise TransactionError("Cannot discard during correction review")
            self._status = "discarded"
