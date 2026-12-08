"""Scenario acceptance tests using only the public state API."""

import unittest
from datetime import datetime, timezone, timedelta

from rtnq import (
    HistoryUnavailable, RevisionConflict, ScenarioClosed, Timeline,
    TransactionError, ValidationError,
)

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.live = Timeline(clock=lambda: STAMP)
        with self.live.transaction() as tx:
            self.product = tx.create("Product", price=1000, tags=["original"])

    def fork(self):
        return self.live.fork(clock=lambda: STAMP)

    def price(self, view):
        return view.at().get(self.product).fields["price"]

    def test_branch_isolation_and_discard(self):
        branch = self.fork()
        self.assertNotEqual(branch.id, self.live.id)
        with branch.transaction() as tx:
            tx.update(self.product, price=1500)
        self.assertEqual(self.price(branch), 1500)
        self.assertEqual(self.price(self.live), 1000)
        diff = branch.compare()
        self.assertEqual(diff.updated[0].before.fields["price"], 1000)
        self.assertEqual(diff.updated[0].after.fields["price"], 1500)
        branch.discard()
        self.assertEqual(branch.status, "discarded")
        self.assertEqual(self.live.revision, 1)
        self.assertEqual(self.price(self.live), 1000)

    def test_commit_is_atomic_and_preserves_identity(self):
        with self.live.transaction() as tx:
            remove = tx.create("Product", price=20)
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, price=1500)
            tx.delete(remove)
            added = tx.create("Product", price=200)
        self.assertEqual(branch.commit(), 3)
        self.assertEqual(branch.status, "committed")
        self.assertEqual(self.price(self.live), 1500)
        self.assertEqual(self.live.at().get(added).fields["price"], 200)
        with self.assertRaises(KeyError):
            self.live.at().get(remove)
        self.assertEqual(self.live.at(revision=2).get(remove).fields["price"], 20)
        self.assertEqual(self.live.at(revision=2).get(self.product).fields["price"], 1000)
        commit = self.live.history()[-1]
        self.assertEqual(commit.action_id, "scenario.commit")
        self.assertEqual(commit.inputs["scenario_id"], branch.id)
        self.assertEqual(commit.inputs["base_revision"], 2)
        self.assertEqual(commit.inputs["scenario_revision"], 1)
        self.assertEqual({change.kind for change in commit.changes}, {"create", "update", "delete"})

    def test_stale_commit_rejected_without_changes(self):
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, price=1500)
            added = tx.create("Product")
        with self.live.transaction() as tx:
            tx.update(self.product, price=1200)
        before = self.live.history()
        self.assertTrue(branch.compare().stale)
        with self.assertRaises(RevisionConflict) as cm:
            branch.commit()
        self.assertEqual((cm.exception.base_revision, cm.exception.live_revision), (1, 2))
        self.assertEqual(self.live.history(), before)
        self.assertEqual(self.price(self.live), 1200)
        with self.assertRaises(KeyError):
            self.live.at().get(added)
        self.assertEqual(branch.status, "open")

    def test_historical_fork_and_local_revision_zero(self):
        with self.live.transaction() as tx:
            tx.update(self.product, price=1100)
        branch = self.live.fork(revision=1, clock=lambda: STAMP)
        self.assertEqual(branch.revision, 0)
        self.assertEqual(self.price(branch), 1000)
        with branch.transaction() as tx:
            tx.update(self.product, price=1800)
        self.assertEqual(branch.at(revision=0).get(self.product).fields["price"], 1000)
        self.assertEqual(branch.at(revision=1).get(self.product).fields["price"], 1800)
        self.assertEqual(branch.history()[0].timeline_id, branch.id)
        with self.assertRaises(RevisionConflict):
            branch.commit()
        with self.assertRaises(HistoryUnavailable):
            self.live.fork(revision=100)

    def test_multiple_scenarios(self):
        a, b = self.fork(), self.fork()
        with a.transaction() as tx:
            tx.update(self.product, price=1600)
        with b.transaction() as tx:
            tx.update(self.product, price=1700)
        self.assertEqual(self.price(a), 1600)
        self.assertEqual(self.price(b), 1700)
        a.commit()
        with self.assertRaises(RevisionConflict):
            b.commit()
        self.assertEqual(self.price(self.live), 1600)

    def test_rollback_branch(self):
        branch = self.fork()
        with self.assertRaises(RuntimeError):
            with branch.transaction() as tx:
                tx.update(self.product, price=1500)
                raise RuntimeError("abort")
        self.assertEqual(branch.revision, 0)
        self.assertEqual(self.price(branch), 1000)
        self.assertEqual(branch.compare().updated, ())

    def test_empty_and_net_zero_scenario(self):
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, price=1500)
        with branch.transaction() as tx:
            tx.update(self.product, price=1000)
            temp = tx.create("Temporary")
            tx.delete(temp)
        self.assertEqual(branch.revision, 2)
        diff = branch.compare()
        self.assertEqual((diff.created, diff.updated, diff.deleted), ((), (), ()))
        self.assertEqual(branch.commit(), 1)
        self.assertEqual(self.live.revision, 1)

    def test_stale_empty_scenario(self):
        branch = self.fork()
        with self.live.transaction() as tx:
            tx.update(self.product, price=1000)
        with self.assertRaises(RevisionConflict):
            branch.commit()

    def test_type_sensitive_diff(self):
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, price=1000.0)
        self.assertEqual(len(branch.compare().updated), 1)
        branch.commit()
        self.assertIs(type(self.price(self.live)), float)

    def test_nested_type_sensitive_diff_and_copy(self):
        with self.live.transaction() as tx:
            tx.update(self.product, tags=[{"flag": True}])
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, tags=[{"flag": 1}])
        diff = branch.compare()
        diff.updated[0].before.fields["tags"][0]["flag"] = "tampered"
        diff.updated[0].after.fields["tags"].append("tampered")
        self.assertEqual(len(branch.compare().updated), 1)
        branch.commit()
        self.assertEqual(self.live.at().get(self.product).fields["tags"], [{"flag": 1}])
        self.assertIs(type(self.live.at().get(self.product).fields["tags"][0]["flag"]), int)
        self.assertIs(type(self.live.at(revision=2).get(self.product).fields["tags"][0]["flag"]), bool)

    def test_closed_scenario_rejects_operations(self):
        for close in ("commit", "discard"):
            branch = self.fork()
            getattr(branch, close)()
            for call in (branch.at, branch.history, branch.compare, branch.commit, branch.discard):
                with self.assertRaises(ScenarioClosed):
                    call()
            with self.assertRaises(ScenarioClosed):
                with branch.transaction():
                    pass
            with self.assertRaises(ScenarioClosed):
                _ = branch.revision

    def test_active_transaction_guards(self):
        branch = self.fork()
        with branch.transaction() as tx:
            tx.update(self.product, price=1300)
            for close in (branch.commit, branch.discard):
                with self.assertRaises(TransactionError):
                    close()
            self.assertEqual(self.price(branch), 1000)
        with self.live.transaction():
            with self.assertRaises(TransactionError):
                with branch.transaction():
                    pass
            with self.assertRaises(TransactionError):
                branch.commit()
        self.assertEqual(branch.commit(), 2)

    def test_cross_scenario_and_live_writes_rejected(self):
        a, b = self.fork(), self.fork()
        with a.transaction() as tx:
            tx.update(self.product, price=1450)
            with self.assertRaises(TransactionError):
                with self.live.transaction():
                    pass
            with self.assertRaises(TransactionError):
                with b.transaction():
                    pass
            with self.assertRaises(TransactionError):
                self.live.fork()
            with self.assertRaises(TransactionError):
                b.commit()
        self.assertEqual(self.price(self.live), 1000)
        self.assertEqual(self.price(b), 1000)
        self.assertEqual(a.commit(), 2)

    def test_clock_failure_during_commit(self):
        times = iter((STAMP, STAMP - timedelta(seconds=1), STAMP))
        root = Timeline(clock=lambda: next(times))
        with root.transaction() as tx:
            p = tx.create("Product", price=10)
        branch = root.fork(clock=lambda: STAMP)
        with branch.transaction() as tx:
            tx.update(p, price=20)
        with self.assertRaises(ValidationError):
            branch.commit()
        self.assertEqual(root.revision, 1)
        self.assertEqual(root.at().get(p).fields["price"], 10)
        self.assertEqual(branch.status, "open")
        self.assertEqual(branch.commit(), 2)

    def test_branch_clock_does_not_consume_live_clock(self):
        timestamps = iter((STAMP, STAMP + timedelta(seconds=1)))
        root = Timeline(clock=lambda: next(timestamps))
        with root.transaction() as tx:
            p = tx.create("Product", price=10)
        branch = root.fork(clock=lambda: STAMP + timedelta(days=1))
        with branch.transaction() as tx:
            tx.update(p, price=30)
        self.assertEqual(branch.history()[0].recorded_at, STAMP + timedelta(days=1))
        branch.commit()
        self.assertEqual(root.history()[-1].recorded_at, STAMP + timedelta(seconds=1))

    def test_fork_empty_timeline(self):
        root = Timeline(clock=lambda: STAMP)
        branch = root.fork(clock=lambda: STAMP)
        self.assertEqual(branch.at(revision=0).all(), ())
        with branch.transaction() as tx:
            p = tx.create("Product", price=10)
        branch.commit()
        self.assertEqual(root.at().get(p).fields["price"], 10)


if __name__ == "__main__":
    unittest.main()
