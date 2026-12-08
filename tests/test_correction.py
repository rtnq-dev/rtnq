"""Acceptance tests for conservative historical correction and reconciliation."""

import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (
    App, CorrectionClosed, CorrectionUnavailable, EffectNotAllowed,
    HistoryUnavailable, ReplayMismatch, RevisionConflict, StorageConflict,
    TransactionError, ValidationError, VersionUnavailable, derived, model,
)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.Product = model("Product", price=100, quantity=5, revenue=0,
                             total=derived(lambda p: p.price * p.quantity))
        self.app = App("Store", clock=lambda: STAMP)
        self.register(self.app)
        self.p = self.app.create(self.Product)

    def register(self, app, version="1"):
        app.register(self.Product)

        @app.action("sale", version)
        def sell(ctx, product_id, count):
            p = ctx.get(self.Product, product_id)
            p.quantity -= count
            p.revenue += p.price * count
            return p.price * count

    def sell(self, count=2):
        return self.app.run("sale", "1", product_id=self.p.id, count=count)

    def plan(self, **options):
        return self.app.correct(**{
            "revision": 1, "model": self.Product, "record_id": self.p.id,
            "changes": {"price": 120}, "reason": "Incorrect price",
            "actor": "operator", **options,
        })

    def test_propagation_and_original_history(self):
        self.sell(2)
        self.sell(1)
        before = self.app.timeline.history()
        plan = self.plan()
        self.assertEqual(self.p.revenue, 300)
        self.assertEqual(self.p.price, 100)
        self.assertEqual(plan.at(revision=1).get(self.Product, self.p.id).price, 120)
        self.assertEqual(plan.at(revision=2).get(self.Product, self.p.id).revenue, 240)
        corrected = plan.at().get(self.Product, self.p.id)
        self.assertEqual((corrected.price, corrected.revenue, corrected.quantity, corrected.total),
                         (120, 360, 2, 240))
        report = plan.compare()
        self.assertEqual([s.original_result for s in report.steps], [200, 100])
        self.assertEqual([s.corrected_result for s in report.steps], [240, 120])
        self.assertFalse(report.requires_effect_review)
        self.assertEqual(report.updated[0].before.fields["revenue"], 300)
        self.assertEqual(report.updated[0].after.fields["revenue"], 360)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(plan.commit(), 4)
        self.assertEqual(self.p.revenue, 360)
        self.assertEqual(self.app.timeline.history()[:3], before)
        self.assertEqual(self.app.at(revision=2).get(self.Product, self.p.id).revenue, 200)
        commit = self.app.timeline.history()[-1]
        self.assertEqual(commit.action_id, "correction.apply")
        self.assertEqual(commit.inputs["correction_id"], plan.id)
        self.assertEqual(commit.inputs["target_commit_id"], before[0].commit_id)
        self.assertEqual(commit.inputs["replayed_revisions"], [2, 3])
        self.assertEqual(commit.inputs["actor"], "operator")
        self.assertEqual(commit.inputs["reason"], "Incorrect price")

    def test_discard_leaves_original(self):
        self.sell()
        before = self.app.timeline.history()
        plan = self.plan()
        plan.discard()
        self.assertEqual(plan.status, "discarded")
        self.assertEqual(self.app.timeline.history(), before)
        with self.assertRaises(CorrectionClosed):
            plan.commit()

    def test_stale_plan_rejected(self):
        plan = self.plan()
        self.sell()
        with self.assertRaises(RevisionConflict):
            plan.commit()
        self.assertEqual(plan.status, "open")
        self.assertEqual(self.p.price, 100)

    def test_preview_is_readonly_and_detached(self):
        patch = {"price": 120}
        plan = self.plan(changes=patch)
        patch["price"] = 999
        preview = plan.at().get(self.Product, self.p.id)
        with self.assertRaises(TransactionError):
            preview.price = 200
        plan.compare().updated[0].after.fields["price"] = 999
        plan.commit()
        self.assertEqual(self.p.price, 120)

    def test_closed_plan_operations(self):
        plan = self.plan()
        plan.commit()
        for call in (plan.at, plan.compare, plan.commit, plan.discard):
            with self.assertRaises(CorrectionClosed):
                call()

    def test_no_change_still_records_audit(self):
        plan = self.plan(changes={"price": 100})
        self.assertEqual(plan.compare().updated, ())
        self.assertEqual(plan.commit(), 2)
        self.assertEqual(self.app.timeline.history()[-1].changes, ())
        self.assertEqual(self.app.timeline.history()[-1].action_id, "correction.apply")

    def test_manual_suffix_rejected(self):
        self.p.quantity = 4
        before = self.app.timeline.history()
        with self.assertRaisesRegex(CorrectionUnavailable, "Revision 2"):
            self.plan()
        self.assertEqual(self.app.timeline.history(), before)

    def test_changed_original_logic_rejected(self):
        state = {"factor": 1}
        def change(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            p.revenue += p.price * state["factor"]
        self.app.register_action("change", "1", change)
        self.app.run("change", "1", product_id=self.p.id)
        state["factor"] = 2
        with self.assertRaises(ReplayMismatch):
            self.plan()
        self.assertEqual(self.p.revenue, 100)

    def test_corrected_execution_failure(self):
        def action(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            return 100 / p.price
        self.app.register_action("divide", "1", action)
        self.app.run("divide", "1", product_id=self.p.id)
        with self.assertRaisesRegex(CorrectionUnavailable, "revision 2"):
            self.plan(changes={"price": 0})
        self.assertEqual(self.p.price, 100)

    def test_effectful_suffix_preview_but_no_apply(self):
        calls = []
        self.app.register_effect("notify", calls.append)
        def notify(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            return ctx.effect("notify", price=p.price)
        self.app.register_action("notify", "1", notify)
        intent = self.app.run("notify", "1", product_id=self.p.id)
        self.app.dispatch(intent)
        plan = self.plan()
        report = plan.compare()
        self.assertTrue(report.requires_effect_review)
        self.assertEqual(report.steps[0].original_effects[0].payload, {"price": 100})
        self.assertEqual(report.steps[0].corrected_effects[0].payload, {"price": 120})
        report.steps[0].corrected_effects[0].payload["price"] = -1
        report.steps[0].original_effects[0].payload["price"] = -1
        self.assertEqual(plan.compare().steps[0].corrected_effects[0].payload, {"price": 120})
        self.assertEqual(self.app.timeline.effects()[0].intent.payload, {"price": 100})
        with self.assertRaises(EffectNotAllowed):
            plan.commit()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.app.timeline.effects()[0].status, "succeeded")
        self.assertEqual(self.p.price, 100)

    def test_effect_at_target_blocks_application(self):
        with self.app.transaction():
            self.p.price = 110
            self.app.effect("notify", price=110)
        plan = self.plan(revision=2)
        self.assertTrue(plan.compare().requires_effect_review)
        with self.assertRaises(EffectNotAllowed):
            plan.commit()
        self.assertEqual(self.p.price, 110)

    def test_removed_effect_still_blocks_application(self):
        def conditional(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            if p.price == 100:
                ctx.effect("notify")
        self.app.register_action("conditional", "1", conditional)
        self.app.run("conditional", "1", product_id=self.p.id)
        plan = self.plan()
        self.assertEqual(plan.compare().steps[0].corrected_effects, ())
        with self.assertRaises(EffectNotAllowed):
            plan.commit()

    def test_new_effect_identity_rejected(self):
        def conditional(ctx, product_id):
            if ctx.get(self.Product, product_id).price > 100:
                ctx.effect("notify")
        self.app.register_action("conditional", "1", conditional)
        self.app.run("conditional", "1", product_id=self.p.id)
        with self.assertRaises(CorrectionUnavailable):
            self.plan()
        self.assertEqual(self.app.timeline.effects(), ())

    def test_creation_identity_preserved(self):
        Order = model("Order", total=0)
        self.app.register(Order)
        def order(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            return ctx.create(Order, total=p.price * 2).id
        self.app.register_action("order", "1", order)
        order_id = self.app.run("order", "1", product_id=self.p.id)
        plan = self.plan()
        self.assertEqual(plan.at().get(Order, order_id).total, 240)
        plan.commit()
        self.assertEqual(self.app.get(Order, order_id).total, 240)

    def test_changed_creation_topology_rejected(self):
        def conditional(ctx, product_id):
            if ctx.get(self.Product, product_id).price == 100:
                ctx.create(self.Product)
        self.app.register_action("conditional", "1", conditional)
        self.app.run("conditional", "1", product_id=self.p.id)
        with self.assertRaisesRegex(CorrectionUnavailable, "topology"):
            self.plan()
        self.assertEqual(len(self.app.all(self.Product)), 2)

    def test_validation(self):
        for revision in (0, True, 2):
            with self.assertRaises(HistoryUnavailable):
                self.plan(revision=revision)
        for patch in ({}, {"total": 1}, {"unknown": 1}, []):
            with self.assertRaises(ValidationError):
                self.plan(changes=patch)
        for key in ("reason", "actor"):
            with self.assertRaises(ValidationError):
                self.plan(**{key: ""})
        plan = self.plan()
        with self.assertRaises(HistoryUnavailable):
            plan.at(revision=0)

    def test_transaction_guards(self):
        plan = self.plan()
        with self.app.transaction():
            with self.assertRaises(TransactionError):
                self.plan()
            with self.assertRaises(TransactionError):
                plan.commit()
            with self.assertRaises(TransactionError):
                plan.discard()

    def test_sqlite_reopen_and_audit(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path)
            self.register(first)
            p = first.create(self.Product)
            first.run("sale", "1", product_id=p.id, count=2)
            other = App("Store", database=path)
            self.register(other, "2")
            kwargs = dict(revision=1, model=self.Product, record_id=p.id,
                          changes={"price": 120}, reason="Fix", actor="operator")
            with self.assertRaises(VersionUnavailable):
                other.correct(**kwargs)
            self.register(other)
            plan = other.correct(**kwargs)
            plan.commit()
            reopened = App("Store", database=path)
            self.register(reopened)
            self.assertEqual(reopened.get(self.Product, p.id).revenue, 240)
            self.assertEqual(reopened.at(revision=2).get(self.Product, p.id).revenue, 200)
            self.assertEqual(reopened.timeline.history()[-1].inputs["correction_id"], plan.id)

    def test_applied_scenario_recalculates_actions_in_order(self):
        self.sell(1)
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("sale", "1", product_id=self.p.id, count=2)
        branch.run("sale", "1", product_id=self.p.id, count=1)
        branch.commit()
        self.sell(1)
        before = self.app.timeline.history()
        plan = self.plan()
        steps = plan.compare().steps
        self.assertEqual([s.kind for s in steps], ["action", "scenario", "action"])
        self.assertEqual(steps[1].action_count, 2)
        self.assertEqual(steps[1].original_result, [200, 100])
        self.assertEqual(steps[1].corrected_result, [240, 120])
        self.assertEqual(plan.at(revision=3).get(self.Product, self.p.id).revenue, 480)
        self.assertEqual(plan.at().get(self.Product, self.p.id).revenue, 600)
        self.assertEqual(self.p.revenue, 500)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(plan.commit(), 5)
        self.assertEqual(self.p.revenue, 600)
        self.assertEqual(self.app.timeline.history()[:4], before)

    def test_scenario_independent_clock(self):
        from datetime import timedelta
        stamp = STAMP + timedelta(days=5)
        def remember(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            p.revenue += p.price * (2 if ctx.now == stamp else 1)
            return ctx.now.isoformat()
        self.app.register_action("remember", "1", remember)
        branch = self.app.fork(clock=lambda: stamp)
        branch.run("remember", "1", product_id=self.p.id)
        branch.commit()
        self.sell(1)
        plan = self.plan()
        self.assertEqual(plan.at().get(self.Product, self.p.id).revenue, 360)
        self.assertEqual(plan.compare().steps[0].corrected_result, [stamp.isoformat()])

    def test_manual_or_legacy_scenario_rejected(self):
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("sale", "1", product_id=self.p.id, count=1)
        branch.get(self.Product, self.p.id).price = 150
        branch.commit()
        self.assertNotIn("action_trace", self.app.timeline.history()[-1].inputs)
        with self.assertRaises(CorrectionUnavailable):
            self.plan()
        # Simulate a pre-trace applied scenario without rewriting history.
        other = App("Legacy", clock=lambda: STAMP)
        self.register(other)
        p = other.create(self.Product)
        with other.timeline.transaction(action="scenario.commit",
                inputs={"scenario_id": "old", "base_revision": 1, "scenario_revision": 1}) as tx:
            tx.update(p.id, price=150)
        with self.assertRaises(CorrectionUnavailable):
            other.correct(revision=1, model=self.Product, record_id=p.id,
                          changes={"price": 120}, reason="Fix", actor="operator")

    def test_scenario_changed_logic_detected(self):
        state = {"factor": 1}
        def adjust(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            p.revenue += p.price * state["factor"]
        self.app.register_action("adjust", "1", adjust)
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("adjust", "1", product_id=self.p.id)
        branch.commit()
        state["factor"] = 2
        before = self.app.timeline.history()
        with self.assertRaises(ReplayMismatch):
            self.plan()
        self.assertEqual(self.app.timeline.history(), before)

    def test_scenario_new_effect_rejected(self):
        def conditional(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            p.revenue += p.price
            if p.price > 100:
                ctx.effect("notify")
        self.app.register_action("conditional", "1", conditional)
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("conditional", "1", product_id=self.p.id)
        branch.commit()
        with self.assertRaises(CorrectionUnavailable):
            self.plan()
        self.assertEqual(self.app.timeline.effects(), ())
        self.assertEqual(self.p.revenue, 100)

    def test_scenario_changed_creation_topology_rejected(self):
        def conditional(ctx, product_id):
            p = ctx.get(self.Product, product_id)
            p.revenue += p.price
            if p.price == 100:
                ctx.create(self.Product)
        self.app.register_action("conditional", "1", conditional)
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("conditional", "1", product_id=self.p.id)
        branch.commit()
        with self.assertRaisesRegex(CorrectionUnavailable, "topology"):
            self.plan()
        self.assertEqual(len(self.app.all(self.Product)), 2)

    def test_scenario_trace_malformed_or_final_mismatch(self):
        from rtnq.storage import SQLiteStore
        for malformed in (True, False):
            app = App("Test", clock=lambda: STAMP)
            self.register(app)
            p = app.create(self.Product)
            branch = app.fork(clock=lambda: STAMP)
            branch.run("sale", "1", product_id=p.id, count=1)
            meta = {"scenario_id": branch.id, "base_revision": 1,
                    "scenario_revision": 1, "trace_version": 1,
                    "action_trace": ["{}" if malformed else
                                     SQLiteStore._encode(branch._target.history()[0])]}
            branch.discard()
            with app.timeline.transaction(action="scenario.commit", inputs=meta) as tx:
                tx.update(p.id, quantity=3, revenue=999)
            before = app.timeline.history()
            with self.assertRaises(CorrectionUnavailable if malformed else ReplayMismatch):
                app.correct(revision=1, model=self.Product, record_id=p.id,
                            changes={"price": 120}, reason="Fix", actor="operator")
            self.assertEqual(app.timeline.history(), before)

    def test_scenario_creation_identity_and_sqlite_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            Order = model("Order", total=0)
            def register(app):
                self.register(app)
                app.register(Order)
                @app.action("order", "1")
                def order(ctx, product_id):
                    p = ctx.get(self.Product, product_id)
                    return ctx.create(Order, total=p.price * 2).id
            first = App("Store", database=path)
            register(first)
            p = first.create(self.Product)
            branch = first.fork()
            order_id = branch.run("order", "1", product_id=p.id)
            branch.commit()
            other = App("Store", database=path)
            register(other)
            plan = other.correct(revision=1, model=self.Product, record_id=p.id,
                                 changes={"price": 120}, reason="Fix", actor="operator")
            self.assertEqual(plan.at().get(Order, order_id).total, 240)
            plan.commit()
            reopened = App("Store", database=path)
            register(reopened)
            self.assertEqual(reopened.get(Order, order_id).total, 240)
            self.assertEqual(reopened.at(revision=2).get(Order, order_id).total, 200)

    def test_sqlite_stale_handle(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            first = App("Store", database=path)
            self.register(first)
            p = first.create(self.Product)
            plan = first.correct(revision=1, model=self.Product, record_id=p.id,
                                 changes={"price": 120}, reason="Fix", actor="operator")
            other = App("Store", database=path)
            self.register(other)
            other.run("sale", "1", product_id=p.id, count=1)
            with self.assertRaises(StorageConflict):
                plan.commit()
            self.assertEqual(plan.status, "open")


if __name__ == "__main__":
    unittest.main()
