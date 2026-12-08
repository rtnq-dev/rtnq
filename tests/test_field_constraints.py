"""Declarative field constraints across existing final-state validation paths."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, CorrectionUnavailable, RuleViolation, ValidationError, derived, field, model, require

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class FieldTests(unittest.TestCase):
    def test_inferred_defaults_and_derived_values(self):
        Product = model("Product", name=field("", nonempty=True),
                        price=field(0, min=0), quantity=field(0, min=0),
                        total=derived(lambda p: p.price*p.quantity)).strict()
        self.assertEqual(dict(Product.defaults), {"name": "", "price": 0, "quantity": 0})
        self.assertIs(Product.field_types["price"], int)
        self.assertEqual(Product.derived_fields, ("total",))
        with self.assertRaises(RuleViolation):
            Product()
        self.assertEqual(Product(name="Laptop",price=10,quantity=2).total,20)

    def test_nonempty_text_and_numeric_bounds(self):
        M = model("M", name=field("ok", nonempty=True), value=field(5,min=0,max=10))
        row = M()
        for name, value in (("name"," "),("name",None),("name",[]),("name",False),
                            ("value",-1),("value",11),("value",True),("value","5"),
                            ("value",None)):
            with self.subTest(name=name,value=value),self.assertRaises(RuleViolation):
                setattr(row,name,value)
        row.value=0
        row.value=10.0
        self.assertEqual(row.value,10.0)
        self.assertEqual(row.name,"ok")

    def test_choices_are_type_sensitive_and_detached(self):
        choices = ["RESERVED","PAID",1,None]
        M = model("M",status=field("RESERVED",choices=choices))
        choices.append("CANCELLED")
        row = M()
        for invalid in ("CANCELLED",True,1.0,[]):
            with self.subTest(invalid=invalid),self.assertRaises(RuleViolation):
                row.status=invalid
        row.status=1
        row.status=None
        self.assertIsNone(row.status)

    def test_invalid_declarations(self):
        for args in ({"nonempty":1},{"min":True},{"max":"10"},{"min":5,"max":1},
                     {"choices":[]},{"choices":"ABC"},{"choices":[{}]},
                     {"min":float("inf")},{"choices":[float("nan")]}):
            with self.subTest(args=args),self.assertRaises(ValidationError):
                field(0,**args)

    def test_default_copy_and_existing_field_names(self):
        values=[1]
        descriptor=field(values)
        values.append(2)
        M=model("M",field=descriptor,min=0,max=0,choices="")
        self.assertEqual(M().field,[1])
        copy=M().field
        copy.append(3)
        self.assertEqual(M().field,[1])
        self.assertEqual(M().choices,"")

    def test_strict_and_field_rules_precede_custom_validation(self):
        M=model("M",value=field(1,min=0)).strict()
        calls=[]
        @M.validate
        def check(row):
            calls.append(row.value)
            require(row.value!=2,"Custom rule")
        for invalid in (-1,True,1.0):
            with self.assertRaises(RuleViolation):
                M(value=invalid)
        self.assertEqual(calls,[])
        with self.assertRaisesRegex(RuleViolation,"Custom rule"):
            M(value=2)
        self.assertEqual(M(value=3).value,3)
        self.assertEqual(calls,[2,3])

    def test_final_state_validation_and_low_level_rollback(self):
        M=model("M",value=field(1,min=0),name=field("ok",nonempty=True))
        app=App("Store")
        app.register(M)
        row=app.create(M)
        with app.transaction():
            row.value=-1
            row.value=2
        history=app.timeline.history()
        with self.assertRaises(RuleViolation):
            with app.timeline.transaction() as tx:
                tx.update(row.id,value=-1,name="changed")
        self.assertEqual((row.value,row.name),(2,"ok"))
        self.assertEqual(app.timeline.history(),history)

    def test_action_replay_and_scenario(self):
        M=model("M",quantity=field(2,min=0)).strict()
        app=App("Store",clock=lambda:STAMP)
        app.register(M)
        row=app.create(M)
        @app.action("sell","1")
        def sell(ctx,qty):
            item=ctx.get(M,row.id)
            item.quantity-=qty
            return item.quantity
        self.assertEqual(app.run("sell","1",qty=1),1)
        self.assertEqual(app.replay(revision=2).result,1)
        branch=app.fork(clock=lambda:STAMP)
        with self.assertRaises(RuleViolation):
            branch.run("sell","1",qty=2)
        self.assertEqual(branch.compare().updated,())
        self.assertEqual(branch.run("sell","1",qty=1),0)
        branch.commit()
        self.assertEqual(row.quantity,0)

    def test_correction_patch_and_suffix_validation(self):
        M=model("M",quantity=field(5,min=0)).strict()
        app=App("Store",clock=lambda:STAMP)
        app.register(M)
        row=app.create(M)
        @app.action("sell","1")
        def sell(ctx):
            ctx.get(M,row.id).quantity-=2
        app.run("sell","1")
        history=app.timeline.history()
        def plan(quantity):
            return app.correct(revision=1,model=M,record_id=row.id,
                               changes={"quantity":quantity},reason="test",actor="test")
        with self.assertRaises(RuleViolation):
            plan(-1)
        with self.assertRaises(CorrectionUnavailable):
            plan(1)
        self.assertEqual(app.timeline.history(),history)
        correction=plan(6)
        correction.commit()
        self.assertEqual(row.quantity,4)
        self.assertEqual(app.at(revision=2).get(M,row.id).quantity,3)

    def test_sqlite_reopen_checks_constraints_and_valid_writes(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"store.sqlite3"
            M=model("M",value=0)
            app=App("Store",database=path)
            app.register(M)
            row=app.create(M,value=-1)
            reopened=App("Store",database=path)
            with self.assertRaises(RuleViolation):
                reopened.register(model("M",value=field(0,min=0)))
            row.value=4
            strict=model("M",value=field(0,min=0))
            reopened=App("Store",database=path)
            reopened.register(strict)
            with self.assertRaises(RuleViolation):
                reopened.get(strict,row.id).value=-1
            self.assertEqual(App("Store",database=path).timeline.revision,2)


if __name__=="__main__":
    unittest.main()
