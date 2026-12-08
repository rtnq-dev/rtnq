"""Acceptance tests for the initial memory timeline."""

import unittest
from datetime import datetime, timedelta, timezone

from rtnq import (
    HistoryUnavailable,
    Timeline,
    TransactionError,
    UnsupportedValue,
    ValidationError,
)


STAMP = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.timeline = Timeline(clock=lambda: STAMP)

    def create_product(self, **fields):
        with self.timeline.transaction(action="create") as tx:
            return tx.create("Product", **fields)

    def test_history_of_three_prices(self):
        product = self.create_product(price=1000)
        for price in (1200, 1500):
            with self.timeline.transaction(action="reprice") as tx:
                tx.update(product, price=price)
        self.assertEqual(self.timeline.revision, 3)
        self.assertEqual(
            [self.timeline.at(revision=i).get(product).fields["price"]
             for i in (1, 2, 3)],
            [1000, 1200, 1500],
        )
        self.assertEqual(self.timeline.at(revision=0).all(), ())
        self.assertEqual([c.parent_revision for c in self.timeline.history()], [0, 1, 2])

    def test_staged_reads_and_atomic_rollback(self):
        a = self.create_product(price=1000)
        b = self.create_product(price=2000)
        with self.assertRaises(RuntimeError):
            with self.timeline.transaction() as tx:
                tx.update(a, price=1500)
                tx.delete(b)
                self.assertEqual(tx.get(a).fields["price"], 1500)
                self.assertEqual(self.timeline.at().get(a).fields["price"], 1000)
                raise RuntimeError("abort")
        self.assertEqual(self.timeline.revision, 2)
        self.assertEqual(self.timeline.at().get(a).fields["price"], 1000)
        self.assertEqual(self.timeline.at().get(b).fields["price"], 2000)

    def test_nested_data_isolation(self):
        value = {"tags": ["original"], "active": True, "quantity": 1}
        p = self.create_product(details=value)
        value["tags"].append("caller")
        snap = self.timeline.at()
        snap.get(p).fields["details"]["tags"].append("snapshot")
        self.timeline.history()[0].changes[0].record.fields["details"]["tags"].append("log")
        with self.timeline.transaction() as tx:
            tx.get(p).fields["details"]["tags"].append("transaction read")
            tx.update(p, price=5)
        self.assertEqual(self.timeline.at(revision=1).get(p).fields["details"]["tags"], ["original"])
        self.assertEqual(self.timeline.at().get(p).fields["details"]["tags"], ["original"])
        self.assertIs(type(snap.get(p).fields["details"]["active"]), bool)
        self.assertIs(type(snap.get(p).fields["details"]["quantity"]), int)

    def test_equal_times_and_timezone_conversion(self):
        p = self.create_product(price=1)
        with self.timeline.transaction() as tx:
            tx.update(p, price=2)
        self.assertEqual(self.timeline.at(recorded_at=STAMP).revision, 2)
        self.assertEqual(self.timeline.at(recorded_at=STAMP - timedelta(seconds=1)).revision, 0)
        local = STAMP.astimezone(timezone(timedelta(hours=1)))
        self.assertEqual(self.timeline.at(recorded_at=local).get(p).fields["price"], 2)
        self.assertEqual(self.timeline.at(revision=1).get(p).fields["price"], 1)

    def test_invalid_revisions_and_queries(self):
        for revision in (-1, 1, True, "0", 0.5):
            with self.subTest(revision=revision):
                with self.assertRaises(HistoryUnavailable):
                    self.timeline.at(revision=revision)
        with self.assertRaises(ValidationError):
            self.timeline.at(revision=0, recorded_at=STAMP)
        with self.assertRaises(ValidationError):
            self.timeline.at(recorded_at=datetime(2026, 11, 29))

    def test_value_rejection_and_rollback(self):
        cycle = []
        cycle.append(cycle)
        for value in (cycle, float("nan"), float("inf"), {1: "x"}, object(), (1, 2)):
            with self.subTest(value_type=type(value)):
                with self.assertRaises(UnsupportedValue):
                    with self.timeline.transaction() as tx:
                        tx.create("Product", price=1)
                        tx.create("Product", invalid=value)
                self.assertEqual(self.timeline.revision, 0)
                self.assertEqual(self.timeline.at().all(), ())

    def test_delete_does_not_erase_history(self):
        p = self.create_product(name="Laptop")
        with self.timeline.transaction() as tx:
            tx.delete(p)
        with self.assertRaises(KeyError):
            self.timeline.at().get(p)
        self.assertEqual(self.timeline.at(revision=1).get(p).fields["name"], "Laptop")

    def test_empty_transaction_and_closed_handle(self):
        with self.timeline.transaction() as tx:
            pass
        self.assertEqual(self.timeline.revision, 0)
        with self.assertRaises(TransactionError):
            tx.create("Product")

    def test_nested_transaction_rejected(self):
        with self.assertRaises(TransactionError):
            with self.timeline.transaction() as tx:
                tx.create("Product")
                with self.timeline.transaction():
                    pass
        self.assertEqual(self.timeline.revision, 0)

    def test_clock_regression_rolls_back(self):
        times = iter((STAMP, STAMP - timedelta(seconds=1)))
        timeline = Timeline(clock=lambda: next(times))
        with timeline.transaction() as tx:
            p = tx.create("Product", price=1)
        with self.assertRaises(ValidationError):
            with timeline.transaction() as tx:
                tx.update(p, price=2)
        self.assertEqual(timeline.revision, 1)
        self.assertEqual(timeline.at().get(p).fields["price"], 1)

    def test_action_metadata_detached(self):
        inputs = {"source": ["manual"]}
        with self.timeline.transaction(action="create", version="2", inputs=inputs) as tx:
            tx.create("Product")
        inputs["source"].append("changed")
        commit = self.timeline.history()[0]
        self.assertEqual(commit.action_id, "create")
        self.assertEqual(commit.action_version, "2")
        self.assertEqual(commit.timeline_id, self.timeline.id)
        self.assertEqual(commit.inputs, {"source": ["manual"]})
        self.assertEqual(commit.recorded_at, commit.effective_at)
        self.assertEqual(commit.effect_intents, ())


if __name__ == "__main__":
    unittest.main()
