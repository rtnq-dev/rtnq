"""Grouped stored-field reads across all temporal views."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from rtnq import App, ValidationError, TransactionError, derived, model

STAMP=datetime(2026,11,29,tzinfo=timezone.utc)


class SelectTests(unittest.TestCase):
    def setUp(self):
        self.app=App("Select",clock=lambda:STAMP)
        self.M=model("Item",name="",price=0,quantity=0,tags=[],
                     total=derived(lambda row: row.price*row.quantity)).strict()
        self.app.register(self.M)
        self.a=self.app.create(self.M,name="first",price=5,quantity=2,tags=[{"x":1}])
        self.b=self.app.create(self.M,name="second",price=7,quantity=3)

    def test_order_id_and_exact_values(self):
        self.assertEqual(self.app.select(self.M,"id","name","price"),
                         tuple((r.id,r.name,r.price) for r in self.app.all(self.M)))
        dynamic=model("Dynamic",value=None)
        self.app.register(dynamic)
        for value in (None,True,1,1.0,10**200,"č"):
            self.app.create(dynamic,value=value)
        selected=self.app.select(dynamic,"value")
        self.assertEqual(tuple(type(row[0]) for row in selected),
                         (type(None),bool,int,float,int,str))

    def test_container_isolation_and_captured_values(self):
        rows=self.app.select(self.M,"tags","price")
        rows[0][0][0]["x"]=99
        self.a.price=10
        self.assertEqual(self.a.tags,[{"x":1}])
        self.assertEqual(rows[0][1],5)
        self.assertEqual(self.app.select(self.M,"tags")[0],([{"x":1}],))

    def test_invalid_fields_even_empty_and_foreign_model(self):
        empty=model("Empty",price=0)
        self.app.register(empty)
        self.assertEqual(self.app.select(empty,"id","price"),())
        for fields in ((),("price","price"),("total",),("missing",),(None,),([],)):
            with self.subTest(fields=fields),self.assertRaises(ValidationError):
                self.app.select(self.M,*fields)
        with self.assertRaises(ValidationError):
            self.app.select(empty,"missing")
        with self.assertRaises(ValidationError):
            self.app.select(model("Item",price=0),"price")

    def test_history_scenario_and_rollback(self):
        past=self.app.at(revision=1)
        self.assertEqual(past.select(self.M,"price"),((5,),))
        branch=self.app.fork()
        branch.get(self.M,self.a.id).price=20
        captured=branch.select(self.M,"price")
        self.assertEqual(captured,((20,),(7,)))
        branch.discard()
        self.assertEqual(captured,((20,),(7,)))
        with self.assertRaises(RuntimeError):
            with self.app.transaction():
                self.a.price=99
                self.assertEqual(self.app.select(self.M,"price"),((99,),(7,)))
                raise RuntimeError("rollback")
        self.assertEqual(self.app.select(self.M,"price"),((5,),(7,)))

    def test_action_context_replay_correction_and_expiry(self):
        contexts=[]
        @self.app.action("total","1")
        def total(ctx):
            contexts.append(ctx)
            return sum(p*q for p,q in ctx.select(self.M,"price","quantity"))
        self.assertEqual(self.app.run("total","1"),31)
        self.assertEqual(self.app.replay(revision=3).result,31)
        with self.assertRaises(TransactionError):
            contexts[0].select(self.M,"price")
        plan=self.app.correct(revision=2,model=self.M,record_id=self.a.id,
                              changes={"price":6},reason="test",actor="test")
        self.assertEqual(plan.at().select(self.M,"price"),((6,),(7,)))
        self.assertEqual(plan.compare().steps[0].corrected_result,33)
        plan.commit()
        self.assertEqual(self.app.select(self.M,"price"),((6,),(7,)))

    def test_reopened_database(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"select.sqlite3"
            app=App("Persistent",database=path,clock=lambda:STAMP)
            app.register(self.M)
            row=app.create(self.M,name="saved",price=123,tags=[1,2])
            opened=App("Persistent",database=path,database_mode="existing")
            opened.register(self.M)
            self.assertEqual(opened.select(self.M,"id","price","tags"),((row.id,123,[1,2]),))


if __name__=="__main__":
    unittest.main()
