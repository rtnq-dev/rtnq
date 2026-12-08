"""Field-level read optimization preserves ownership, shape and view semantics."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from rtnq import App, Timeline, Snapshot, ScenarioClosed, RuleViolation, ValidationError, derived, field, model
from rtnq.timeline import _Transaction

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class FieldReadTests(unittest.TestCase):
    def test_scalar_reads_never_copy_entire_records(self):
        M=model("Item", count=0, payload=[])
        app=App("Store",clock=lambda:STAMP)
        app.register(M)
        row=app.create(M,count=3,payload=[{"x":[1,2]}])
        old=app.at()
        branch=app.fork(clock=lambda:STAMP)
        with patch.object(Timeline,"_get_current",side_effect=AssertionError("full record")), \
             patch.object(Snapshot,"get",side_effect=AssertionError("full snapshot record")), \
             patch.object(_Transaction,"get",side_effect=AssertionError("full staged record")):
            self.assertEqual(app.get(M,row.id).count,3)
            self.assertEqual(old.get(M,row.id).count,3)
            self.assertEqual(branch.get(M,row.id).count,3)
            with app.transaction():
                row.count=4
                self.assertEqual(row.count,4)
            self.assertEqual(old.get(M,row.id).count,3)
            self.assertEqual(branch.get(M,row.id).count,3)
        branch.discard()

    def test_nested_field_copies_in_every_view(self):
        M=model("Item",payload=[])
        app=App("Store",clock=lambda:STAMP)
        app.register(M)
        row=app.create(M,payload=[{"x":[1]}])
        old=app.at()
        branch=app.fork(clock=lambda:STAMP)
        local=M(payload=[{"x":[1]}])
        for view_row in (row,old.get(M,row.id),branch.get(M,row.id),local):
            value=view_row.payload
            value[0]["x"].append(9)
            self.assertEqual(view_row.payload,[{"x":[1]}])
        with app.transaction():
            row.payload=[{"x":[2]}]
            row.payload[0]["x"].append(9)
            self.assertEqual(row.payload,[{"x":[2]}])
        self.assertEqual(old.get(M,row.id).payload,[{"x":[1]}])
        branch.discard()

    def test_derived_and_export_remain_detached(self):
        M=model("Item",count=0,payload=[],total=derived(lambda r: r.count+len(r.payload)))
        app=App("Store")
        app.register(M)
        row=app.create(M,count=2,payload=[1])
        self.assertEqual(row.total,3)
        exported=row.to_dict(include_derived=True)
        exported["payload"].append(9)
        self.assertEqual(row.payload,[1])
        self.assertEqual(row.total,3)
        with app.transaction():
            row.count=4
            self.assertEqual(row.total,5)
        self.assertEqual(row.total,5)

    def test_missing_wrong_model_and_closed_scenario(self):
        M=model("Item",count=0)
        Other=model("Other",count=0)
        app=App("Store")
        app.register(M)
        app.register(Other)
        row=app.create(M,count=1)
        with self.assertRaises(ValidationError):
            app.get(Other,row.id)
        branch=app.fork()
        bound=branch.get(M,row.id)
        branch.discard()
        with self.assertRaises(ScenarioClosed):
            _=bound.count
        app.delete(row)
        with self.assertRaises(KeyError):
            _=row.count

    def test_staged_field_reads_and_rollback(self):
        M=model("Item",count=field(0,min=0),payload=[]).strict()
        app=App("Store")
        app.register(M)
        row=app.create(M,count=2,payload=[1])
        history=app.timeline.history()
        with self.assertRaises(RuleViolation):
            with app.transaction():
                row.count=-1
                row.payload=[2]
                self.assertEqual(row.count,-1)
                self.assertEqual(row.payload,[2])
        self.assertEqual(row.count,2)
        self.assertEqual(row.payload,[1])
        self.assertEqual(app.timeline.history(),history)

    def test_replay_correction_and_sqlite_restart(self):
        with TemporaryDirectory() as folder:
            db=Path(folder)/"store.sqlite3"
            M=model("Item",count=0,payload=[])
            app=App("Store",database=db,clock=lambda:STAMP)
            app.register(M)
            row=app.create(M,count=1,payload=[{"x":1}])
            @app.action("increment","1")
            def increment(ctx,record_id):
                item=ctx.get(M,record_id)
                item.count+=1
                item.payload[0]["x"]=9
                return item.count
            app.run("increment","1",record_id=row.id)
            self.assertEqual(app.replay(revision=2).result,2)
            plan=app.correct(revision=1,model=M,record_id=row.id,
                             changes={"count":5},reason="test",actor="test")
            self.assertEqual(plan.at().get(M,row.id).count,6)
            plan.commit()
            reopened=App("Store",database=db,clock=lambda:STAMP)
            reopened.register(M)
            current=reopened.get(M,row.id)
            self.assertEqual(current.count,6)
            self.assertEqual(current.payload,[{"x":1}])
            self.assertEqual(reopened.at(revision=2).get(M,row.id).count,2)

    def test_concurrent_reader_cannot_observe_uncommitted_state(self):
        M=model("Item",count=0)
        app=App("Store")
        app.register(M)
        row=app.create(M,count=1)
        staged=Event()
        reader_started=Event()
        release=Event()
        seen=[]
        errors=[]
        def writer():
            try:
                with app.transaction():
                    row.count=9
                    staged.set()
                    if not release.wait(5):
                        raise RuntimeError("reader timeout")
                    raise ValueError("rollback")
            except ValueError:
                pass
            except BaseException as exc:
                errors.append(exc)
        def reader():
            try:
                reader_started.set()
                seen.append(row.count)
            except BaseException as exc:
                errors.append(exc)
        w=Thread(target=writer)
        r=Thread(target=reader)
        w.start()
        try:
            self.assertTrue(staged.wait(5))
            r.start()
            self.assertTrue(reader_started.wait(5))
        finally:
            release.set()
            w.join(5)
            if r.ident is not None:
                r.join(5)
        self.assertFalse(w.is_alive())
        self.assertFalse(r.is_alive())
        self.assertEqual(errors,[])
        self.assertEqual(seen,[1])


if __name__=="__main__":
    unittest.main()
