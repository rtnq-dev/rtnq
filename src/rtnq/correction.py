"""Historical patch previews and append-only, state-only reconciliation."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from uuid import uuid4

from .replay import (
    ReplayMismatch, ReplayUnavailable, _PREFIX, _lookup, _replay_action, execute_action,
)
from .scenario import RecordDiff, RevisionConflict, Scenario, _same_value
from .storage import SQLiteStore
from .timeline import (
    Change, EffectNotAllowed, HistoryUnavailable, TransactionError, ValidationError,
    _clone, _name,
)


class CorrectionUnavailable(ValidationError):
    """The selected correction cannot be propagated under the current contract."""


class CorrectionClosed(RuntimeError):
    """The correction plan has already been applied or discarded."""


@dataclass(frozen=True)
class CorrectionStep:
    revision: int
    original_result: object
    corrected_result: object
    original_effects: tuple
    corrected_effects: tuple
    kind: str = "action"
    action_count: int = 1


@dataclass(frozen=True)
class CorrectionReport:
    target_revision: int
    base_revision: int
    created: tuple
    updated: tuple
    deleted: tuple
    steps: tuple
    target_effects: tuple

    @property
    def requires_effect_review(self):
        return bool(self.target_effects or any(
            step.original_effects or step.corrected_effects for step in self.steps
        ))


def _diff(before, after):
    old = before._records
    new = after._records
    created, updated, deleted = [], [], []
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key), new.get(key)
        if a is None:
            created.append(RecordDiff(key, None, b))
        elif b is None:
            deleted.append(RecordDiff(key, a, None))
        elif a is not b and (a.model != b.model or not _same_value(a.fields, b.fields)):
            updated.append(RecordDiff(key, a, b))
    return tuple(created), tuple(updated), tuple(deleted)


def _ordinary_action(commit):
    return (commit.action_id.startswith(_PREFIX)
            and commit.inputs.keys() == {"arguments", "result"}
            and type(commit.inputs["arguments"]) is dict)


def _scenario_trace(commit):
    """Decode versioned evidence; legacy or manual scenarios stay unsupported."""
    try:
        meta = commit.inputs
        if (meta.keys() != {"scenario_id", "base_revision", "scenario_revision",
                            "trace_version", "action_trace"}
                or type(meta["trace_version"]) is not int or meta["trace_version"] != 1
                or type(meta["base_revision"]) is not int
                or meta["base_revision"] != commit.parent_revision
                or type(meta["scenario_revision"]) is not int
                or type(meta["action_trace"]) is not list
                or not meta["action_trace"]
                or len(meta["action_trace"]) != meta["scenario_revision"]
                or not all(type(item) is str for item in meta["action_trace"])
                or commit.effect_intents):
            raise ValueError("Missing or invalid scenario trace")
        _name(meta["scenario_id"], "Scenario ID")
        trace = tuple(SQLiteStore._decode(item) for item in meta["action_trace"])
        seen = set()
        for index, step in enumerate(trace, 1):
            if (not _ordinary_action(step) or step.effect_intents
                    or step.timeline_id != meta["scenario_id"]
                    or type(step.revision) is not int or step.revision != index
                    or type(step.parent_revision) is not int or step.parent_revision != index - 1
                    or type(step.schema_version) is not int or step.schema_version != 1
                    or step.effective_at != step.recorded_at or step.commit_id in seen
                    or (index > 1 and step.recorded_at < trace[index - 2].recorded_at)):
                raise ValueError("Invalid scenario action sequence")
            seen.add(step.commit_id)
        return trace
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        raise CorrectionUnavailable(
            f"Revision {commit.revision} has no supported scenario action trace"
        ) from exc


def _execute_step(branch, commit, *, label, verify=False):
    """Execute using original inputs, clock and allocation identities."""
    try:
        result = execute_action(
            branch, commit.action_id[len(_PREFIX):], commit.action_version,
            commit.inputs["arguments"], expected=commit,
        )
    except Exception as exc:
        error = ReplayMismatch if verify else CorrectionUnavailable
        raise error(f"{label}: action execution failed") from exc
    actual = branch._target._commit_ref(branch._target.revision)
    if verify:
        for name, old, new in (
            ("ordered changes", [asdict(c) for c in commit.changes],
             [asdict(c) for c in actual.changes]),
            ("ordered effect intents", [asdict(i) for i in commit.effect_intents],
             [asdict(i) for i in actual.effect_intents]),
            ("return value", commit.inputs["result"], result),
        ):
            if not _same_value(old, new):
                raise ReplayMismatch(f"{label}: {name} differ")
    else:
        old_creates = [(c.record_id, c.record.model) for c in commit.changes if c.kind == "create"]
        new_creates = [(c.record_id, c.record.model) for c in actual.changes if c.kind == "create"]
        if old_creates != new_creates:
            raise CorrectionUnavailable(f"Creation topology changed at {label}")
    return result, deepcopy(actual.effect_intents)


def _run_scenario(app, snapshot, commit, trace, *, verify):
    """Replay on a separate branch with its own recorded clock sequence."""
    from .app import AppScenario

    scratch = AppScenario(Scenario(app.timeline, snapshot), app._definitions,
                          actions=app._actions)
    scratch._logger = app._logger
    scratch._mode = "REPLAY" if verify else "CORRECT"
    results = []
    try:
        for step in trace:
            result, effects = _execute_step(
                scratch, step, label=f"revision {commit.revision}, scenario action {step.revision}",
                verify=verify,
            )
            if effects:
                raise CorrectionUnavailable("Scenario replay cannot introduce effects")
            results.append(result)
        state = scratch._target.at()
        if verify:
            if any(_diff(app.timeline.at(revision=commit.revision), state)):
                raise ReplayMismatch(f"Revision {commit.revision}: scenario final state differs")
        return state, results
    finally:
        scratch.discard()


def _apply_scenario_state(branch, state, commit):
    # Reconcile scratch state into the corrected suffix as one logical step.
    # The scenario's clock is independent; use the original live apply time
    # for the outer branch so subsequent live actions retain their own times.
    created, updated, deleted = _diff(branch._target.at(), state)
    with branch.transaction(action="correction.scenario") as active:
        tx = active._tx()
        tx._action_time = commit.recorded_at
        for entry in deleted:
            tx.delete(entry.record_id)
        for entry in created:
            record = deepcopy(entry.after)
            tx._records[record.id] = record
            tx._changes.append(Change("create", record.id, record))
        for entry in updated:
            record = deepcopy(entry.after)
            if entry.before.model != record.model:
                raise CorrectionUnavailable("Scenario changed record model identity")
            tx._records[record.id] = record
            tx._changes.append(Change("update", record.id, record))


class CorrectionReview:
    """Read-only public review surface over an anchored correction preview."""

    __slots__ = ("_plan", "_phase")

    def __init__(self, plan, phase):
        object.__setattr__(self, "_plan", plan)
        object.__setattr__(self, "_phase", phase)

    def __setattr__(self, name, value):
        raise AttributeError("Correction review is read-only")

    def __delattr__(self, name):
        raise AttributeError("Correction review is read-only")

    @property
    def phase(self):
        return self._phase

    @property
    def request(self):
        """Detached correction provenance including target/base revisions and patch."""
        return _clone(self._plan._provenance)

    @property
    def target(self):
        return self._plan._app.timeline._commit_at(self.request["target_revision"])

    def compare(self):
        return self._plan.compare()

    def original_at(self, *, revision=None):
        request = self.request
        if revision is None:
            revision = request["base_revision"]
        if type(revision) is not int or not request["target_revision"] <= revision <= request["base_revision"]:
            raise HistoryUnavailable("Revision outside correction review interval")
        return self._plan._app.at(revision=revision)

    def corrected_at(self, *, revision=None):
        return self._plan.at(revision=revision)


class CorrectionPlan:
    """Detached preview anchored at an exact live revision; apply explicitly."""

    def __init__(self, app, report, snapshots, provenance):
        self._app = app
        self._report = deepcopy(report)
        self._snapshots = dict(snapshots)
        self._definitions = dict(app._definitions)
        self._provenance = _clone(provenance)
        self._status = "open"

    @property
    def id(self):
        return self._provenance["correction_id"]

    @property
    def status(self):
        with self._app.timeline._lock:
            return self._status

    def _check_open(self):
        if self._status != "open":
            raise CorrectionClosed(f"Correction is {self._status}")

    def _check_idle(self):
        self._check_open()
        live = self._app.timeline
        if live._active or live._scenario_active:
            raise TransactionError("Finish the active transaction before closing the correction")

    def compare(self):
        with self._app.timeline._lock:
            self._check_open()
            return deepcopy(self._report)

    def at(self, *, revision=None):
        """Corrected hypothetical state after an original revision."""
        from .app import ModelView

        with self._app.timeline._lock:
            self._check_open()
            if revision is None:
                revision = self._report.base_revision
            if type(revision) is not int or revision not in self._snapshots:
                raise HistoryUnavailable(f"Corrected revision {revision!r} is unavailable")
            return ModelView(self._snapshots[revision], self._definitions, readonly=True)

    def discard(self):
        with self._app.timeline._lock:
            self._check_idle()
            self._status = "discarded"

    def commit(self):
        live = self._app.timeline
        with live._lock:
            self._check_idle()
            report = self._report
            if live.revision != report.base_revision:
                raise RevisionConflict(report.base_revision, live.revision)
            if report.requires_effect_review:
                raise EffectNotAllowed("Correction includes historical or hypothetical effects; manual reconciliation required")
            self._app._review_correction(self, "apply")
            with self._app.log.operation(
                mode="CORRECT", target=live, action="correction.apply", kind="application",
            ), live.transaction(action="correction.apply", inputs=self._provenance) as tx:
                # A successful no-net-change correction still records an audit commit.
                tx._force_commit = True
                for entry in report.deleted:
                    tx.delete(entry.record_id)
                for entry in report.created:
                    if entry.record_id in tx._records:
                        raise ValidationError("Correction record identity collision")
                    record = deepcopy(entry.after)
                    tx._records[record.id] = record
                    tx._changes.append(Change("create", record.id, record))
                for entry in report.updated:
                    old = tx.get(entry.record_id)
                    record = deepcopy(entry.after)
                    if old.model != record.model:
                        raise CorrectionUnavailable("Correction cannot change record model identity")
                    tx._records[record.id] = record
                    tx._changes.append(Change("update", record.id, record))
            self._status = "committed"
            return live.revision


def _verify_original_commit(app, commit):
    # prepare_correction holds the live lock and captured detached history.
    return _replay_action(app, commit.revision, original=commit)


def prepare_correction(app, revision, definition, record_id, changes, reason, actor):
    live = app.timeline
    with live._lock:
        if live._active or live._scenario_active:
            raise TransactionError("Correction preparation requires an idle timeline")
        head = live.revision
        if type(revision) is not int or not 1 <= revision <= head:
            raise HistoryUnavailable(f"Correction revision {revision!r} is unavailable")
        reason = _name(reason, "Correction reason")
        actor = _name(actor, "Correction actor")
        record_id = _name(record_id, "Record ID")
        definition = app._definition(definition)
        patch = _clone(changes)
        if type(patch) is not dict or not patch:
            raise ValidationError("Correction changes must be a nonempty field map")
        definition._check_fields(patch)
        history = live.history(after=revision - 1, through=head)
        target = history[0]
        original = live.at(revision=revision).get(record_id)
        definition._check_record(original)
        suffix = history[1:]
        # Preflight all versions before executing any user callbacks.
        traces = {}
        for commit in suffix:
            if commit.action_id == "scenario.commit":
                trace = traces[commit.revision] = _scenario_trace(commit)
            elif _ordinary_action(commit):
                trace = (commit,)
            else:
                raise CorrectionUnavailable(f"Revision {commit.revision} is not a registered replayable action")
            for step in trace:
                _lookup(app, step.action_id[len(_PREFIX):], step.action_version)
        for commit in suffix:
            if commit.revision in traces:
                _run_scenario(app, live.at(revision=commit.parent_revision),
                              commit, traces[commit.revision], verify=True)
            else:
                try:
                    _verify_original_commit(app, commit)
                except ReplayUnavailable as exc:
                    raise CorrectionUnavailable(f"Revision {commit.revision} cannot be verified") from exc
        branch = app.fork(revision=revision, clock=lambda: target.recorded_at)
        branch._mode = "CORRECT"
        snapshots, steps = {}, []
        try:
            with branch.transaction(action="correction.preview"):
                item = branch.get(definition, record_id)
                for key, value in patch.items():
                    setattr(item, key, value)
            snapshots[revision] = branch._target.at()
            for commit in suffix:
                if commit.revision in traces:
                    trace = traces[commit.revision]
                    state, results = _run_scenario(app, branch._target.at(), commit, trace,
                                                   verify=False)
                    _apply_scenario_state(branch, state, commit)
                    steps.append(CorrectionStep(
                        commit.revision, [step.inputs["result"] for step in trace], results,
                        (), (), "scenario", len(trace),
                    ))
                else:
                    result, effects = _execute_step(
                        branch, commit, label=f"revision {commit.revision}",
                    )
                    steps.append(CorrectionStep(commit.revision, commit.inputs["result"], result,
                                                commit.effect_intents, effects))
                snapshots[commit.revision] = branch._target.at()
            created, updated, deleted = _diff(live.at(revision=head), snapshots[head])
            report = CorrectionReport(revision, head, created, updated, deleted,
                                      tuple(steps), target.effect_intents)
            provenance = {
                "correction_id": str(uuid4()), "target_revision": revision,
                "target_commit_id": target.commit_id, "base_revision": head,
                "record_id": record_id, "model": definition.name, "changes": patch,
                "reason": reason, "actor": actor,
                "replayed_revisions": [c.revision for c in suffix],
            }
            plan = CorrectionPlan(app, report, snapshots, provenance)
            app._review_correction(plan, "preview")
            return plan
        finally:
            branch.discard()
