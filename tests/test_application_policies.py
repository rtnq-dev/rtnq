"""Explicit existing database mode and centralized correction review."""
import json
import sqlite3
from contextlib import closing
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import (App, Timeline, StorageError, ValidationError, TransactionError,
                  RuleViolation, HistoryUnavailable, require, model)
from rtnq.studio import Studio

STAMP=datetime(2026,11,29,tzinfo=timezone.utc)


class ExistingDatabaseTests(unittest.TestCase):
    def test_missing_path_does_not_create_database(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"missing.sqlite3"
            with self.assertRaises(StorageError):
                App("Store",database=path,database_mode="existing")
            self.assertFalse(path.exists())
            with self.assertRaises(StorageError):
                Timeline(database=path,database_mode="existing")
            self.assertFalse(path.exists())

    def test_empty_and_unrelated_files_not_initialized(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"empty.sqlite3"
            path.touch()
            with self.assertRaises(StorageError):
                App("Store",database=path,database_mode="existing")
            self.assertEqual(path.read_bytes(),b"")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE other(value TEXT)")
            before=path.read_bytes()
            with self.assertRaises(StorageError):
                Timeline(database=path,database_mode="existing")
            self.assertEqual(path.read_bytes(),before)

    def test_existing_mode_preserves_identity_and_permits_writes(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"store.sqlite3"
            M=model("M",value=0)
            app=App("Store",database=path)
            app.register(M)
            row=app.create(M,value=1)
            opened=App("Store",database=path,database_mode="existing")
            opened.register(M)
            self.assertEqual(opened.timeline.id,app.timeline.id)
            opened.get(M,row.id).value=2
            self.assertEqual(Timeline(database=path,database_mode="existing").at().get(row.id).fields["value"],2)

    def test_invalid_mode(self):
        for mode in (None,True,"create","read_only"):
            with self.subTest(mode=mode), self.assertRaises(ValidationError):
                Timeline(database_mode=mode)
        with self.assertRaises(ValidationError):
            App("Store",database_mode="existing")


class CorrectionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.app=App("Store",clock=lambda:STAMP)
        self.Product=model("Product",price=100,quantity=5,revenue=0)
        self.app.register(self.Product)
        self.row=self.app.create(self.Product)
        @self.app.action("sale","1")
        def sale(ctx,product_id):
            item=ctx.get(self.Product,product_id)
            item.quantity-=1
            item.revenue+=item.price
        self.app.run("sale","1",product_id=self.row.id)

    def plan(self, changes=None):
        return self.app.correct(revision=1,model=self.Product,record_id=self.row.id,
                                changes={"price":120} if changes is None else changes,
                                reason="test",actor="operator")

    def test_policy_reviews_both_phases_and_detached_data(self):
        phases=[]
        @self.app.correction_policy
        def review(review):
            phases.append(review.phase)
            self.assertEqual(review.target.revision,1)
            self.assertEqual(review.original_at().get(self.Product,self.row.id).revenue,100)
            self.assertEqual(review.corrected_at().get(self.Product,self.row.id).revenue,120)
            self.assertEqual(review.compare().base_revision,2)
            request=review.request
            request["changes"]["price"]=999
            self.assertEqual(review.request["changes"]["price"],120)
            review.target.changes[0].record.fields["price"]=999
            with self.assertRaises(HistoryUnavailable):
                review.original_at(revision=0)
        plan=self.plan()
        self.assertEqual(phases,["preview"])
        self.assertEqual(plan.commit(),3)
        self.assertEqual(phases,["preview","apply"])
        self.assertEqual(self.row.price,120)

    def test_preview_rejection_and_studio_cannot_bypass(self):
        @self.app.correction_policy
        def review(review):
            require(set(review.request["changes"])=={"price"},"Only price allowed")
        history=self.app.timeline.history()
        with self.assertRaises(RuleViolation):
            self.plan({"quantity":9})
        studio=Studio(self.app,enable_corrections=True,allow_apply=True)
        body={"revision":1,"model":"Product","record_id":self.row.id,
              "changes":{"quantity":9},"reason":"test","actor":"operator"}
        status,payload,_=studio.web.dispatch("POST","/api/correction/preview",
            body=json.dumps(body).encode(),content_type="application/json")
        self.assertEqual(status,400)
        self.assertNotIn("Only price allowed",payload.decode() if isinstance(payload,bytes) else payload)
        self.assertEqual(self.app.timeline.history(),history)

    def test_new_policy_also_protects_existing_preview(self):
        plan=self.plan()
        @self.app.correction_policy
        def review(review):
            require(False,"Blocked")
        with self.assertRaises(RuleViolation):
            plan.commit()
        self.assertEqual(plan.status,"open")
        self.assertEqual(self.app.timeline.revision,2)
        plan.discard()

    def test_review_cannot_mutate_via_public_app_or_close_plan(self):
        @self.app.correction_policy
        def review(review):
            with self.assertRaises(TransactionError):
                self.row.price=999
            with self.assertRaises(TransactionError):
                self.app.correction_policy(lambda r:None)
            with self.assertRaises(TransactionError):
                self.app.fork()
        plan=self.plan()
        self.assertEqual(self.row.price,100)
        plan.commit()
        self.assertEqual(self.row.price,120)

    def test_bad_policy_is_rejected_and_guard_recovers(self):
        async def async_policy(review):
            pass
        with self.assertRaises(ValidationError):
            self.app.correction_policy(async_policy)
        self.app.correction_policy(lambda review:True)
        with self.assertRaises(ValidationError):
            self.plan()
        self.assertEqual(self.app.timeline.revision,2)
        self.row.price=110
        self.assertEqual(self.row.price,110)

    def test_apply_rechecks_policy_and_retains_open_plan(self):
        allowed=[True]
        @self.app.correction_policy
        def review(review):
            require(allowed[0],"Blocked")
        plan=self.plan()
        allowed[0]=False
        with self.assertRaises(RuleViolation):
            plan.commit()
        self.assertEqual(plan.status,"open")
        self.assertEqual(self.app.timeline.revision,2)
        allowed[0]=True
        self.assertEqual(plan.commit(),3)


if __name__=="__main__":
    unittest.main()
