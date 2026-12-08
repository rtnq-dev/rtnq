"""DX06: explicit simulation convenience without hidden live changes."""
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (App, EffectNotAllowed, RevisionConflict, ScenarioClosed,
                  SimulationPreview, TransactionError, ValidationError, model, require,
                  RuleViolation)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class ScopedSimulationTests(unittest.TestCase):
    def configured(self, database=None, existing=False):
        app = App("Inventory", database=database, clock=lambda: STAMP,
                  database_mode="existing" if existing else "open_or_create")
        Product = model("Product", stock=10, tags=[]).strict()
        app.register(Product)

        @app.action_ref("sell", "1")
        def sell(ctx, product_id, quantity):
            p = ctx.get(Product, product_id)
            require(type(quantity) is int and 0 < quantity <= p.stock, "Invalid quantity")
            p.stock -= quantity
            return {"remaining": [p.stock]}

        p = app.all(Product)[0] if existing else app.create(Product)
        return app, Product, p, sell

    def test_scope_discard_and_exception(self):
        app, Product, p, sell = self.configured()
        before = app.timeline.history()
        with app.scenario() as branch:
            branch.run(sell, product_id=p.id, quantity=2)
            self.assertEqual(branch.get(Product, p.id).stock, 8)
        self.assertEqual(branch.status, "discarded")
        with self.assertRaises(ScenarioClosed):
            branch.get(Product, p.id)
        with self.assertRaisesRegex(RuntimeError, "stop"):
            with app.scenario() as failed:
                failed.run(sell, product_id=p.id, quantity=3)
                raise RuntimeError("stop")
        self.assertEqual(failed.status, "discarded")
        self.assertEqual(app.timeline.history(), before)
        self.assertEqual(p.stock, 10)

    def test_explicit_commit_and_discard(self):
        app, Product, p, sell = self.configured()
        with app.scenario() as branch:
            branch.run(sell, product_id=p.id, quantity=2)
            self.assertEqual(branch.commit(), 2)
        self.assertEqual(branch.status, "committed")
        self.assertEqual(p.stock, 8)
        with app.scenario() as branch:
            branch.discard()
        self.assertEqual(branch.status, "discarded")
        self.assertEqual(app.timeline.revision, 2)

    def test_historical_and_stale_scope(self):
        app, Product, p, sell = self.configured()
        app.run(sell, product_id=p.id, quantity=2)
        with self.assertRaises(RevisionConflict):
            with app.scenario(revision=1, clock=lambda: STAMP) as branch:
                self.assertEqual(branch.get(Product, p.id).stock, 10)
                branch.run(sell, product_id=p.id, quantity=3)
                branch.commit()
        self.assertEqual(branch.status, "discarded")
        self.assertEqual(p.stock, 8)

    def test_single_action_preview_is_detached(self):
        app, Product, p, sell = self.configured()
        before = app.timeline.history()
        preview = app.simulate(sell, product_id=p.id, quantity=2)
        self.assertIsInstance(preview, SimulationPreview)
        self.assertEqual(preview.result, {"remaining": [8]})
        self.assertEqual(preview.state.get(Product, p.id).stock, 8)
        preview.result["remaining"].append(99)
        preview.diff.updated[0].after.fields["stock"] = -1
        self.assertEqual(preview.state.get(Product, p.id).stock, 8)
        with self.assertRaises(TransactionError):
            preview.state.get(Product, p.id).stock = 0
        self.assertEqual(app.timeline.history(), before)
        with self.assertRaises(RuleViolation):
            app.simulate(sell, product_id=p.id, quantity=100)
        self.assertEqual(app.timeline.history(), before)
        self.assertEqual(app.simulate("sell", "1", product_id=p.id, quantity=3).result,
                         {"remaining": [7]})
        self.assertEqual(p.stock, 10)

    def test_effects_are_captured_not_applied(self):
        app, Product, p, sell = self.configured()
        calls = []
        app.register_effect("notify", calls.append)

        @app.action_ref("notify", "1")
        def notify(ctx, name, version, revision, clock):
            return ctx.effect("notify", data=[name, version, revision, clock])

        preview = app.simulate(notify, name="business", version="input",
                               revision=42, clock="input")
        self.assertEqual(preview.diff.effect_intents[0].payload,
                         {"data": ["business", "input", 42, "input"]})
        self.assertEqual(calls, [])
        self.assertEqual(app.timeline.effects(), ())
        with self.assertRaises(EffectNotAllowed):
            with app.scenario() as branch:
                branch.run(notify, name="a", version="b", revision=1, clock="c")
                branch.commit()
        self.assertEqual(branch.status, "discarded")
        self.assertEqual(app.timeline.revision, 1)

    def test_all_modes_after_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "inventory.sqlite"
            app, Product, p, sell = self.configured(path)
            app.run(sell, product_id=p.id, quantity=2)
            self.assertEqual(app.replay(revision=2).result, {"remaining": [8]})
            self.assertEqual(app.simulate(sell, product_id=p.id, quantity=1).result,
                             {"remaining": [7]})
            plan = app.correct(revision=1, model=Product, record_id=p.id,
                               changes={"stock": 20}, reason="Correction", actor="tester")
            self.assertEqual(plan.at().get(Product, p.id).stock, 18)
            plan.commit()
            reopened, OtherProduct, row, ref = self.configured(path, existing=True)
            self.assertEqual(row.stock, 18)
            self.assertEqual(reopened.replay(revision=2).result, {"remaining": [8]})
            self.assertEqual(reopened.simulate(ref, product_id=row.id, quantity=2)
                             .state.get(OtherProduct, row.id).stock, 16)
            self.assertEqual(row.stock, 18)


if __name__ == "__main__":
    unittest.main()
