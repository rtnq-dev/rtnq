"""Scheduler acceptance tests with injected clocks, no sleeps."""

import unittest
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (
    App, ScheduleError, StorageConflict, TransactionError, ValidationError,
    VersionUnavailable, CorrectionUnavailable, RuleViolation, model, require,
)


START = datetime(2026, 11, 29, 7, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.now = START
        self.Counter = model("Counter", value=0)

        @self.Counter.validate
        def valid(p):
            require(p.value >= 0)

        self.app = self.make()
        self.p = self.app.create(self.Counter)

    def make(self, database=None):
        app = App("Store", database=database, clock=lambda: self.now)
        app.register(self.Counter)

        @app.action("increment", "1")
        def increment(ctx, record_id, amount=1):
            p = ctx.get(self.Counter, record_id)
            p.value += amount
            return {"value": p.value, "due": ctx.scheduled_for.isoformat() if ctx.scheduled_for else None,
                    "now": ctx.now.isoformat()}
        return app

    def add(self, **kwargs):
        return self.app.schedule("increment", version="1", **{
            "at": START + HOUR, "inputs": {"record_id": self.p.id}, **kwargs})

    def test_one_shot_and_no_duplicates(self):
        job = self.add()
        self.assertEqual(self.app.run_due(), ())
        self.now += HOUR
        run, = self.app.run_due()
        self.assertEqual((run.schedule_id, run.due_at, run.executed_at), (job.id, self.now, self.now))
        self.assertEqual(run.result["value"], 1)
        self.assertEqual(self.app.schedules()[0].status, "completed")
        self.assertEqual(self.app.run_due(), ())
        self.assertEqual(self.app.replay(revision=run.revision).result, run.result)

    def test_recurring_catchup_and_limit(self):
        job = self.add(every="1 hour")
        self.now += 4 * HOUR
        runs = self.app.run_due(limit=2)
        self.assertEqual([r.due_at for r in runs], [START + HOUR, START + 2 * HOUR])
        self.assertEqual([r.executed_at for r in runs], [self.now] * 2)
        self.assertEqual(self.app.schedules()[0].next_at, START + 3 * HOUR)
        self.assertEqual(len(self.app.run_due()), 2)
        self.assertEqual(self.p.value, 4)
        self.assertEqual(self.app.schedules()[0].next_at, START + 5 * HOUR)

    def test_daily_utc_and_timezone_normalization(self):
        job = self.add(at="08:00", every="1 day")
        self.assertEqual(job.next_at, START + HOUR)
        other = self.add(at=datetime(2026, 11, 29, 9, tzinfo=timezone(HOUR)))
        self.assertEqual(other.next_at, job.next_at)
        self.now += HOUR
        next_day = self.add(at="08:00", every="1 day")
        self.assertEqual(next_day.next_at, START + HOUR + timedelta(days=1))

    def test_stable_order(self):
        jobs = [self.add(), self.add(), self.add(at=START)]
        self.now += HOUR
        runs = self.app.run_due()
        self.assertEqual([r.schedule_id for r in runs],
                         [jobs[2].id, *sorted(j.id for j in jobs[:2])])

    def test_cancel_audited(self):
        job = self.add()
        self.app.cancel_schedule(job.id)
        self.assertEqual(self.app.schedules()[0].status, "cancelled")
        self.assertEqual(self.app.timeline.history()[-1].action_id, "scheduler.cancel")
        self.now += HOUR
        self.assertEqual(self.app.run_due(), ())
        with self.assertRaises(ScheduleError):
            self.app.cancel_schedule(job.id)

    def test_failed_action_not_consumed(self):
        job = self.add(inputs={"record_id": self.p.id, "amount": -1})
        self.now += HOUR
        before = self.app.timeline.history()
        with self.assertRaises(RuleViolation):
            self.app.run_due()
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.schedules()[0].next_at, job.next_at)
        self.assertEqual(self.p.value, 0)
        self.app.cancel_schedule(job.id)

    def test_prior_success_survives_later_failure(self):
        self.add(at=START)
        self.add(inputs={"record_id": self.p.id, "amount": -2})
        self.now += HOUR
        with self.assertRaises(RuleViolation):
            self.app.run_due()
        self.assertEqual(self.p.value, 1)
        self.assertEqual(sorted(s.status for s in self.app.schedules()), ["active", "completed"])

    def test_simulation_future_state_and_time(self):
        self.add(every=HOUR)
        before = self.app.timeline.history()
        preview = self.app.simulate_schedule(until=START + 3 * HOUR)
        self.assertEqual(preview.state.get(self.Counter, self.p.id).value, 3)
        self.assertEqual([r.executed_at for r in preview.runs],
                         [START + i * HOUR for i in (1, 2, 3)])
        self.assertFalse(preview.truncated)
        self.assertEqual(self.p.value, 0)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.schedules()[0].next_at, START + HOUR)

    def test_preview_overdue_and_truncation(self):
        self.add(every=HOUR)
        self.now += 3 * HOUR
        preview = self.app.simulate_schedule(until=START + 4 * HOUR, limit=2)
        self.assertTrue(preview.truncated)
        self.assertEqual([r.executed_at for r in preview.runs], [self.now] * 2)
        self.assertEqual(self.p.value, 0)

    def test_effect_intents_preview_never_dispatch(self):
        calls = []
        self.app.register_effect("notify", calls.append)
        self.app.register_action("send", "1", lambda ctx: ctx.effect("notify", due=ctx.scheduled_for.isoformat()))
        self.app.schedule("send", version="1", at=START + HOUR)
        preview = self.app.simulate_schedule(until=START + HOUR)
        self.assertEqual(len(preview.diff.effect_intents), 1)
        self.assertEqual(self.app.timeline.effects(), ())
        self.now += HOUR
        run, = self.app.run_due()
        self.assertEqual(calls, [])
        self.assertEqual(self.app.replay(revision=run.revision).result, run.result)
        self.app.dispatch(run.result)
        self.assertEqual(len(calls), 1)

    def test_sqlite_reopen_and_stale_handle(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = self.make(path)
            p = first.create(self.Counter)
            job = first.schedule("increment", version="1", at=START + HOUR,
                                 every=HOUR, inputs={"record_id": p.id})
            stale = self.make(path)
            self.now += HOUR
            run, = first.run_due()
            with self.assertRaises(StorageConflict):
                stale.run_due()
            other = self.make(path)
            self.assertEqual(other.schedules()[0].id, job.id)
            self.assertEqual(other.schedules()[0].next_at, START + 2 * HOUR)
            self.assertEqual(other.run_due(), ())
            self.assertEqual(other.replay(revision=run.revision).result, run.result)
            self.now += HOUR
            self.assertEqual(len(other.run_due()), 1)
            self.assertEqual(other.get(self.Counter, p.id).value, 2)

    def test_missing_action_version_after_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = self.make(path)
            p = first.create(self.Counter)
            first.schedule("increment", version="1", at=START, inputs={"record_id": p.id})
            other = App("Store", database=path, clock=lambda: self.now)
            with self.assertRaises(VersionUnavailable):
                other.run_due()
            self.assertEqual(other.schedules()[0].status, "active")

    def test_input_copy_and_result_copy(self):
        args = {"record_id": self.p.id, "amount": 2}
        job = self.add(inputs=args)
        args["amount"] = 99
        job.inputs["amount"] = 88
        self.app.schedules()[0].inputs["amount"] = 77
        self.now += HOUR
        run, = self.app.run_due()
        run.result["value"] = 100
        self.assertEqual(self.p.value, 2)
        self.assertEqual(self.app.replay(revision=run.revision).result["value"], 2)

    def test_projection_incremental_and_detached(self):
        job = self.add(every=HOUR, inputs={"record_id": self.p.id, "amount": 2})
        self.assertEqual(self.app.schedules()[0].id, job.id)
        self.app.schedules()[0].inputs["amount"] = 999
        for _ in range(50):
            self.app.run("increment", "1", record_id=self.p.id)
        # Public detached history must not be copied by schedule projection.
        with patch.object(self.app.timeline, "history", side_effect=AssertionError("full history copied")):
            self.assertEqual(self.app.schedules()[0].inputs["amount"], 2)
            self.assertEqual(self.app.schedules()[0].next_at, START + HOUR)
            preview = self.app.simulate_schedule(until=START + 2 * HOUR)
            self.assertEqual(preview.state.get(self.Counter, self.p.id).value, 54)
            self.assertEqual(self.app.schedules()[0].next_at, START + HOUR)
            self.now += HOUR
            self.app.run_due()
            self.assertEqual(self.p.value, 52)
            self.assertEqual(self.app.schedules()[0].next_at, START + 2 * HOUR)
            self.app.cancel_schedule(job.id)
            self.assertEqual(self.app.schedules()[0].status, "cancelled")

    def test_warm_projection_rejects_stale_sqlite_handle(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = self.make(path)
            p = first.create(self.Counter)
            job = first.schedule("increment", version="1", at=START,
                                 inputs={"record_id": p.id})
            stale = self.make(path)
            self.assertEqual(stale.schedules()[0].status, "active")
            first.run_due()
            with self.assertRaises(StorageConflict):
                stale.schedules()
            reopened = self.make(path)
            self.assertEqual(reopened.schedules()[0].id, job.id)
            self.assertEqual(reopened.schedules()[0].status, "completed")

    def test_invalid_options_and_guard(self):
        for every in ("0 day", "1 month", timedelta(0), timedelta(microseconds=1), 1):
            with self.assertRaises(ScheduleError):
                self.add(every=every)
        with self.assertRaises(ValidationError):
            self.add(at=datetime(2026, 11, 29))
        with self.assertRaises(ScheduleError):
            self.add(at="08:00")
        with self.assertRaises(ScheduleError):
            self.app.run_due(limit=True)
        with self.assertRaises(ScheduleError):
            self.app.simulate_schedule(until=START - HOUR)
        with self.app.transaction():
            with self.assertRaises(TransactionError):
                self.add()
            with self.assertRaises(TransactionError):
                self.app.run_due()
        self.assertEqual(self.app.schedules(), ())

    def test_clock_regression(self):
        self.add()
        self.now -= HOUR
        with self.assertRaises(ScheduleError):
            self.app.run_due()

    def test_correction_rejects_schedule_metadata_suffix(self):
        self.add()
        with self.assertRaises(CorrectionUnavailable):
            self.app.correct(revision=1, model=self.Counter, record_id=self.p.id,
                             changes={"value": 1}, reason="Fix", actor="operator")

    def test_regular_action_scheduled_for_none(self):
        result = self.app.run("increment", "1", record_id=self.p.id)
        self.assertIsNone(result["due"])
        self.assertEqual(self.app.replay(revision=2).result, result)


if __name__ == "__main__":
    unittest.main()
