"""Deterministic integration checks for concurrency and temporal boundaries."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event

from rtnq import (
    App, EffectNotAllowed, ReplayMismatch, RevisionConflict, RuleViolation,
    StorageConflict, Timeline, TransactionError, model, require,
)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)
TIMEOUT = 10


class CorrectnessTests(unittest.TestCase):
    def test_competing_sales_preserve_stock_and_order_atomicity(self):
        for persistent in (False, True):
            with self.subTest(persistent=persistent), TemporaryDirectory() as folder:
                database = Path(folder) / "store.sqlite3" if persistent else None
                app = App("Store", database=database, clock=lambda: STAMP)
                Product = model("Product", stock=1)
                Order = model("Order", customer="", product_id="")
                app.register(Product)
                app.register(Order)
                p = app.create(Product)
                gate = Barrier(2)

                @app.action("sell", "1")
                def sell(ctx, customer):
                    item = ctx.get(Product, p.id)
                    require(item.stock > 0, "No stock")
                    item.stock -= 1
                    return ctx.create(Order, customer=customer, product_id=p.id).id

                def buyer(customer):
                    gate.wait(TIMEOUT)
                    try:
                        return app.run("sell", "1", customer=customer)
                    except RuleViolation:
                        return None

                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(buyer, name) for name in ("A", "B")]
                    results = [f.result(timeout=TIMEOUT) for f in futures]
                self.assertEqual(sum(r is not None for r in results), 1)
                self.assertEqual(p.stock, 0)
                self.assertEqual(app.query(Order).count(), 1)
                self.assertEqual(app.timeline.revision, 2)
                self.assertEqual(app.replay(revision=2).result,
                                 next(r for r in results if r is not None))
                if persistent:
                    reopened = Timeline(database=database)
                    self.assertEqual(reopened.history(), app.timeline.history())

    def test_split_read_write_can_lose_update_but_transactions_do_not(self):
        app = App("Counter", clock=lambda: STAMP)
        Counter = model("Counter", value=0)
        app.register(Counter)
        item = app.create(Counter)
        gate = Barrier(2)

        def split_increment():
            old = item.value
            gate.wait(TIMEOUT)
            item.value = old + 1

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(split_increment) for _ in range(2)]
            for future in futures:
                future.result(timeout=TIMEOUT)
        # The two independent reads both saw zero. This is a documented
        # limitation, not a promise that implicit assignments are atomic RMW.
        self.assertEqual(item.value, 1)
        gate = Barrier(2)

        def grouped_increment():
            gate.wait(TIMEOUT)
            with app.transaction():
                item.value += 1

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(grouped_increment) for _ in range(2)]
            for future in futures:
                future.result(timeout=TIMEOUT)
        self.assertEqual(item.value, 3)
        self.assertEqual(app.timeline.revision, 5)

    def test_sqlite_competing_commits_only_one_state_and_effect(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = Timeline(database=path, clock=lambda: STAMP)
            with first.transaction() as tx:
                record = tx.create("Counter", value=0)
            second = Timeline(database=path, clock=lambda: STAMP)
            gate = Barrier(2)

            def writer(live, value):
                try:
                    with live.transaction() as tx:
                        tx.update(record, value=value)
                        tx.effect("notify", value=value)
                        # Both handles stage against revision 1 before either
                        # attempts its SQLite append.
                        gate.wait(TIMEOUT)
                    return value
                except StorageConflict:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(writer, first, 10), pool.submit(writer, second, 20)]
                results = [f.result(timeout=TIMEOUT) for f in futures]
            self.assertEqual(sum(r is not None for r in results), 1)
            winner = next(r for r in results if r is not None)
            reopened = Timeline(database=path)
            self.assertEqual(reopened.revision, 2)
            self.assertEqual(reopened.at().get(record).fields["value"], winner)
            effect, = reopened.effects()
            self.assertEqual(effect.intent.payload, {"value": winner})
            self.assertEqual(effect.status, "pending")

    def test_reader_never_observes_rolled_back_transaction(self):
        live = Timeline(clock=lambda: STAMP)
        with live.transaction() as tx:
            record = tx.create("Counter", value=0)
        staged, reading, release = Event(), Event(), Event()

        def writer():
            with self.assertRaisesRegex(RuntimeError, "abort"):
                with live.transaction() as tx:
                    tx.update(record, value=99)
                    tx.effect("notify")
                    staged.set()
                    if not release.wait(TIMEOUT):
                        raise TimeoutError("reader coordination timed out")
                    raise RuntimeError("abort")

        def reader():
            reading.set()
            return live.at()

        with ThreadPoolExecutor(max_workers=2) as pool:
            writing = pool.submit(writer)
            try:
                self.assertTrue(staged.wait(TIMEOUT))
                pending = pool.submit(reader)
                self.assertTrue(reading.wait(TIMEOUT))
            finally:
                release.set()
            writing.result(timeout=TIMEOUT)
            snapshot = pending.result(timeout=TIMEOUT)
        self.assertEqual(snapshot.revision, 1)
        self.assertEqual(snapshot.get(record).fields["value"], 0)
        self.assertEqual(live.effects(), ())

    def test_transaction_handle_rejects_foreign_thread(self):
        live = Timeline(clock=lambda: STAMP)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with live.transaction() as tx:
                record = tx.create("Counter", value=0)
                future = pool.submit(tx.update, record, value=99)
                with self.assertRaises(TransactionError):
                    future.result(timeout=TIMEOUT)
                self.assertEqual(tx.get(record).fields["value"], 0)
        self.assertEqual(live.at().get(record).fields["value"], 0)

    def test_concurrent_branch_and_live_are_isolated(self):
        live = Timeline(clock=lambda: STAMP)
        with live.transaction() as tx:
            record = tx.create("Counter", value=0)
        branch = live.fork(clock=lambda: STAMP)
        gate = Barrier(2)

        def update(target, value, effect=False):
            gate.wait(TIMEOUT)
            with target.transaction() as tx:
                self.assertEqual(tx.get(record).fields["value"], 0)
                tx.update(record, value=value)
                if effect:
                    tx.effect("notify", value=value)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(update, branch, 100, True),
                       pool.submit(update, live, 10)]
            for future in futures:
                future.result(timeout=TIMEOUT)
        self.assertEqual(live.at().get(record).fields["value"], 10)
        self.assertEqual(branch.at().get(record).fields["value"], 100)
        self.assertEqual(live.effects(), ())
        self.assertEqual(len(branch.compare().effect_intents), 1)
        with self.assertRaises(RevisionConflict):
            branch.commit()
        branch.discard()

    def test_query_snapshot_retains_hypothetical_state_after_rollback(self):
        app = App("Counter", clock=lambda: STAMP)
        Counter = model("Counter", value=0)
        app.register(Counter)
        item = app.create(Counter)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with app.transaction():
                item.value = 7
                captured = app.query(Counter)
                raise RuntimeError("abort")
        self.assertEqual(captured.first().value, 7)
        self.assertEqual(app.query(Counter).first().value, 0)
        self.assertEqual(app.timeline.revision, 1)

    def test_replay_requires_business_configuration_as_recorded_input(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "rtnq.toml"
            path.write_text("[settings]\nrate = 2\n", encoding="utf-8")
            app = App("Pricing", clock=lambda: STAMP)
            app.config.load(path, environ={})

            @app.action("explicit", "1")
            def explicit(ctx, amount, rate):
                return amount * rate

            @app.action("implicit", "1")
            def implicit(ctx, amount):
                return amount * app.config.rate

            self.assertEqual(app.run("explicit", "1", amount=5, rate=app.config.rate), 10)
            self.assertEqual(app.run("implicit", "1", amount=5), 10)
            path.write_text("[settings]\nrate = 3\n", encoding="utf-8")
            app.config.load(path, environ={})
            self.assertEqual(app.replay(revision=1).result, 10)
            with self.assertRaises(ReplayMismatch):
                app.replay(revision=2)
            self.assertEqual(app.timeline.revision, 2)

    def test_scheduler_late_poll_and_preview_have_distinct_execution_times(self):
        now = STAMP
        app = App("Scheduler", clock=lambda: now)

        @app.action("report", "1")
        def report(ctx):
            return {"due": ctx.scheduled_for.isoformat(), "now": ctx.now.isoformat()}

        due = STAMP + timedelta(hours=1)
        app.schedule("report", version="1", at=due)
        preview = app.simulate_schedule(until=due)
        self.assertEqual(preview.runs[0].result, {"due": due.isoformat(), "now": due.isoformat()})
        now = STAMP + timedelta(hours=3)
        run, = app.run_due()
        self.assertEqual(run.result, {"due": due.isoformat(), "now": now.isoformat()})
        self.assertEqual(app.replay(revision=run.revision).result, run.result)

    def test_response_failure_does_not_rollback_and_request_key_prevents_duplicate_order(self):
        app = App("Store", clock=lambda: STAMP)
        Order = model("Order", request_key="")
        app.register(Order)

        @app.action("order", "1")
        def order(ctx, request_key):
            existing = ctx.query(Order).where(lambda row: row.request_key == request_key).first()
            if existing is not None:
                return existing.id
            return ctx.create(Order, request_key=request_key).id

        @app.post("/order")
        def broken(request):
            app.run("order", "1", request_key=request.json["key"])
            return object()  # Unsupported response after a successful commit.

        @app.post("/retry")
        def retry(request):
            return {"id": app.run("order", "1", request_key=request.json["key"])}

        body = b'{"key":"request-1"}'
        status, _, _ = app.web.dispatch("POST", "/order", body=body,
                                       content_type="application/json")
        self.assertEqual(status, 500)
        original = app.query(Order).first().id
        status, payload, _ = app.web.dispatch("POST", "/retry", body=body,
                                             content_type="application/json")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {"id": original})
        self.assertEqual(app.query(Order).count(), 1)
        # Application-level deduplication is explicit, not built into WebAdapter.
        self.assertEqual(app.timeline.revision, 2)


if __name__ == "__main__":
    unittest.main()
