"""Structural sharing must preserve all public defensive-copy boundaries."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rtnq import App, Record, Snapshot, Timeline, RuleViolation, StorageConflict, field, model

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class SharingTests(unittest.TestCase):
    def test_public_snapshot_constructor_copies_caller_records(self):
        fields = {"items": [{"n": 1}]}
        snapshot = Snapshot(0, {"a": Record("a", "Item", fields)})
        fields["items"][0]["n"] = 9
        snapshot.get("a").fields["items"].append(4)
        self.assertEqual(snapshot.get("a").fields, {"items": [{"n": 1}]})

    def test_transactions_share_only_runtime_owned_postimages(self):
        timeline = Timeline(clock=lambda: STAMP)
        source = [{"n": 1}]
        with timeline.transaction() as tx:
            a = tx.create("Item", tags=source)
            b = tx.create("Item", tags=[2])
        source[0]["n"] = 9
        prior = timeline.at()
        initial_b = timeline._records[b]
        with timeline.transaction() as tx:
            self.assertIs(tx._records[b], initial_b)
            tx.get(a).fields["tags"][0]["n"] = 99
            tx.all()[0].fields["tags"].clear()
            tx.update(a, tags=[{"n": 3}])
        self.assertIs(timeline._records[b], initial_b)
        self.assertEqual(prior.get(a).fields["tags"], [{"n":1}])
        self.assertEqual(timeline.at().get(a).fields["tags"], [{"n":3}])
        history = timeline.history()
        history[0].changes[0].record.fields["tags"].clear()
        self.assertEqual(timeline.at(revision=1).get(a).fields["tags"], [{"n":1}])

    def test_failed_transaction_does_not_leak_nested_updates(self):
        app = App("Store")
        M = model("M", value=field(1,min=0), tags=[])
        app.register(M)
        row = app.create(M,tags=[{"x":1}])
        before=app.at()
        with self.assertRaises(RuleViolation):
            with app.transaction():
                row.tags=[{"x":2}]
                row.value=-1
        self.assertEqual(row.tags,[{"x":1}])
        self.assertEqual(before.get(M,row.id).tags,[{"x":1}])
        self.assertEqual(app.timeline.revision,1)

    def test_query_rows_detached_from_staged_and_later_state(self):
        app=App("Store")
        M=model("M",tags=[])
        app.register(M)
        row=app.create(M,tags=[{"x":1}])
        first=app.query(M).first()
        with app.transaction():
            row.tags=[{"x":2}]
            second=app.query(M).first()
            row.tags=[{"x":3}]
            second.tags[0]["x"]=99
            second.to_dict()["tags"].clear()
        self.assertEqual(first.tags,[{"x":1}])
        self.assertEqual(second.tags,[{"x":2}])
        self.assertEqual(row.tags,[{"x":3}])
        self.assertEqual(app.all(M)[0].id,row.id)

    def test_forks_and_diff_results_are_isolated(self):
        app=App("Store",clock=lambda:STAMP)
        M=model("M",tags=[])
        app.register(M)
        row=app.create(M,tags=[{"x":1}])
        a=app.fork(clock=lambda:STAMP)
        b=app.fork(clock=lambda:STAMP)
        a.get(M,row.id).tags=[{"x":2}]
        diff=a.compare()
        diff.updated[0].before.fields["tags"].clear()
        diff.updated[0].after.fields["tags"].clear()
        self.assertEqual(a.get(M,row.id).tags,[{"x":2}])
        self.assertEqual(b.get(M,row.id).tags,[{"x":1}])
        a.commit()
        self.assertEqual(row.tags,[{"x":2}])
        self.assertEqual(b.at(revision=0).get(M,row.id).tags,[{"x":1}])
        b.discard()

    def test_replay_does_not_copy_entire_public_history(self):
        app=App("Store",clock=lambda:STAMP)
        M=model("M",value=0)
        app.register(M)
        row=app.create(M)
        @app.action("increment","1")
        def increment(ctx):
            item=ctx.get(M,row.id)
            item.value+=1
            return item.value
        for _ in range(5):
            app.run("increment","1")
        with patch.object(Timeline,"history",side_effect=AssertionError("whole history")):
            self.assertEqual(app.replay(revision=6).result,5)
        self.assertEqual(row.value,5)

    def test_correction_snapshots_do_not_share_mutable_public_values(self):
        app=App("Store",clock=lambda:STAMP)
        M=model("M",value=0,tags=[])
        app.register(M)
        row=app.create(M,tags=[{"x":1}])
        @app.action("increment","1")
        def increment(ctx):
            item=ctx.get(M,row.id)
            item.value+=1
        app.run("increment","1")
        plan=app.correct(revision=1,model=M,record_id=row.id,
                         changes={"value":5},reason="test",actor="test")
        report=plan.compare()
        report.updated[0].after.fields["tags"].clear()
        plan.at().get(M,row.id).tags[0]["x"]=9
        self.assertEqual(plan.at().get(M,row.id).tags,[{"x":1}])
        plan.commit()
        self.assertEqual(row.value,6)
        self.assertEqual(row.tags,[{"x":1}])
        self.assertEqual(app.at(revision=2).get(M,row.id).value,1)

    def test_sqlite_stale_write_and_historical_snapshot(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"store.sqlite3"
            a=Timeline(database=path,clock=lambda:STAMP)
            with a.transaction() as tx:
                key=tx.create("Item",tags=[1])
            b=Timeline(database=path,clock=lambda:STAMP)
            old=b.at()
            with a.transaction() as tx:
                tx.update(key,tags=[2])
            with self.assertRaises(StorageConflict):
                with b.transaction() as tx:
                    tx.update(key,tags=[3])
            self.assertEqual(old.get(key).fields["tags"],[1])
            self.assertEqual(Timeline(database=path).at().get(key).fields["tags"],[2])


if __name__=="__main__":
    unittest.main()
