"""Acceptance tests for versioned action verification."""

import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (
    App, EffectNotAllowed, HistoryUnavailable, ReplayMismatch, ReplayUnavailable,
    TransactionError, UnsupportedValue, ValidationError, VersionUnavailable, model,
)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", price=0, quantity=0, created="")
        self.app = App("Store", clock=lambda: STAMP)
        self.app.register(self.Product)

    def register_sale(self, app, definition, version="1"):
        @app.action("sell", version)
        def sell(ctx, product_id, count):
            p = ctx.get(definition, product_id)
            p.quantity -= count
            return ctx.effect("notify", remaining=p.quantity)

    def test_live_and_replay_effects(self):
        self.register_sale(self.app, self.Product)
        p = self.app.create(self.Product, quantity=5)
        calls = []
        self.app.register_effect("notify", calls.append)
        intent = self.app.run("sell", "1", product_id=p.id, count=2)
        self.app.dispatch(intent)
        before = self.app.timeline.history()
        report = self.app.replay(revision=2)
        self.assertEqual((report.name, report.version, report.result), ("sell", "1", intent))
        self.assertEqual((report.changes_checked, report.effects_checked), (1, 1))
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(len(calls), 1)
        self.assertEqual(p.quantity, 3)
        self.assertEqual(self.app.timeline.effects()[0].status, "succeeded")

    def test_inspection_is_detached_from_history(self):
        from rtnq.replay import replay_action

        @self.app.action("nested", "1")
        def nested(ctx):
            ctx.effect("notify", payload={"items": [1, 2]})
            return {"items": [3, 4]}

        self.app.run("nested", "1")
        before = self.app.timeline.history()
        detail = replay_action(self.app, 1, inspection=True)
        detail["actual"]["result"]["items"].append(5)
        detail["actual"]["effects"][0]["payload"]["payload"]["items"].append(9)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.app.replay(revision=1).result, {"items": [3, 4]})

    def test_creation_identity_and_clock(self):
        @self.app.action("create", "1")
        def create(ctx, price):
            p = ctx.create(self.Product, price=price, created=ctx.now.isoformat())
            q = ctx.create(self.Product, price=price + 1)
            ctx.effect("notify", product=p.id, second=q.id)
            return [p.id, q.id, ctx.now.isoformat()]
        result = self.app.run("create", "1", price=100)
        report = self.app.replay(revision=1)
        self.assertEqual(report.result, result)
        self.assertEqual(result[2], STAMP.isoformat())
        self.assertEqual(self.app.timeline.revision, 1)
        self.assertEqual(len(self.app.all(self.Product)), 2)

    def test_original_clock_not_consumed_by_replay(self):
        times = iter((STAMP, STAMP + timedelta(seconds=1)))
        app = App("Clock", clock=lambda: next(times))
        app.register_action("time", "1", lambda ctx: ctx.now.isoformat())
        a = app.run("time", "1")
        self.assertEqual(app.replay(revision=1).result, a)
        b = app.run("time", "1")
        self.assertEqual(b, (STAMP + timedelta(seconds=1)).isoformat())

    def test_noop_return_is_recorded(self):
        self.app.register_action("sum", "1", lambda ctx, a, b: a + b)
        self.assertEqual(self.app.run("sum", "1", a=3, b=4), 7)
        self.assertEqual(self.app.timeline.revision, 1)
        self.assertEqual(self.app.replay(revision=1).result, 7)
        self.assertEqual(self.app.timeline.history()[0].changes, ())

    def test_exact_version(self):
        self.app.register_action("value", "1", lambda ctx: 10)
        self.app.register_action("value", "2", lambda ctx: 20)
        self.app.run("value", "1")
        self.app.run("value", "2")
        self.assertEqual(self.app.replay(revision=1).result, 10)
        self.assertEqual(self.app.replay(revision=2).result, 20)
        with self.assertRaises(VersionUnavailable):
            self.app.run("value", "3")
        with self.assertRaises(ValidationError):
            self.app.register_action("value", "1", lambda ctx: 99)

    def test_simulated_same_action(self):
        self.register_sale(self.app, self.Product)
        p = self.app.create(self.Product, quantity=5)
        branch = self.app.fork()
        result = branch.run("sell", "1", product_id=p.id, count=2)
        self.assertEqual(branch.get(self.Product, p.id).quantity, 3)
        self.assertEqual(branch.compare().effect_intents[0].id, result)
        self.assertEqual(p.quantity, 5)
        self.assertEqual(self.app.timeline.effects(), ())
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        branch.discard()

    def test_replay_uses_parent_not_current_state(self):
        self.register_sale(self.app, self.Product)
        p = self.app.create(self.Product, quantity=5)
        self.app.run("sell", "1", product_id=p.id, count=2)
        p.quantity = 100
        self.app.replay(revision=2)
        self.assertEqual(p.quantity, 100)
        self.assertEqual(self.app.timeline.revision, 3)

    def test_changed_logic_is_detected(self):
        state = {"delta": 1}
        @self.app.action("change", "1")
        def change(ctx, product_id):
            ctx.get(self.Product, product_id).quantity += state["delta"]
        p = self.app.create(self.Product)
        self.app.run("change", "1", product_id=p.id)
        state["delta"] = 2
        with self.assertRaisesRegex(ReplayMismatch, "ordered changes"):
            self.app.replay(revision=2)
        self.assertEqual(p.quantity, 1)
        self.assertEqual(self.app.timeline.revision, 2)

    def test_type_sensitive_return_mismatch(self):
        state = {"value": True}
        self.app.register_action("value", "1", lambda ctx: state["value"])
        self.app.run("value", "1")
        state["value"] = 1
        with self.assertRaisesRegex(ReplayMismatch, "return value"):
            self.app.replay(revision=1)

    def test_effect_payload_mismatch(self):
        state = {"value": 1}
        self.app.register_action("send", "1", lambda ctx: ctx.effect("notify", x=state["value"]))
        self.app.run("send", "1")
        state["value"] = 2
        with self.assertRaisesRegex(ReplayMismatch, "effect intents"):
            self.app.replay(revision=1)
        self.assertEqual(self.app.timeline.effects()[0].status, "pending")

    def test_extra_generated_identity_mismatch(self):
        state = {"count": 1}
        def create(ctx):
            for _ in range(state["count"]):
                ctx.create(self.Product)
        self.app.register_action("create", "1", create)
        self.app.run("create", "1")
        state["count"] = 2
        with self.assertRaises(ReplayMismatch):
            self.app.replay(revision=1)
        self.assertEqual(len(self.app.all(self.Product)), 1)

    def test_rollback_when_action_raises_or_returns_unsupported(self):
        p = self.app.create(self.Product)
        def bad(ctx):
            ctx.get(self.Product, p.id).price = 10
            ctx.effect("notify")
            raise RuntimeError("abort")
        self.app.register_action("bad", "1", bad)
        with self.assertRaises(RuntimeError):
            self.app.run("bad", "1")
        def invalid(ctx):
            ctx.get(self.Product, p.id).price = 20
            return object()
        self.app.register_action("invalid", "1", invalid)
        with self.assertRaises(UnsupportedValue):
            self.app.run("invalid", "1")
        self.assertEqual(p.price, 0)
        self.assertEqual(self.app.timeline.revision, 1)
        self.assertEqual(self.app.timeline.effects(), ())

    def test_detached_inputs_and_return(self):
        def process(ctx, values):
            values.append(2)
            return values
        self.app.register_action("process", "1", process)
        values = [1]
        result = self.app.run("process", "1", values=values)
        self.assertEqual(values, [1])
        result.append(3)
        self.assertEqual(self.app.timeline.history()[0].inputs,
                         {"arguments": {"values": [1]}, "result": [1, 2]})
        self.assertEqual(self.app.replay(revision=1).result, [1, 2])

    def test_context_closed_and_nested_run_rejected(self):
        contexts = []
        self.app.register_action("noop", "1", lambda ctx: None)
        def capture(ctx):
            contexts.append(ctx)
            with self.assertRaises(TransactionError):
                self.app.run("noop", "1")
        self.app.register_action("capture", "1", capture)
        self.app.run("capture", "1")
        with self.assertRaises(TransactionError):
            _ = contexts[0].now
        with self.assertRaises(TransactionError):
            contexts[0].create(self.Product)

    def test_manual_commit_and_invalid_revision(self):
        self.app.create(self.Product)
        with self.assertRaises(ReplayUnavailable):
            self.app.replay(revision=1)
        for value in (0, 2, True):
            with self.assertRaises(HistoryUnavailable):
                self.app.replay(revision=value)

    def test_replay_blocks_live_writes_through_same_root(self):
        p = self.app.create(self.Product)
        state = {"replay": False}
        def mutate(ctx):
            if state["replay"]:
                p.price = 99
            ctx.get(self.Product, p.id).price = 10
        self.app.register_action("change", "1", mutate)
        self.app.run("change", "1")
        state["replay"] = True
        with self.assertRaises(ReplayMismatch):
            self.app.replay(revision=2)
        self.assertEqual(p.price, 10)

    def test_sqlite_reopen_requires_registered_version(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path, clock=lambda: STAMP)
            first.register(self.Product)
            self.register_sale(first, self.Product)
            p = first.create(self.Product, quantity=5)
            intent = first.run("sell", "1", product_id=p.id, count=2)
            second = App("Store", database=path)
            second.register(self.Product)
            with self.assertRaises(VersionUnavailable):
                second.replay(revision=2)
            self.register_sale(second, self.Product, "2")
            with self.assertRaises(VersionUnavailable):
                second.replay(revision=2)
            self.register_sale(second, self.Product, "1")
            self.assertEqual(second.replay(revision=2).result, intent)
            self.assertEqual(second.timeline.effects()[0].status, "pending")
            self.assertEqual(second.timeline.revision, 2)

    def test_async_registration_and_result_rejected(self):
        async def async_action(ctx):
            return 1
        with self.assertRaises(ValidationError):
            self.app.register_action("async", "1", async_action)
        self.app.register_action("wrapper", "1", lambda ctx: async_action(ctx))
        with self.assertRaises(ValidationError):
            self.app.run("wrapper", "1")
        self.assertEqual(self.app.timeline.revision, 0)

    def test_scenario_action_registry_is_captured(self):
        branch = self.app.fork()
        self.app.register_action("new", "1", lambda ctx: 1)
        with self.assertRaises(VersionUnavailable):
            branch.run("new", "1")
        branch.discard()

    def test_delete_and_ordered_changes(self):
        p = self.app.create(self.Product)
        def operation(ctx, product_id):
            q = ctx.get(self.Product, product_id)
            q.price = 1
            q.price = 2
            ctx.delete(q)
        self.app.register_action("delete", "1", operation)
        self.app.run("delete", "1", product_id=p.id)
        report = self.app.replay(revision=2)
        self.assertEqual(report.changes_checked, 3)
        self.assertEqual(self.app.all(self.Product), ())


if __name__ == "__main__":
    unittest.main()
