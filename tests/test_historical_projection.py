"""PERF02-C: bounded historical projection cache must preserve isolation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq.timeline import Timeline


class HistoricalProjectionTests(unittest.TestCase):
    def exercise(self, timeline):
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=1, nested={"items": [1]})
        for price in (2, 3, 4):
            with timeline.transaction() as tx:
                tx.update(rid, price=price)
        with timeline.transaction() as tx:
            tx.delete(rid)
        expected = {0: None, 1: 1, 2: 2, 3: 3, 4: 4, 5: None}
        for revision in (1, 2, 2, 4, 0, 3, 1, 5, 4):
            snapshot = timeline.at(revision=revision)
            if expected[revision] is None:
                self.assertEqual(snapshot.all(), ())
            else:
                record = snapshot.get(rid)
                self.assertEqual(record.fields["price"], expected[revision])
                record.fields["nested"]["items"].append(9)
                self.assertEqual(timeline.at(revision=revision).get(rid).fields["nested"],
                                 {"items": [1]})
        before = timeline.at(revision=2)
        with self.assertRaises(RuntimeError):
            with timeline.transaction() as tx:
                tx.create("Other")
                raise RuntimeError("rollback")
        self.assertEqual(timeline.revision, 5)
        with timeline.transaction() as tx:
            tx.create("Other")
        self.assertEqual(before.get(rid).fields["price"], 2)
        self.assertEqual(timeline.at(revision=4).get(rid).fields["price"], 4)
        self.assertEqual(timeline.at(revision=5).all(), ())
        return rid

    def test_memory_and_reopen(self):
        self.exercise(Timeline())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            rid = self.exercise(Timeline(database=path))
            reopened = Timeline(database=path)
            for revision in (1, 3, 2, 4):
                self.assertEqual(reopened.at(revision=revision).get(rid).fields["price"], revision)
            self.assertEqual(reopened.at(revision=5).all(), ())

    def test_branch_zero_and_local_cache(self):
        timeline = Timeline()
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=1)
        with timeline.transaction() as tx:
            tx.update(rid, price=2)
        timeline.at(revision=1)
        branch = timeline.fork(revision=1)
        with branch.transaction() as tx:
            tx.update(rid, price=10)
        with branch.transaction() as tx:
            tx.update(rid, price=20)
        for revision, price in ((0, 1), (1, 10), (0, 1), (2, 20)):
            self.assertEqual(branch.at(revision=revision).get(rid).fields["price"], price)
        branch.discard()
        self.assertEqual(timeline.at(revision=1).get(rid).fields["price"], 1)
        self.assertEqual(timeline.at().get(rid).fields["price"], 2)

    def test_equal_timestamps_and_backward_queries(self):
        stamp = datetime(2026, 11, 29, tzinfo=timezone.utc)
        times = iter([stamp, stamp, stamp + timedelta(seconds=1)])
        timeline = Timeline(clock=lambda: next(times))
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=1)
        with timeline.transaction() as tx:
            tx.update(rid, price=2)
        with timeline.transaction() as tx:
            tx.update(rid, price=3)
        self.assertEqual(timeline.at(recorded_at=stamp).get(rid).fields["price"], 2)
        self.assertEqual(timeline.at(recorded_at=stamp - timedelta(seconds=1)).all(), ())
        self.assertEqual(timeline.at(recorded_at=stamp).revision, 2)

    def test_checkpoints_mixed_order_and_detachment(self):
        timeline = Timeline()
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=1, nested={"items": [1]})
        for revision in range(2, 257):
            with timeline.transaction() as tx:
                tx.update(rid, price=revision)
        queries = (255, 65, 193, 1, 128, 64, 254, 129, 70)
        for revision in queries:
            record = timeline.at(revision=revision).get(rid)
            self.assertEqual(record.fields["price"], revision)
            record.fields["nested"]["items"].append(9)
            self.assertEqual(timeline.at(revision=revision).get(rid).fields["nested"],
                             {"items": [1]})
        self.assertTrue(timeline._historical_checkpoints)
        self.assertLessEqual(len(timeline._historical_checkpoints), 16)
        with timeline.transaction() as tx:
            tx.delete(rid)
        self.assertEqual(timeline.at().all(), ())
        self.assertEqual(timeline.at(revision=255).get(rid).fields["price"], 255)

    def test_checkpoint_entry_budget(self):
        timeline = Timeline()
        with timeline.transaction() as tx:
            ids = [tx.create("Product", price=1) for _ in range(1025)]
        for revision in range(2, 321):
            with timeline.transaction() as tx:
                tx.update(ids[0], price=revision)
        for revision in (319, 64, 190, 255, 128):
            self.assertEqual(timeline.at(revision=revision).get(ids[0]).fields["price"],
                             revision)
            checkpoints = timeline._historical_checkpoints
            self.assertLessEqual(sum(len(m) for m in checkpoints.values()), 4096)
            self.assertLessEqual(len(checkpoints), 16)

    def test_large_projection_not_retained(self):
        timeline = Timeline()
        with timeline.transaction() as tx:
            for index in range(4097):
                tx.create("Product", index=index)
        with timeline.transaction() as tx:
            tx.create("Other")
        self.assertEqual(len(timeline.at(revision=1).all()), 4097)
        self.assertIsNone(timeline._historical_projection)
        self.assertEqual(timeline._historical_checkpoints, {})


if __name__ == "__main__":
    unittest.main()
