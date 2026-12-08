"""Application-wide unique fields and model references across temporal modes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from rtnq import App, CorrectionUnavailable, RuleViolation, ValidationError, field, model

STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class RelationshipTests(unittest.TestCase):
    def setUp(self):
        self.Category = model("Category", code=field("", nonempty=True, unique=True)).strict()
        self.Product = model("Product", sku=field("", nonempty=True, unique=True),
                             category_id=field("", references="Category"),
                             price=field(0, min=0)).strict()
        self.app = App("Store", clock=lambda: STAMP)
        self.app.register(self.Category)
        self.app.register(self.Product)
        self.category = self.app.create(self.Category, code="A")
        self.product = self.app.create(self.Product, sku="X", category_id=self.category.id)

    def test_unique_and_reference_fail_atomically(self):
        history = self.app.timeline.history()
        for fields in ({"sku":"X","category_id":self.category.id},
                       {"sku":"Y","category_id":"missing"},
                       {"sku":"Y","category_id":self.product.id}):
            with self.subTest(fields=fields), self.assertRaises(RuleViolation):
                self.app.create(self.Product, **fields)
        self.assertEqual(self.app.timeline.history(), history)
        self.assertEqual(self.app.query(self.Product).count(), 1)

    def test_unique_update_and_atomic_swap(self):
        other = self.app.create(self.Product, sku="Y", category_id=self.category.id)
        with self.assertRaises(RuleViolation):
            other.sku = "X"
        with self.app.transaction():
            self.product.sku = "Y"
            other.sku = "X"
        self.assertEqual((self.product.sku,other.sku),("Y","X"))

    def test_restricted_delete_and_grouped_reassignment(self):
        history = self.app.timeline.history()
        with self.assertRaises(RuleViolation):
            self.app.delete(self.category)
        self.assertEqual(self.app.timeline.history(),history)
        with self.app.transaction():
            self.app.delete(self.category)
            replacement = self.app.create(self.Category,code="B")
            self.product.category_id = replacement.id
        self.assertEqual(self.product.category_id,replacement.id)
        self.assertEqual(self.app.query(self.Category).count(),1)
        with self.app.transaction():
            self.app.delete(replacement)
            self.app.delete(self.product)
        self.assertEqual(self.app.query(self.Product).count(),0)

    def test_nullable_scalar_uniqueness_and_self_reference(self):
        Node=model("Node",key=field(None,unique=True),
                   parent=field(None,references="Node"))
        app=App("Tree")
        app.register(Node)
        root=app.create(Node)
        app.create(Node,parent=root.id)
        app.create(Node,key=True)
        app.create(Node,key=1)
        app.create(Node,key=1.0)
        with self.assertRaises(RuleViolation):
            app.create(Node,key=True)
        with self.assertRaises(RuleViolation):
            app.create(Node,key=[])
        with self.assertRaises(RuleViolation):
            app.delete(root)

    def test_declarations_registration_and_standalone(self):
        for kwargs in ({"unique":1},{"references":""},{"references":self.Category}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                field(None,**kwargs)
        M=model("M",target=field(None,references="Missing"))
        self.assertEqual(M(target="unbound").target,"unbound")
        with self.assertRaises(RuleViolation):
            M(target=1)
        with self.assertRaises(ValidationError):
            App("Other").register(M)
        # A standalone value cannot enforce cross-record existence or uniqueness.
        self.assertEqual(self.Product(sku="X",category_id="unbound").sku,"X")

    def test_low_level_delete_and_create_guard(self):
        history=self.app.timeline.history()
        with self.assertRaises(RuleViolation):
            with self.app.timeline.transaction() as tx:
                tx.delete(self.category.id)
        with self.assertRaises(RuleViolation):
            with self.app.timeline.transaction() as tx:
                tx.create("Product",sku="X",category_id=self.category.id,price=0)
        self.assertEqual(self.app.timeline.history(),history)

    def test_action_replay_and_scenario_constraints(self):
        @self.app.action("add","1")
        def add(ctx,sku):
            return ctx.create(self.Product,sku=sku,category_id=self.category.id).id
        other=self.app.run("add","1",sku="Y")
        self.assertEqual(self.app.replay(revision=3).result,other)
        branch=self.app.fork(clock=lambda:STAMP)
        with self.assertRaises(RuleViolation):
            branch.run("add","1",sku="X")
        with self.assertRaises(RuleViolation):
            branch.delete(branch.get(self.Category,self.category.id))
        identity=branch.run("add","1",sku="Z")
        self.assertEqual(self.app.query(self.Product).count(),2)
        branch.commit()
        self.assertEqual(self.app.get(self.Product,identity).sku,"Z")

    def test_correction_rejects_duplicate_created_in_suffix(self):
        @self.app.action("add","1")
        def add(ctx,sku):
            return ctx.create(self.Product,sku=sku,category_id=self.category.id).id
        other=self.app.run("add","1",sku="Y")
        history=self.app.timeline.history()
        def plan(sku):
            return self.app.correct(revision=2,model=self.Product,record_id=self.product.id,
                                    changes={"sku":sku},reason="test",actor="test")
        with self.assertRaises(CorrectionUnavailable):
            plan("Y")
        valid=plan("Z")
        self.assertEqual(valid.at().get(self.Product,other).sku,"Y")
        self.assertEqual(self.app.timeline.history(),history)
        valid.commit()
        self.assertEqual(self.product.sku,"Z")
        self.assertEqual(self.app.at(revision=3).get(self.Product,self.product.id).sku,"X")

    def test_correction_rejects_wrong_reference(self):
        with self.assertRaises(RuleViolation):
            self.app.correct(revision=2,model=self.Product,record_id=self.product.id,
                             changes={"category_id":self.product.id},reason="test",actor="test")
        self.assertEqual(self.app.timeline.revision,2)

    def test_concurrent_unique_writes(self):
        gate=Barrier(2)
        def create():
            gate.wait(timeout=10)
            try:
                return self.app.create(self.Product,sku="RACE",category_id=self.category.id).id
            except RuleViolation:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs=[pool.submit(create) for _ in range(2)]
            result=[job.result(timeout=15) for job in jobs]
        self.assertEqual(sum(x is not None for x in result),1)
        self.assertEqual(self.app.query(self.Product).count(),2)

    def test_sqlite_reopen_and_reject_legacy_orphan(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"store.sqlite3"
            app=App("Store",database=path)
            app.register(self.Category)
            app.register(self.Product)
            category=app.create(self.Category,code="A")
            product=app.create(self.Product,sku="X",category_id=category.id)
            reopened=App("Store",database=path)
            reopened.register(self.Category)
            reopened.register(self.Product)
            with self.assertRaises(RuleViolation):
                reopened.delete(reopened.get(self.Category,category.id))
            self.assertEqual(reopened.get(self.Product,product.id).sku,"X")
            raw=App("Store",database=path)
            with raw.timeline.transaction() as tx:
                tx.update(product.id,category_id="missing")
            reopened=App("Store",database=path)
            reopened.register(self.Category)
            with self.assertRaises(RuleViolation):
                reopened.register(self.Product)
            self.assertEqual(reopened.timeline.revision,3)

    def test_sqlite_rejects_legacy_duplicates(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"store.sqlite3"
            app=App("Store",database=path)
            raw=model("Category",code="")
            app.register(raw)
            app.create(raw,code="A")
            app.create(raw,code="A")
            reopened=App("Store",database=path)
            with self.assertRaises(RuleViolation):
                reopened.register(self.Category)
            self.assertEqual(reopened.timeline.revision,2)


if __name__=="__main__":
    unittest.main()
