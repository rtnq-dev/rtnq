"""Acceptance tests for effect intents and explicit live dispatch."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event

from rtnq import (
    EffectDispatchError, EffectNotAllowed, Timeline, TransactionError,
    UnsupportedValue, ValidationError,
)


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


def purchase(target, product):
    with target.transaction(action="purchase") as tx:
        tx.update(product, quantity=tx.get(product).fields["quantity"] - 1)
        return tx.effect("notify", product_id=product, message="Purchased")


class EffectsTests(unittest.TestCase):
    def setUp(self):
        self.live = Timeline(clock=lambda: STAMP)
        self.calls = []
        self.live.register_effect("notify", self.calls.append)
        with self.live.transaction() as tx:
            self.product = tx.create("Product", quantity=5)

    def test_same_logic_live_and_simulated(self):
        branch = self.live.fork(clock=lambda: STAMP)
        simulated_id = purchase(branch, self.product)
        self.assertEqual(branch.at().get(self.product).fields["quantity"], 4)
        self.assertEqual(self.live.at().get(self.product).fields["quantity"], 5)
        self.assertEqual(branch.compare().effect_intents[0].id, simulated_id)
        self.assertEqual(self.live.effects(), ())
        self.assertEqual(self.calls, [])
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        self.assertEqual(self.live.revision, 1)
        with self.assertRaises(EffectDispatchError):
            self.live.dispatch(simulated_id)
        branch.discard()
        live_id = purchase(self.live, self.product)
        self.assertEqual(self.live.at().get(self.product).fields["quantity"], 4)
        self.assertEqual(self.live.effects()[0].status, "pending")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live.dispatch(live_id).status, "succeeded")
        self.assertEqual([intent.id for intent in self.calls], [live_id])

    def test_effect_only_commit(self):
        with self.live.transaction() as tx:
            effect_id = tx.effect("notify", text="hello")
        self.assertEqual(self.live.revision, 2)
        self.assertEqual(self.live.history()[-1].changes, ())
        self.assertEqual(self.live.effects()[0].revision, 2)
        self.assertEqual(self.live.effects()[0].intent.id, effect_id)

    def test_effect_only_scenario_cannot_commit(self):
        branch = self.live.fork(clock=lambda: STAMP)
        with branch.transaction() as tx:
            tx.effect("notify")
        self.assertEqual(branch.revision, 1)
        self.assertEqual(len(branch.compare().effect_intents), 1)
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        self.assertEqual(branch.status, "open")
        self.assertEqual(self.live.effects(), ())

    def test_rollback_removes_state_and_intents(self):
        with self.assertRaises(RuntimeError):
            with self.live.transaction() as tx:
                tx.update(self.product, quantity=0)
                tx.effect("notify")
                raise RuntimeError("abort")
        self.assertEqual(self.live.revision, 1)
        self.assertEqual(self.live.at().get(self.product).fields["quantity"], 5)
        self.assertEqual(self.live.effects(), ())
        self.assertEqual(self.calls, [])

    def test_clock_failure_publishes_no_effect(self):
        root = Timeline(clock=lambda: datetime(2026, 11, 29))
        with self.assertRaises(ValidationError):
            with root.transaction() as tx:
                tx.effect("notify")
        self.assertEqual(root.revision, 0)
        self.assertEqual(root.effects(), ())

    def test_no_dispatch_during_live_or_scenario_transaction(self):
        effect_id = purchase(self.live, self.product)
        branch = self.live.fork(clock=lambda: STAMP)
        for target in (self.live, branch):
            with target.transaction():
                with self.assertRaises(EffectNotAllowed):
                    self.live.dispatch(effect_id)
                with self.assertRaises(EffectNotAllowed):
                    self.live.register_effect("other", lambda intent: None)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live.effects()[0].status, "pending")

    def test_success_cannot_be_dispatched_twice(self):
        effect_id = purchase(self.live, self.product)
        self.live.dispatch(effect_id)
        with self.assertRaises(EffectDispatchError):
            self.live.dispatch(effect_id)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.live.revision, 2)

    def test_unknown_handler_remains_pending(self):
        with self.live.transaction() as tx:
            effect_id = tx.effect("unregistered")
        with self.assertRaises(EffectDispatchError):
            self.live.dispatch(effect_id)
        self.assertEqual(self.live.effects()[0].status, "pending")
        self.live.register_effect("unregistered", self.calls.append)
        self.live.dispatch(effect_id)
        self.assertEqual(len(self.calls), 1)

    def test_uncertain_failure_cannot_retry(self):
        def fail(intent):
            self.calls.append(intent)
            raise OSError("remote outcome unknown")

        self.live.register_effect("fail", fail)
        with self.live.transaction() as tx:
            effect_id = tx.effect("fail")
        with self.assertRaises(OSError):
            self.live.dispatch(effect_id)
        self.assertEqual(self.live.effects()[0].status, "uncertain")
        with self.assertRaises(EffectDispatchError):
            self.live.dispatch(effect_id)
        self.assertEqual(len(self.calls), 1)

    def test_concurrent_dispatch_claims_once(self):
        entered, release = Event(), Event()

        def handler(intent):
            self.calls.append(intent)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test handler timed out")

        self.live.register_effect("blocking", handler)
        with self.live.transaction() as tx:
            effect_id = tx.effect("blocking")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.live.dispatch, effect_id)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.live.effects()[0].status, "running")
                with self.assertRaises(EffectDispatchError):
                    self.live.dispatch(effect_id)
            finally:
                release.set()
            self.assertEqual(future.result(timeout=5).status, "succeeded")
        self.assertEqual(len(self.calls), 1)

    def test_detached_payloads(self):
        payload = {"items": [1]}
        with self.live.transaction() as tx:
            effect_id = tx.effect("notify", data=payload)
        payload["items"].append(2)
        self.live.effects()[0].intent.payload["data"]["items"].append(3)
        self.live.history()[-1].effect_intents[0].payload["data"]["items"].append(4)
        receipt = self.live.dispatch(effect_id)
        self.calls[0].payload["data"]["items"].append(5)
        receipt.intent.payload["data"]["items"].append(6)
        self.assertEqual(self.live.effects()[0].intent.payload, {"data": {"items": [1]}})

    def test_validation_and_closed_handle(self):
        with self.live.transaction() as tx:
            with self.assertRaises(UnsupportedValue):
                tx.effect("notify", invalid=object())
            with self.assertRaises(ValidationError):
                tx.effect("")
        self.assertEqual(self.live.revision, 1)
        with self.assertRaises(TransactionError):
            tx.effect("notify")
        with self.assertRaises(ValidationError):
            self.live.register_effect("notify", self.calls.append)

    def test_async_handlers_not_marked_successful(self):
        async def async_handler(intent):
            self.calls.append(intent)

        with self.assertRaises(ValidationError):
            self.live.register_effect("async", async_handler)

        self.live.register_effect("wrapper", lambda intent: async_handler(intent))
        with self.live.transaction() as tx:
            effect_id = tx.effect("wrapper")
        with self.assertRaises(EffectDispatchError):
            self.live.dispatch(effect_id)
        self.assertEqual(self.live.effects()[0].status, "uncertain")
        self.assertEqual(self.calls, [])

    def test_reentrant_dispatch_rejected(self):
        def handler(intent):
            with self.assertRaises(EffectDispatchError):
                self.live.dispatch(intent.id)
            self.calls.append(intent)

        self.live.register_effect("reentrant", handler)
        with self.live.transaction() as tx:
            effect_id = tx.effect("reentrant")
        self.live.dispatch(effect_id)
        self.assertEqual(len(self.calls), 1)

    def test_history_queries_never_dispatch(self):
        effect_id = purchase(self.live, self.product)
        for revision in (0, 1, 2):
            self.live.at(revision=revision)
        self.live.history()
        branch = self.live.fork(revision=2)
        self.assertEqual(branch.compare().effect_intents, ())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live.effects()[0].intent.id, effect_id)
        self.assertEqual(self.live.effects()[0].status, "pending")

    def test_branch_rollback_drops_intents(self):
        branch = self.live.fork()
        with self.assertRaises(RuntimeError):
            with branch.transaction() as tx:
                tx.effect("notify")
                raise RuntimeError("abort")
        self.assertEqual(branch.compare().effect_intents, ())
        self.assertEqual(branch.commit(), 1)

    def test_multiple_intents_in_order(self):
        with self.live.transaction() as tx:
            first = tx.effect("notify", sequence=1)
            second = tx.effect("notify", sequence=2)
        self.assertEqual([item.intent.id for item in self.live.effects()], [first, second])
        self.live.dispatch(second)
        self.assertEqual([item.status for item in self.live.effects()], ["pending", "succeeded"])


if __name__ == "__main__":
    unittest.main()
