"""Local developer inspection and opt-in isolated replay for trusted apps."""

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from importlib import resources, util
import json
from pathlib import Path
import sys

from .app import App
from ._version import __version__
from .logging import _redact
from .scenario import _same_value, RevisionConflict
from .correction import CorrectionUnavailable, _ordinary_action, _scenario_trace
from .timeline import EffectNotAllowed, _utc
from inspect import signature
from .replay import ReplayMismatch, ReplayUnavailable, VersionUnavailable, replay_action
from .storage import StorageConflict
from .timeline import HistoryUnavailable, ValidationError
from .web import HTMLResponse, HTTPError, WebAdapter


def _param(request, key, default=None):
    values = request.query.get(key)
    if values is None:
        return default
    if len(values) != 1:
        raise HTTPError(400, "Invalid query parameter")
    return values[0]


def _integer(request, key, default, minimum=0, maximum=10**12):
    value = _param(request, key)
    if value is None:
        return default
    if not value.isascii() or not value.isdigit() or len(value) > 13:
        raise HTTPError(400, "Invalid integer parameter")
    result = int(value)
    if not minimum <= result <= maximum:
        raise HTTPError(400, "Parameter out of range")
    return result


def _query(request, *allowed):
    if request.query.keys() - set(allowed):
        raise HTTPError(400, "Unknown query parameter")


def _summary(commit):
    return {"revision": commit.revision, "parent_revision": commit.parent_revision,
            "id": commit.commit_id, "recorded_at": commit.recorded_at.isoformat(),
            "action": commit.action_id, "version": commit.action_version,
            "changes": len(commit.changes), "effects": len(commit.effect_intents),
            "scenario_actions": len(commit.inputs.get("action_trace", []))
            if commit.action_id == "scenario.commit"
            and type(commit.inputs.get("action_trace")) is list else 0}


class Studio:
    """Local inspection with optional isolated replay, no live execution route."""

    def __init__(self, app, *, enable_replay=False, enable_scenarios=False, enable_corrections=False, enable_scheduler=False, allow_apply=False):
        if not isinstance(app, App):
            raise ValidationError("Studio requires an RTNQ App")
        if type(enable_replay) is not bool:
            raise ValidationError("enable_replay must be a boolean")
        if any(type(v) is not bool for v in (enable_scenarios, enable_corrections, enable_scheduler, allow_apply)):
            raise ValidationError("Scenario permissions must be booleans")
        if allow_apply and not (enable_scenarios or enable_corrections or enable_scheduler):
            raise ValidationError("Applying changes requires an enabled workspace")
        self.app = app
        self.replay_enabled = enable_replay
        self.scenarios_enabled = enable_scenarios
        self.allow_apply = allow_apply
        self._scenario = None
        self.corrections_enabled = enable_corrections
        self._correction = None
        self.scheduler_enabled = enable_scheduler
        self.web = WebAdapter(app)
        self._routes()

    @contextmanager
    def _read(self):
        live = self.app.timeline
        with live._lock:
            if live._active or live._scenario_active:
                raise HTTPError(409, "Application transaction is active")
            if live._storage is not None:
                try:
                    live._storage.check_head(live.revision)
                except StorageConflict:
                    raise HTTPError(409, "Application history changed in another process; reopen Studio") from None
            yield live

    def overview(self):
        with self._read() as live:
            return {"application": self.app.name, "version": __version__,
                    "timeline_id": live.id, "revision": live.revision,
                    "storage": "sqlite" if live._storage is not None else "memory",
                    "models": len(self.app._definitions), "actions": len(self.app._actions),
                    "records": len(live.at().all()), "mode": "INSPECT",
                    "read_only": not self.allow_apply, "replay_enabled": self.replay_enabled,
                    "scenarios_enabled": self.scenarios_enabled, "corrections_enabled": self.corrections_enabled,
                    "scheduler_enabled": self.scheduler_enabled, "allow_apply": self.allow_apply}

    def _replay_record(self, live, revision):
        if type(revision) is not int or not 1 <= revision <= live.revision:
            raise HTTPError(404, "Revision unavailable")
        commit = live._commit_at(revision)
        eligible = (commit.action_id.startswith("action:")
                    and commit.inputs.keys() in ({"arguments", "result"},
                                                {"arguments", "result", "schedule"})
                    and type(commit.inputs["arguments"]) is dict)
        available = eligible and (commit.action_id[7:], commit.action_version) in self.app._actions
        return commit, eligible, available

    def _replay_preview(self, live, revision):
        commit, eligible, available = self._replay_record(live, revision)
        return {**_summary(commit), "eligible": eligible, "version_available": available,
                "enabled": self.replay_enabled, "head": live.revision,
                "arguments": _redact(commit.inputs["arguments"]) if eligible else None,
                "schedule": _redact(commit.inputs.get("schedule")) if eligible else None,
                "original": _redact({"result": commit.inputs["result"],
                    "changes": [asdict(c) for c in commit.changes],
                    "effects": [asdict(e) for e in commit.effect_intents]}) if eligible else None}

    @staticmethod
    def _scenario_visible_diff(entry):
        row = _redact(asdict(entry))
        before = row["before"]["fields"] if row["before"] else {}
        after = row["after"]["fields"] if row["after"] else {}
        row["changed_fields"] = sorted(
            key for key in before.keys() | after.keys()
            if key not in before or key not in after
            or not _same_value(before[key], after[key])
        )
        return row

    def _scenario_detail(self, live):
        branch = self._scenario
        result = {"enabled": self.scenarios_enabled, "allow_apply": self.allow_apply,
                  "head": live.revision, "scenario": None}
        if branch is None:
            return result
        diff = branch.compare()
        history = branch._target.history()
        # Compare detached branch state against the fork base, not current live.
        result["scenario"] = {
            "id": branch.id, "base_revision": diff.base_revision,
            "revision": diff.scenario_revision, "stale": diff.stale,
            "can_apply": self.allow_apply and not diff.stale and not diff.effect_intents
                         and bool(history),
            "created": [self._scenario_visible_diff(r) for r in diff.created],
            "updated": [self._scenario_visible_diff(r) for r in diff.updated],
            "deleted": [self._scenario_visible_diff(r) for r in diff.deleted],
            "effects": [{"id": e.id, "name": e.name} for e in diff.effect_intents],
            "actions": [{**_summary(c), "arguments": _redact(c.inputs["arguments"]),
                         "result": _redact({"result": c.inputs["result"]})["result"]}
                        for c in history],
        }
        return result

    def _scenario_body(self, request, keys):
        _query(request)
        if not self.scenarios_enabled:
            raise HTTPError(403, "Scenarios are disabled")
        body = request.json
        if type(body) is not dict or body.keys() != set(keys):
            raise HTTPError(400, "Invalid scenario request")
        return body

    def _scenario_match(self, body):
        branch = self._scenario
        if (branch is None or body["id"] != branch.id
                or type(body["revision"]) is not int
                or body["revision"] != branch._target.revision):
            raise HTTPError(409, "Scenario changed or closed; refresh Studio")
        return branch

    def _correction_preflight(self, live, revision):
        if type(revision) is not int or not 1 <= revision <= live.revision:
            raise HTTPError(404, "Revision unavailable")
        history = live.history(after=revision - 1)
        steps, blockers = [], []
        effects = bool(history[0].effect_intents)
        for commit in history[1:]:
            trace = ()
            if commit.action_id == "scenario.commit":
                try:
                    trace = _scenario_trace(commit)
                except CorrectionUnavailable:
                    blockers.append({"revision": commit.revision,
                                     "reason": "Scenario has no supported action trace"})
            elif _ordinary_action(commit):
                trace = (commit,)
            else:
                blockers.append({"revision": commit.revision,
                                 "reason": "Unsupported correction suffix revision"})
            if any((c.action_id[7:], c.action_version) not in self.app._actions
                   for c in trace):
                blockers.append({"revision": commit.revision,
                                 "reason": "Original action version unavailable"})
            effects = effects or bool(commit.effect_intents)
            steps.append({**_summary(commit), "action_count": len(trace)})
        return {"revision": revision, "head": live.revision, "steps": steps,
                "blockers": blockers, "effect_review": effects,
                "can_preview": not blockers}

    def _correction_detail(self, live):
        result = {"enabled": self.corrections_enabled, "allow_apply": self.allow_apply,
                  "head": live.revision, "plan": None}
        plan = self._correction
        if plan is None:
            return result
        report = plan.compare()
        stale = report.base_revision != live.revision
        history = {c.revision: c for c in live.history(after=report.target_revision,
                                                        through=report.base_revision)}
        result["plan"] = {
            "id": plan.id, "target_revision": report.target_revision,
            "base_revision": report.base_revision, "stale": stale,
            "requires_effect_review": report.requires_effect_review,
            "can_apply": self.allow_apply and not stale and not report.requires_effect_review,
            "patch": _redact(plan._provenance),
            "created": [self._scenario_visible_diff(r) for r in report.created],
            "updated": [self._scenario_visible_diff(r) for r in report.updated],
            "deleted": [self._scenario_visible_diff(r) for r in report.deleted],
            "steps": [{"revision": step.revision,
                       "action": history[step.revision].action_id,
                       "kind": step.kind, "action_count": step.action_count,
                       "original_result": _redact({"result": step.original_result})["result"],
                       "corrected_result": _redact({"result": step.corrected_result})["result"],
                       "result_match": _same_value(step.original_result, step.corrected_result),
                       "original_effects": len(step.original_effects),
                       "corrected_effects": len(step.corrected_effects)}
                      for step in report.steps],
        }
        return result

    def _correction_body(self, request, keys):
        _query(request)
        if not self.corrections_enabled:
            raise HTTPError(403, "Corrections are disabled")
        body = request.json
        if type(body) is not dict or body.keys() != set(keys):
            raise HTTPError(400, "Invalid correction request")
        return body

    def _correction_match(self, body):
        plan = self._correction
        if plan is None or body["id"] != plan.id:
            raise HTTPError(409, "Correction changed or closed; refresh Studio")
        return plan

    def _scheduler_body(self, request, keys, *, write=False):
        _query(request)
        if not self.scheduler_enabled or (write and not self.allow_apply):
            raise HTTPError(403, "Scheduler operation is disabled")
        body = request.json
        if type(body) is not dict or body.keys() != set(keys):
            raise HTTPError(400, "Invalid scheduler request")
        if write and body["confirm"] is not True:
            raise HTTPError(400, "Explicit confirmation required")
        return body

    @staticmethod
    def _scheduler_head(live, body):
        if type(body["head"]) is not int or body["head"] != live.revision:
            raise HTTPError(409, "Live history changed; refresh Scheduler")

    @staticmethod
    def _scheduler_int(value, low, high):
        if type(value) is not int or not low <= value <= high:
            raise HTTPError(400, "Scheduler value out of range")
        return value

    def _scheduler_state(self, live):
        now = _utc(live._clock())
        return {"head": live.revision, "enabled": self.scheduler_enabled,
                "allow_apply": self.allow_apply, "now": now.isoformat(),
                "schedules": [{"id": s.id, "name": s.name, "version": s.version,
                    "status": s.status, "next_at": s.next_at.isoformat() if s.next_at else None,
                    "every_seconds": s.every_seconds, "due": s.status == "active" and s.next_at <= now,
                    "arguments": _redact(s.inputs)} for s in self.app.schedules()]}

    @staticmethod
    def _scheduler_runs(runs):
        return [{"schedule_id": r.schedule_id, "due_at": r.due_at.isoformat(),
                 "executed_at": r.executed_at.isoformat(), "revision": r.revision,
                 "result": _redact({"result": r.result})["result"]} for r in runs]

    def _routes(self):
        @self.web.route("GET", "/")
        def home(request):
            _query(request)
            return HTMLResponse(resources.files("rtnq").joinpath("studio.html").read_text(encoding="utf-8"))

        @self.web.route("GET", "/api/overview")
        def overview(request):
            _query(request)
            return self.overview()

        @self.web.route("GET", "/api/catalog")
        def catalog(request):
            _query(request)
            with self._read():
                models = [{"name": name, "fields": [
                    {"name": field, "type": kind.__name__ if kind is not None else "dynamic",
                     "derived": field in definition.derived_fields}
                    for field, kind in definition.field_types.items()],
                    "validators": len(definition._validators)}
                    for name, definition in sorted(self.app._definitions.items())]
                actions = [{"name": name, "version": version}
                           for name, version in sorted(self.app._actions)]
                return {"models": models, "actions": actions}

        @self.web.route("GET", "/api/actions")
        def action_explorer(request):
            _query(request, "name", "version", "offset", "limit", "outcome")
            name = _param(request, "name")
            version = _param(request, "version")
            offset = _integer(request, "offset", 0)
            limit = _integer(request, "limit", 25, 1, 100)
            outcome = _param(request, "outcome", "")
            if outcome not in ("", "success", "failure"):
                raise HTTPError(400, "Invalid action outcome")
            with self._read() as live:
                registry = self.app._actions
                stats = {}
                def entry(key):
                    if key not in stats:
                        stats[key] = {"name": key[0], "version": key[1],
                                      "registered": key in registry, "committed": 0,
                                      "retained_failures": 0, "last_revision": None,
                                      "last_recorded_at": None}
                    return stats[key]
                for key in registry:
                    entry(key)
                executions = []
                # Durable direct action commits are authoritative; do not count
                # replay/simulation/correction branches or double-count success logs.
                for commit in live.history():
                    if not commit.action_id.startswith("action:"):
                        continue
                    key = (commit.action_id[7:], commit.action_version)
                    if (commit.inputs.keys() not in ({"arguments", "result"},
                                                     {"arguments", "result", "schedule"})
                            or type(commit.inputs["arguments"]) is not dict):
                        continue
                    row = entry(key)
                    row["committed"] += 1
                    if row["last_revision"] is None or commit.revision > row["last_revision"]:
                        row["last_revision"] = commit.revision
                        row["last_recorded_at"] = commit.recorded_at.isoformat()
                    if name == key[0] and (version is None or version == key[1]) and outcome != "failure":
                        executions.append({**_summary(commit), "outcome": "success",
                                           "replay_available": key in registry})
                logger = self.app.log
                with logger._lock:
                    records = logger.records()
                    dropped = logger.dropped
                seen = set()
                for record in records:
                    action = record.get("action", "")
                    if (record["event"] != "operation.failure"
                            or record["mode"] != "LIVE"
                            or record["timeline_id"] != live.id
                            or record.get("kind") != "transaction"
                            or not action.startswith("action:")
                            or not record.get("operation_id")
                            or record["operation_id"] in seen):
                        continue
                    seen.add(record["operation_id"])
                    key = (action[7:], record.get("version", "1"))
                    entry(key)["retained_failures"] += 1
                    if name == key[0] and (version is None or version == key[1]) and outcome != "success":
                        executions.append({"revision": None, "action": action, "version": key[1],
                                           "recorded_at": record["timestamp"], "changes": None,
                                           "effects": None, "outcome": "failure",
                                           "error_type": record["fields"].get("error_type"),
                                           "operation_id": record["operation_id"],
                                           "replay_available": False})
                executions.sort(key=lambda row: (row["recorded_at"], row["revision"] or 0),
                                reverse=True)
                parameters = []
                for (action, ver), callback in sorted(registry.items()):
                    if action != name or (version is not None and ver != version):
                        continue
                    try:
                        fields = [{"name": p.name, "kind": p.kind.name,
                                   "required": p.default is p.empty}
                                  for p in list(signature(callback).parameters.values())[1:]]
                    except (TypeError, ValueError):
                        fields = None
                    parameters.append({"version": ver, "parameters": fields})
                return {"head": live.revision, "items": [stats[k] for k in sorted(stats)],
                        "registered_actions": len({key[0] for key in registry}),
                        "registered_versions": len(registry),
                        "committed": sum(row["committed"] for row in stats.values()),
                        "retained_failures": sum(row["retained_failures"] for row in stats.values()),
                        "diagnostic_dropped": dropped, "diagnostic_retained": len(records),
                        "parameters": parameters, "executions": executions[offset:offset + limit],
                        "total": len(executions), "offset": offset,
                        "next_offset": offset + limit if offset + limit < len(executions) else None}

        @self.web.route("GET", "/api/history")
        def history(request):
            _query(request, "before", "limit")
            with self._read() as live:
                before = _integer(request, "before", live.revision + 1, 1)
                limit = _integer(request, "limit", 50, 1, 100)
                end = min(before - 1, live.revision)
                start = max(0, end - limit)
                page = list(reversed(live.history(after=start, through=end)))
                return {"head": live.revision, "items": [_summary(c) for c in page],
                        "next_before": page[-1].revision if start else None}

        @self.web.route("GET", "/api/revision")
        def revision(request):
            _query(request, "revision")
            with self._read() as live:
                number = _integer(request, "revision", live.revision, 1)
                if not 1 <= number <= live.revision:
                    raise HTTPError(404, "Revision unavailable")
                commit = live._commit_at(number)
                # Never expose opaque nested scenario trace strings or config secrets.
                inputs = {k: v for k, v in commit.inputs.items() if k != "action_trace"}
                return {**_summary(commit), "inputs": _redact(inputs),
                        "record_changes": [_redact(asdict(c)) for c in commit.changes],
                        "effect_intents": [{"id": e.id, "name": e.name} for e in commit.effect_intents]}

        @self.web.route("GET", "/api/state")
        def state(request):
            _query(request, "revision", "model", "offset", "limit")
            with self._read() as live:
                number = _integer(request, "revision", live.revision)
                model = _param(request, "model")
                offset = _integer(request, "offset", 0)
                limit = _integer(request, "limit", 50, 1, 100)
                try:
                    snapshot = live.at(revision=number)
                except HistoryUnavailable:
                    raise HTTPError(404, "Revision unavailable") from None
                records = sorted(snapshot.all(model), key=lambda r: (r.model, r.id))
                return {"revision": snapshot.revision, "head": live.revision,
                        "total": len(records), "offset": offset, "limit": limit,
                        "records": [_redact(asdict(r)) for r in records[offset:offset+limit]]}

        @self.web.route("GET", "/api/snapshot")
        def snapshot_compare(request):
            _query(request, "revision", "compare", "model", "offset", "limit",
                   "search", "sort", "direction", "selected", "changed")
            with self._read() as live:
                number = _integer(request, "revision", live.revision)
                compare = _integer(request, "compare", max(0, number - 1))
                model = _param(request, "model") or None
                offset = _integer(request, "offset", 0)
                limit = _integer(request, "limit", 50, 1, 100)
                search = _param(request, "search", "").casefold()
                sort = _param(request, "sort", "")
                direction = _param(request, "direction", "asc")
                selected = _param(request, "selected")
                changed = _param(request, "changed", "0")
                if direction not in ("asc", "desc") or changed not in ("0", "1"):
                    raise HTTPError(400, "Invalid comparison options")
                if len(search) > 200:
                    raise HTTPError(400, "Search is too long")
                try:
                    current = live.at(revision=number)
                    baseline = live.at(revision=compare)
                except HistoryUnavailable:
                    raise HTTPError(404, "Revision unavailable") from None

                # Compare only redacted visible fields, never reveal hidden
                # values or whether a redacted secret changed.
                def visible(snapshot):
                    return {r.id: _redact(asdict(r)) for r in snapshot.all(model)}

                old, new = visible(baseline), visible(current)
                fields = dict.fromkeys(
                    name for definition in self.app._definitions.values()
                    if model is None or definition.name == model
                    for name in definition.defaults
                )
                rows = []
                for key in sorted(old.keys() | new.keys()):
                    a, b = old.get(key), new.get(key)
                    previous = a["fields"] if a else {}
                    present = b["fields"] if b else {}
                    fields.update(dict.fromkeys(previous))
                    fields.update(dict.fromkeys(present))
                    differences = sorted(
                        field for field in previous.keys() | present.keys()
                        if field not in previous or field not in present
                        or not _same_value(previous[field], present[field])
                    )
                    status = ("created" if a is None else "deleted" if b is None
                              else "updated" if differences or a["model"] != b["model"]
                              else "unchanged")
                    rows.append({"id": key, "model": (b or a)["model"], "before": a,
                                 "after": b, "status": status,
                                 "changed_fields": differences})
                counts = {status: sum(r["status"] == status for r in rows)
                          for status in ("created", "updated", "deleted", "unchanged")}
                detail = next((r for r in rows if r["id"] == selected), None)
                if changed == "1":
                    rows = [r for r in rows if r["status"] != "unchanged"]
                if search:
                    rows = [r for r in rows if search in
                            json.dumps(r, ensure_ascii=False, sort_keys=True).casefold()]
                if sort:
                    if sort not in fields:
                        raise HTTPError(400, "Unknown sort field")
                    def sort_key(row):
                        data = (row["after"] or row["before"])["fields"]
                        value = data.get(sort)
                        if sort not in data or value is None:
                            return (0, 0)
                        if type(value) is bool:
                            return (1, value)
                        if type(value) in (int, float):
                            return (2, value)
                        if type(value) is str:
                            return (3, value.casefold())
                        return (4, json.dumps(value, sort_keys=True, ensure_ascii=False))
                    rows.sort(key=sort_key, reverse=direction == "desc")
                # Keep a valid page when filtering or switching revisions.
                if offset >= len(rows):
                    offset = ((len(rows) - 1) // limit) * limit if rows else 0
                # Keep the ruler legible for long histories. Include endpoints,
                # and show every revision when there are at most 12 intervals.
                intervals = min(live.revision, 12)
                ticks = [i * live.revision // intervals for i in range(intervals + 1)] if intervals else [0]
                history = {r: live._commit_at(r) for r in set(ticks + [number]) if r}
                def tick(revision):
                    action = history[revision].action_id if revision else "Initial state"
                    kind = ("initial" if not revision else
                            "action" if action.startswith("action:") else
                            "scenario" if action == "scenario.commit" else
                            "correction" if action == "correction.apply" else
                            "scheduler" if action.startswith("scheduler.") else "other")
                    if revision and kind == "action" and "schedule" in history[revision].inputs:
                        kind = "scheduler"
                    return {"revision": revision, "action": action, "kind": kind}
                return {"revision": number, "compare": compare, "head": live.revision,
                        "action": history[number].action_id if number else "Initial state",
                        "ticks": [tick(revision) for revision in ticks],
                        "selected_kind": tick(number)["kind"],
                        "fields": list(fields), "counts": counts, "total": len(rows),
                        "offset": offset, "limit": limit, "rows": rows[offset:offset+limit],
                        "selected": detail}

        @self.web.route("GET", "/api/replay")
        def replay_preview(request):
            _query(request, "revision")
            with self._read() as live:
                number = _integer(request, "revision", live.revision, 1)
                return self._replay_preview(live, number)

        @self.web.route("POST", "/api/replay")
        def replay_verify(request):
            _query(request)
            if not self.replay_enabled:
                raise HTTPError(403, "Replay is disabled; restart Studio with explicit replay permission")
            body = request.json
            if type(body) is not dict or body.keys() != {"revision"} or type(body["revision"]) is not int:
                raise HTTPError(400, "Expected integer revision")
            with self._read() as live:
                number = body["revision"]
                preview = self._replay_preview(live, number)
                if not preview["eligible"]:
                    raise HTTPError(409, "Revision is not a recorded registered action")
                if not preview["version_available"]:
                    raise HTTPError(409, "Original action version is unavailable")
                head = live.revision
                detail = None
                outcome = "verified"
                try:
                    with self.app.log.operation(mode="REPLAY", target=live,
                            action="replay.verify", kind="verification"):
                        detail = replay_action(self.app, number, inspection=True)
                except ReplayMismatch as exc:
                    detail = getattr(exc, "inspection", None)
                    outcome = "mismatch" if detail is not None else "failed"
                except (ReplayUnavailable, VersionUnavailable):
                    raise HTTPError(409, "Recorded action is no longer available") from None
                if live.revision != head:
                    raise HTTPError(409, "Live revision changed; verification cannot be reported")
                if live._storage is not None:
                    try:
                        live._storage.check_head(head)
                    except StorageConflict:
                        raise HTTPError(409, "Application history changed; reopen Studio") from None
                return {**preview, "outcome": outcome, "verified": outcome == "verified",
                        "head_after": live.revision,
                        "checks": detail["checks"] if detail else [],
                        "actual": _redact(detail["actual"]) if detail else None}

        @self.web.route("GET", "/api/scenario")
        def scenario_detail(request):
            _query(request)
            with self._read() as live:
                return self._scenario_detail(live)

        @self.web.route("GET", "/api/scenario/actions")
        def scenario_actions(request):
            _query(request)
            with self._read():
                items = []
                for (name, version), callback in sorted(self.app._actions.items()):
                    try:
                        params = list(signature(callback).parameters.values())[1:]
                        fields = [{"name": p.name, "kind": p.kind.name,
                                   "required": p.default is p.empty}
                                  for p in params]
                    except (TypeError, ValueError):
                        fields = []
                    items.append({"name": name, "version": version, "parameters": fields})
                return items

        @self.web.route("GET", "/api/scenario/records")
        def scenario_records(request):
            _query(request, "offset", "limit")
            with self._read():
                if self._scenario is None:
                    raise HTTPError(404, "No active scenario")
                offset = _integer(request, "offset", 0)
                limit = _integer(request, "limit", 50, 1, 100)
                rows = sorted(self._scenario._target.at().all(), key=lambda r: (r.model, r.id))
                return {"total": len(rows), "offset": offset,
                        "records": [_redact(asdict(r)) for r in rows[offset:offset+limit]]}

        @self.web.route("POST", "/api/scenario/new")
        def scenario_new(request):
            body = self._scenario_body(request, {"base"})
            with self._read() as live:
                if self._scenario is not None:
                    raise HTTPError(409, "Discard or apply the active scenario first")
                if type(body["base"]) is not int or not 0 <= body["base"] <= live.revision:
                    raise HTTPError(400, "Invalid base revision")
                self._scenario = self.app.fork(revision=body["base"])
                return self._scenario_detail(live)

        @self.web.route("POST", "/api/scenario/run")
        def scenario_run(request):
            body = self._scenario_body(request, {"id", "revision", "name", "version", "arguments"})
            with self._read() as live:
                branch = self._scenario_match(body)
                if (type(body["name"]) is not str or type(body["version"]) is not str
                        or type(body["arguments"]) is not dict):
                    raise HTTPError(400, "Expected action name, version and JSON argument object")
                if branch._target.revision >= 100:
                    raise HTTPError(409, "Scenario action limit reached")
                try:
                    branch.run(body["name"], body["version"], **body["arguments"])
                except VersionUnavailable:
                    raise HTTPError(409, "Action version unavailable") from None
                except Exception:
                    raise HTTPError(400, "Scenario action failed; inspect diagnostics") from None
                return self._scenario_detail(live)

        @self.web.route("POST", "/api/scenario/discard")
        def scenario_discard(request):
            body = self._scenario_body(request, {"id", "revision"})
            with self._read() as live:
                self._scenario_match(body).discard()
                self._scenario = None
                return self._scenario_detail(live)

        @self.web.route("POST", "/api/scenario/apply")
        def scenario_apply(request):
            body = self._scenario_body(request, {"id", "revision", "confirm"})
            if not self.allow_apply:
                raise HTTPError(403, "Scenario application is disabled")
            if body["confirm"] is not True:
                raise HTTPError(400, "Explicit confirmation required")
            with self._read() as live:
                branch = self._scenario_match(body)
                if not branch._target.revision:
                    raise HTTPError(409, "Run an action before applying")
                try:
                    revision = branch.commit()
                except (RevisionConflict, StorageConflict, EffectNotAllowed):
                    raise HTTPError(409, "Scenario is stale or contains effect intents") from None
                except ValidationError:
                    raise HTTPError(400, "Scenario application failed validation") from None
                self._scenario = None
                return {**self._scenario_detail(live), "applied_revision": revision}

        @self.web.route("GET", "/api/correction")
        def correction_detail(request):
            _query(request)
            with self._read() as live:
                return self._correction_detail(live)

        @self.web.route("GET", "/api/correction/preflight")
        def correction_preflight(request):
            _query(request, "revision")
            with self._read() as live:
                return self._correction_preflight(live, _integer(request, "revision", live.revision, 1))

        @self.web.route("POST", "/api/correction/preview")
        def correction_preview(request):
            body = self._correction_body(request,
                {"revision", "head", "model", "record_id", "changes", "reason", "actor"})
            with self._read() as live:
                if self._correction is not None:
                    raise HTTPError(409, "Discard or apply the active correction first")
                if type(body["head"]) is not int or body["head"] != live.revision:
                    raise HTTPError(409, "Live history changed; reload the target")
                if (type(body["revision"]) is not int
                        or not 1 <= body["revision"] <= live.revision
                        or type(body["model"]) is not str
                        or body["model"] not in self.app._definitions
                        or type(body["record_id"]) is not str
                        or type(body["changes"]) is not dict or not body["changes"]
                        or any(type(body[k]) is not str or not body[k].strip()
                               for k in ("reason", "actor"))):
                    raise HTTPError(400, "Invalid correction target, patch, reason or actor")
                preflight = self._correction_preflight(live, body["revision"])
                if preflight["blockers"]:
                    raise HTTPError(409, "Unsupported correction history; inspect preflight")
                try:
                    self._correction = self.app.correct(
                        revision=body["revision"], model=self.app._definitions[body["model"]],
                        record_id=body["record_id"], changes=body["changes"],
                        reason=body["reason"].strip(), actor=body["actor"].strip())
                except (CorrectionUnavailable, ReplayMismatch, VersionUnavailable, ReplayUnavailable):
                    raise HTTPError(409, "Correction cannot reproduce history or propagate the patch") from None
                except (ValidationError, HistoryUnavailable, LookupError):
                    raise HTTPError(400, "Correction target or patch failed validation") from None
                return self._correction_detail(live)

        @self.web.route("POST", "/api/correction/discard")
        def correction_discard(request):
            body = self._correction_body(request, {"id"})
            with self._read() as live:
                self._correction_match(body).discard()
                self._correction = None
                return self._correction_detail(live)

        @self.web.route("POST", "/api/correction/apply")
        def correction_apply(request):
            body = self._correction_body(request, {"id", "confirm"})
            if not self.allow_apply:
                raise HTTPError(403, "Correction application is disabled")
            if body["confirm"] is not True:
                raise HTTPError(400, "Explicit confirmation required")
            with self._read() as live:
                plan = self._correction_match(body)
                try:
                    revision = plan.commit()
                except (RevisionConflict, StorageConflict, EffectNotAllowed):
                    raise HTTPError(409, "Correction is stale or requires effect review") from None
                except ValidationError:
                    raise HTTPError(400, "Correction application failed validation") from None
                self._correction = None
                return {**self._correction_detail(live), "applied_revision": revision}

        @self.web.route("GET", "/api/schedules")
        def schedules(request):
            _query(request)
            with self._read():
                return [{"id": s.id, "name": s.name, "version": s.version,
                         "status": s.status, "next_at": s.next_at.isoformat() if s.next_at else None,
                         "every_seconds": s.every_seconds} for s in self.app.schedules()]

        @self.web.route("GET", "/api/scheduler")
        def scheduler_state(request):
            _query(request)
            with self._read() as live:
                return self._scheduler_state(live)

        @self.web.route("POST", "/api/scheduler/add")
        def scheduler_add(request):
            body = self._scheduler_body(request, {"head", "confirm", "name", "version",
                "arguments", "delay_seconds", "every_seconds"}, write=True)
            with self._read() as live:
                self._scheduler_head(live, body)
                delay = self._scheduler_int(body["delay_seconds"], 0, 365 * 86400)
                every = body["every_seconds"]
                if every is not None:
                    every = timedelta(seconds=self._scheduler_int(every, 1, 365 * 86400))
                if (type(body["name"]) is not str or type(body["version"]) is not str
                        or type(body["arguments"]) is not dict):
                    raise HTTPError(400, "Invalid action or arguments")
                callback = self.app._actions.get((body["name"], body["version"]))
                if callback is None:
                    raise HTTPError(409, "Action version unavailable")
                try:
                    signature(callback).bind(None, **body["arguments"])
                except TypeError:
                    raise HTTPError(400, "Arguments do not match action parameters") from None
                except ValueError:
                    pass  # Some trusted callables have no inspectable signature.
                try:
                    self.app.schedule(body["name"], version=body["version"],
                        at=_utc(live._clock()) + timedelta(seconds=delay), every=every,
                        inputs=body["arguments"])
                except (ValidationError, OverflowError):
                    raise HTTPError(400, "Schedule creation failed validation") from None
                return self._scheduler_state(live)

        @self.web.route("POST", "/api/scheduler/cancel")
        def scheduler_cancel(request):
            body = self._scheduler_body(request, {"head", "confirm", "id"}, write=True)
            with self._read() as live:
                self._scheduler_head(live, body)
                if type(body["id"]) is not str:
                    raise HTTPError(400, "Invalid schedule identity")
                try:
                    self.app.cancel_schedule(body["id"])
                except ValidationError:
                    raise HTTPError(409, "Schedule is not active") from None
                return self._scheduler_state(live)

        @self.web.route("POST", "/api/scheduler/preview")
        def scheduler_preview(request):
            body = self._scheduler_body(request, {"head", "horizon_seconds", "limit"})
            with self._read() as live:
                self._scheduler_head(live, body)
                seconds = self._scheduler_int(body["horizon_seconds"], 1, 365 * 86400)
                limit = self._scheduler_int(body["limit"], 1, 100)
                floor = _utc(live._clock())
                if live.revision:
                    floor = max(floor, live._commit_at(live.revision).recorded_at)
                try:
                    horizon = floor + timedelta(seconds=seconds)
                    preview = self.app.simulate_schedule(until=horizon, limit=limit)
                except Exception:
                    raise HTTPError(400, "Schedule preview failed; inspect diagnostics") from None
                diff = preview.diff
                return {"head": live.revision, "until": horizon.isoformat(),
                        "truncated": preview.truncated, "runs": self._scheduler_runs(preview.runs),
                        "created": [self._scenario_visible_diff(r) for r in diff.created],
                        "updated": [self._scenario_visible_diff(r) for r in diff.updated],
                        "deleted": [self._scenario_visible_diff(r) for r in diff.deleted],
                        "effects": len(diff.effect_intents)}

        @self.web.route("POST", "/api/scheduler/run")
        def scheduler_run(request):
            body = self._scheduler_body(request, {"head", "confirm", "limit"}, write=True)
            with self._read() as live:
                self._scheduler_head(live, body)
                limit = self._scheduler_int(body["limit"], 1, 100)
                before = live.revision
                try:
                    runs = self.app.run_due(limit=limit)
                    failed = False
                except Exception:
                    # Earlier occurrences may already be durable. Never retry
                    # automatically or imply the entire batch was rolled back.
                    runs = ()
                    failed = True
                return {**self._scheduler_state(live), "runs": self._scheduler_runs(runs),
                        "failed": failed, "committed": live.revision - before,
                        "previous_head": before}

        @self.web.route("GET", "/api/diagnostics/operations")
        def diagnostic_operations(request):
            _query(request, "mode", "level", "outcome", "search", "before", "limit")
            mode = _param(request, "mode", "")
            level = _param(request, "level", "")
            outcome = _param(request, "outcome", "")
            search = _param(request, "search", "").casefold()
            limit = _integer(request, "limit", 25, 1, 100)
            before = _integer(request, "before", None, 1)
            if (mode not in ("", "LIVE", "REPLAY", "SIMULATE", "CORRECT")
                    or level not in ("", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
                    or outcome not in ("", "success", "failure", "unknown", "message")
                    or len(search) > 200):
                raise HTTPError(400, "Invalid diagnostic filter")
            with self._read() as live:
                logger = self.app.log
                with logger._lock:
                    records = logger.records()
                    dropped = logger.dropped
                groups = {}
                for row in records:
                    key = row.get("operation_id") or "message:" + str(row["sequence"])
                    groups.setdefault(key, []).append(row)
                items = []
                counts = dict.fromkeys(("success", "failure", "unknown", "message"), 0)
                for key, rows in groups.items():
                    last = rows[-1]
                    scoped = "operation_id" in last
                    terminal = next((r for r in reversed(rows)
                                     if r["event"] in ("operation.success", "operation.failure")), None)
                    state = (terminal["event"].split(".")[1] if terminal
                             else "unknown" if scoped else "message")
                    counts[state] += 1
                    if mode and last["mode"] != mode:
                        continue
                    if level and not any(r["level"] == level for r in rows):
                        continue
                    if outcome and state != outcome:
                        continue
                    if search and not any(search in json.dumps(r, ensure_ascii=False).casefold()
                                          for r in rows):
                        continue
                    if before is not None and last["sequence"] >= before:
                        continue
                    fields = terminal["fields"] if terminal else {}
                    revision = fields.get("revision")
                    # Branch-local revisions never link to a live revision.
                    live_revision = (revision if last["timeline_id"] == live.id
                                     and type(revision) is int and 1 <= revision <= live.revision
                                     else None)
                    items.append({"id": key, "operation_id": last.get("operation_id"),
                                  "parent_operation_id": last.get("parent_operation_id"),
                                  "sequence": last["sequence"], "timestamp": last["timestamp"],
                                  "mode": last["mode"], "action": last.get("action"),
                                  "version": last.get("version"), "kind": last.get("kind"),
                                  "outcome": state, "message": last["message"],
                                  "timeline_id": last["timeline_id"],
                                  "base_revision": last.get("base_revision"),
                                  "revision": revision, "live_revision": live_revision,
                                  "duration_ms": fields.get("duration_ms"),
                                  "error_type": fields.get("error_type"),
                                  "record_count": len(rows),
                                  "levels": sorted({r["level"] for r in rows})})
                items.sort(key=lambda item: item["sequence"], reverse=True)
                page = items[:limit]
                return {"head": live.revision, "retained": len(records), "dropped": dropped,
                        "counts": counts, "items": page,
                        "next_before": page[-1]["sequence"] if len(items) > limit else None}

        @self.web.route("GET", "/api/diagnostics/detail")
        def diagnostic_detail(request):
            _query(request, "id", "after", "limit")
            key = _param(request, "id", "")
            if not key or len(key) > 128:
                raise HTTPError(400, "Invalid diagnostic identity")
            after = _integer(request, "after", 0)
            limit = _integer(request, "limit", 100, 1, 100)
            with self._read():
                rows = [r for r in self.app.log.records()
                        if (r.get("operation_id") or "message:" + str(r["sequence"])) == key]
                if not rows:
                    raise HTTPError(404, "Diagnostic record no longer retained")
                remaining = [r for r in rows if r["sequence"] > after]
                page = remaining[:limit]
                return {"id": key, "total": len(rows), "items": page,
                        "next_after": page[-1]["sequence"] if len(remaining) > limit else None}

        @self.web.route("GET", "/api/diagnostics")
        def diagnostics(request):
            _query(request, "limit")
            limit = _integer(request, "limit", 50, 1, 100)
            with self._read():
                return {"dropped": self.app.log.dropped,
                        "items": list(reversed(self.app.log.records()[-limit:]))}

    def serve(self, *, port=8765):
        # Deliberately no session/startup hooks: inspection does not start the
        # normal application or expose its web routes.
        with self.web.server(port=port) as server:
            print(f"RTNQ Studio: http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


def load_project(directory):
    """Execute trusted entry as a module, not __main__; use explicit factory if present."""
    from .cli import check_project, ProjectError

    root, _ = check_project(directory)
    spec = util.spec_from_file_location("_rtnq_studio_project", root / "app.py")
    module = util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    factory = getattr(module, "studio_app", None)
    if factory is not None:
        if not callable(factory):
            raise ProjectError("studio_app must be a synchronous zero-argument factory")
        app = factory()
    else:
        app = getattr(module, "app", None)
    if not isinstance(app, App):
        # Avoid unawaited coroutine warnings for an invalid async factory.
        from inspect import iscoroutine
        if iscoroutine(app):
            app.close()
        raise ProjectError("Export an RTNQ App as app or return one from studio_app()")
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="RTNQ Studio local inspection")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--inspect", action="store_true", help="Load trusted project and print inspection summary")
    parser.add_argument("--enable-replay", action="store_true", help="Allow explicit isolated replay of trusted actions")
    parser.add_argument("--enable-scenarios", action="store_true")
    parser.add_argument("--enable-corrections", action="store_true")
    parser.add_argument("--enable-scheduler", action="store_true")
    parser.add_argument("--allow-apply", action="store_true", help="Permit applying enabled workspaces to live history")
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.port <= 65535:
            raise ValidationError("Invalid Studio port")
        studio = Studio(load_project(Path.cwd()), enable_replay=args.enable_replay,
                        enable_scenarios=args.enable_scenarios, enable_corrections=args.enable_corrections,
                        enable_scheduler=args.enable_scheduler, allow_apply=args.allow_apply)
        if args.inspect:
            print("STUDIO INSPECT: " + json.dumps(studio.overview(), ensure_ascii=True))
        else:
            studio.serve(port=args.port)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Project initialization can contain sensitive data in error messages.
        print(f"rtnq studio: {type(exc).__name__}: unable to load or inspect trusted project", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
