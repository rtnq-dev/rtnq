"""PERF02-E1: correction reuses detached evidence, never skips verification."""
import unittest
from unittest.mock import patch

from rtnq import App, ReplayMismatch, model
from rtnq.replay import _replay_action, ReplayUnavailable


class CorrectionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.app = App("Inventory")
        self.Product = model("Product", price=100, revenue=0)
        self.app.register(self.Product)
        self.product = self.app.create(self.Product)
        self.calls = []
        self.multiplier = 1

        @self.app.action("sale", "1")
        def sale(ctx, count):
            p = ctx.get(self.Product, self.product.id)
            self.calls.append(p.price)
            p.revenue += p.price * count * self.multiplier
            return {"amount": [p.price * count * self.multiplier]}

        self.app.run("sale", "1", count=2)
        self.app.run("sale", "1", count=3)
        self.calls.clear()

    def plan(self):
        return self.app.correct(revision=1, model=self.Product,
                                record_id=self.product.id, changes={"price": 120},
                                reason="Incorrect price", actor="tester")

    def test_no_duplicate_live_copy_and_both_passes_execute(self):
        before = self.app.timeline.history()
        with patch.object(self.app.timeline, "_commit_at",
                          wraps=self.app.timeline._commit_at) as read:
            plan = self.plan()
        read.assert_not_called()
        self.assertEqual(self.calls, [100, 100, 120, 120])
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(plan.at().get(self.Product, self.product.id).revenue, 600)
        report = plan.compare()
        report.steps[0].original_result["amount"].append(999)
        self.assertEqual(plan.compare().steps[0].original_result, {"amount": [200]})
        plan.commit()
        self.assertEqual(self.product.revenue, 600)
        self.assertEqual(self.app.timeline.history(through=3), before)

    def test_changed_logic_still_rejected_before_corrected_pass(self):
        self.multiplier = 2
        before = self.app.timeline.history()
        with self.assertRaises(ReplayMismatch):
            self.plan()
        self.assertEqual(self.calls, [100])
        self.assertEqual(self.app.timeline.history(), before)

    def test_internal_preloaded_identity_guard(self):
        commit = self.app.timeline.history()[1]
        with self.assertRaises(ReplayUnavailable):
            _replay_action(self.app, 3, original=commit)


if __name__ == "__main__":
    unittest.main()
