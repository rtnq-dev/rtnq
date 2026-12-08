"""Cooperative UTC scheduler backed by the existing atomic commit log."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import re
from uuid import uuid4

from .replay import _PREFIX, _lookup, execute_action
from .timeline import TransactionError, ValidationError, _clone, _utc


class ScheduleError(ValidationError):
    """Invalid schedule, operation or journal metadata."""


@dataclass(frozen=True)
class Schedule:
    id: str
    name: str
    version: str
    inputs: dict
    next_at: datetime | None
    every_seconds: int | None
    status: str = "active"


@dataclass(frozen=True)
class ScheduledRun:
    schedule_id: str
    due_at: datetime
    executed_at: datetime
    revision: int
    result: object


@dataclass(frozen=True)
class SchedulePreview:
    runs: tuple
    state: object
    diff: object
    truncated: bool


def _interval(value):
    if value is None:
        return None
    if isinstance(value, timedelta):
        seconds = value.days * 86400 + value.seconds
        if value.microseconds or seconds <= 0:
            raise ScheduleError("Intervals must be positive whole seconds")
        return seconds
    if type(value) is str:
        match = re.fullmatch(r"([1-9][0-9]{0,8}) (second|minute|hour|day)s?", value)
        if match:
            return int(match[1]) * {"second": 1, "minute": 60, "hour": 3600, "day": 86400}[match[2]]
    raise ScheduleError("Use a positive whole-second timedelta or e.g. '1 day'")


def _advance(item):
    if item.every_seconds is None:
        return replace(item, next_at=None, status="completed")
    try:
        return replace(item, next_at=item.next_at + timedelta(seconds=item.every_seconds))
    except OverflowError as exc:
        raise ScheduleError("Next occurrence exceeds the supported datetime range") from exc


def _due(items, cutoff):
    return min((s for s in items.values() if s.status == "active" and s.next_at <= cutoff),
               key=lambda s: (s.next_at, s.id), default=None)


def _limit(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise ScheduleError("limit must be an integer from 1 to 1000")


class Scheduler:
    def __init__(self, app):
        self.app = app
        # Derived projection only; the committed journal remains authoritative.
        self._projected_revision = 0
        self._projected_items = {}

    def _idle(self):
        live = self.app.timeline
        if live._active or live._scenario_active:
            raise TransactionError("Scheduler operations require an idle timeline")
        if live._storage is not None:
            live._storage.check_head(live.revision)

    def _items(self):
        live = self.app.timeline
        # All callers hold the live lock and have checked the persisted head.
        # Read runtime-owned commits without exposing mutable journal data.
        # Stage the new projection; publish only after the entire suffix passes.
        items = dict(self._projected_items)
        head = live.revision
        for commit in live._commits[self._projected_revision:head]:
            data = commit.inputs
            if commit.action_id == "scheduler.add":
                item = Schedule(data["id"], data["name"], data["version"],
                                _clone(data["arguments"]),
                                _utc(datetime.fromisoformat(data["at"])),
                                data["every_seconds"])
                if item.id in items:
                    raise ScheduleError("Duplicate schedule identity")
                items[item.id] = item
            elif commit.action_id == "scheduler.cancel":
                item = items.get(data["id"])
                if item is None or item.status != "active":
                    raise ScheduleError("Invalid cancellation in schedule journal")
                items[item.id] = replace(item, next_at=None, status="cancelled")
            elif commit.action_id.startswith(_PREFIX) and "schedule" in data:
                meta = data["schedule"]
                item = items.get(meta["id"])
                if (item is None or item.status != "active"
                        or item.next_at.isoformat() != meta["due_at"]
                        or commit.action_id != _PREFIX + item.name
                        or commit.action_version != item.version
                        or commit.recorded_at < item.next_at):
                    raise ScheduleError("Invalid occurrence in schedule journal")
                items[item.id] = _advance(item)
        self._projected_items = items
        self._projected_revision = head
        # Run/simulate may replace entries in their local working map.
        return dict(items)

    def list(self):
        with self.app.timeline._lock:
            self._idle()
            # Schedule.inputs is mutable despite the frozen dataclass.
            return tuple(replace(item, inputs=_clone(item.inputs))
                         for item in sorted(self._items().values(), key=lambda s: s.id))

    def add(self, name, version, at, every, inputs):
        live = self.app.timeline
        with live._lock:
            self._idle()
            _lookup(self.app, name, version)
            seconds = _interval(every)
            arguments = _clone({} if inputs is None else inputs)
            if type(arguments) is not dict:
                raise ScheduleError("Schedule inputs must be a string-keyed map")
            if type(at) is str:
                if seconds != 86400 or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at):
                    raise ScheduleError("HH:MM is supported only for daily UTC schedules")
                now = _utc(live._clock())
                hour, minute = map(int, at.split(":"))
                at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if at <= now:
                    at += timedelta(days=1)
            else:
                at = _utc(at)
            item = Schedule(str(uuid4()), name, version, arguments, at, seconds)
            # Verify that even the first recurring successor is representable.
            _advance(item)
            with live.transaction(action="scheduler.add", inputs={
                "id": item.id, "name": name, "version": version,
                "arguments": arguments, "at": at.isoformat(), "every_seconds": seconds,
            }) as tx:
                tx._force_commit = True
            return item

    def cancel(self, schedule_id):
        live = self.app.timeline
        with live._lock:
            self._idle()
            item = self._items().get(schedule_id)
            if item is None or item.status != "active":
                raise ScheduleError("Unknown or inactive schedule")
            with live.transaction(action="scheduler.cancel", inputs={"id": schedule_id}) as tx:
                tx._force_commit = True

    def _run(self, view, item, stamp):
        successor = _advance(item)
        result = execute_action(view, item.name, item.version, item.inputs,
                                scheduled={"id": item.id, "due_at": item.next_at.isoformat()},
                                action_time=stamp)
        run = ScheduledRun(item.id, item.next_at, stamp, view._target.revision, result)
        return run, successor

    def run_due(self, *, limit):
        _limit(limit)
        live = self.app.timeline
        with live._lock:
            self._idle()
            cutoff = _utc(live._clock())
            if live._commits and cutoff < live._commits[-1].recorded_at:
                raise ScheduleError("Scheduler clock moved backwards")
            items = self._items()
            runs = []
            for _ in range(limit):
                item = _due(items, cutoff)
                if item is None:
                    break
                run, items[item.id] = self._run(self.app, item, cutoff)
                runs.append(run)
            return tuple(runs)

    def simulate(self, until, *, limit):
        _limit(limit)
        live = self.app.timeline
        with live._lock:
            self._idle()
            horizon = _utc(until)
            floor = _utc(live._clock())
            if live._commits:
                floor = max(floor, live._commits[-1].recorded_at)
            if horizon < floor:
                raise ScheduleError("Simulation horizon precedes the current logical time")
            items = self._items()
            branch = self.app.fork(clock=lambda: floor)
            runs = []
            try:
                for _ in range(limit):
                    item = _due(items, horizon)
                    if item is None:
                        break
                    run, items[item.id] = self._run(branch, item, max(floor, item.next_at))
                    runs.append(run)
                return SchedulePreview(tuple(runs), branch.at(), branch.compare(),
                                       _due(items, horizon) is not None)
            finally:
                branch.discard()
