"""VS04: deterministic external-service fixtures, no network or paid calls."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rtnq import (App, EffectDispatchError, EffectNotAllowed, RuleViolation,
                  StorageError, RevisionConflict, field, model, require)

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class FakeService:
    """Independent mock receipt ledger keyed by the stable intent ID."""
    def __init__(self):
        self.attempts = []
        self.receipts = {}
        self.failure = None

    def send(self, intent):
        self.attempts.append(intent.id)
        if self.failure == "before_accept":
            raise TimeoutError("No response before acceptance")
        receipt = self.receipts.setdefault(intent.id, {
            "request_key": intent.payload["request_key"],
            "effect_id": intent.id, "answer": "synthetic approved",
        })
        if self.failure == "lost_ack":
            raise TimeoutError("Accepted, acknowledgement lost")
        return dict(receipt)  # RTNQ deliberately ignores handler return values.

    def lookup(self, effect_id):
        receipt = self.receipts.get(effect_id)
        return None if receipt is None else dict(receipt)


class AgentValidationTests(unittest.TestCase):
    def setUp(self):
        self.Policy = model("Policy", threshold=70).strict()
        self.Job = model("Job", request_key=field("", nonempty=True, unique=True),
                         score=0, decision="", effect_id="", answer="").strict()
        self.service = FakeService()

    def open(self, path):
        app = App("Agent validation", database=path, clock=lambda: STAMP)
        Policy, Job = self.Policy, self.Job
        app.register(Policy)
        app.register(Job)
        app.register_effect("service.submit", self.service.send)

        @app.action("agent.decide", "1")
        def decide(ctx, policy_id, request_key, score):
            # The external score is an explicit recorded argument, not an I/O call.
            rows = ctx.query(Job).where(lambda row: row.request_key == request_key).all()
            if rows:
                row = rows[0]
                require(row.score == score, "Conflicting duplicate request")
                return {"job_id": row.id, "effect_id": row.effect_id}
            decision = "APPROVED" if score >= ctx.get(Policy, policy_id).threshold else "DECLINED"
            job = ctx.create(Job, request_key=request_key, score=score, decision=decision)
            if decision == "APPROVED":
                job.effect_id = ctx.effect("service.submit", request_key=request_key)
            return {"job_id": job.id, "effect_id": job.effect_id}

        @app.action("agent.record_receipt", "1")
        def record(ctx, job_id, request_key, effect_id, answer):
            # Trusted caller checks the mock ledger outside the action.
            # Recording evidence does not reset/dispatch an effect claim.
            job = ctx.get(Job, job_id)
            require(job.decision == "APPROVED" and job.request_key == request_key
                    and job.effect_id == effect_id and bool(effect_id), "Receipt mismatch")
            require(bool(answer) and job.answer in ("", answer), "Conflicting receipt")
            job.answer = answer
            return answer

        return app

    def seed(self, app):
        return app.create(self.Policy).id

    def decide(self, app, policy_id, key="request-1", score=80):
        return app.run("agent.decide", "1", policy_id=policy_id, request_key=key, score=score)

    def test_recorded_inputs_and_effect_isolation_across_modes(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "agent.sqlite3"
            app = self.open(path)
            policy = self.seed(app)
            result = self.decide(app, policy)
            effect_id = result["effect_id"]
            decision_revision = app.timeline.revision
            self.assertTrue(effect_id)
            self.assertEqual(self.service.attempts, [])
            self.assertEqual(app.replay(revision=decision_revision).result, result)
            branch = app.fork(revision=1, clock=lambda: STAMP)
            try:
                alternate = self.decide(branch, policy, score=95)
                self.assertTrue(alternate["effect_id"])
                self.assertEqual(len(branch.compare().effect_intents), 1)
                # A historical fork is stale, so the revision guard wins first.
                with self.assertRaises(RevisionConflict):
                    branch.commit()
            finally:
                branch.discard()
            current = app.fork(clock=lambda: STAMP)
            try:
                self.decide(current, policy, key="request-2", score=95)
                self.assertEqual(len(current.compare().effect_intents), 1)
                with self.assertRaises(EffectNotAllowed):
                    current.commit()
            finally:
                current.discard()
            # Correction re-executes the decision but cannot apply a change
            # that would remove the already committed external intent.
            plan = app.correct(revision=1, model=self.Policy, record_id=policy,
                               changes={"threshold": 90}, actor="validation",
                               reason="Synthetic policy correction")
            try:
                self.assertTrue(plan.compare().requires_effect_review)
                self.assertEqual(plan.at().get(self.Job, result["job_id"]).decision, "DECLINED")
                with self.assertRaises(EffectNotAllowed):
                    plan.commit()
            finally:
                plan.discard()
            self.assertEqual(app.timeline.revision, decision_revision)
            self.assertEqual(self.service.attempts, [])
            self.assertEqual(app.dispatch(effect_id).status, "succeeded")
            self.assertEqual(app.get(self.Job, result["job_id"]).answer, "")
            receipt = self.service.lookup(effect_id)
            answer = app.run("agent.record_receipt", "1", job_id=result["job_id"], **receipt)
            self.assertEqual(answer, "synthetic approved")
            self.assertEqual(app.replay(revision=app.timeline.revision).result, answer)
            reopened = self.open(path)
            self.assertEqual(reopened.get(self.Job, result["job_id"]).answer, answer)
            self.assertEqual(reopened.replay(revision=decision_revision).result, result)
            self.assertEqual(self.service.attempts, [effect_id])

    def test_timeout_before_accept_and_lost_ack_are_both_uncertain(self):
        for failure in ("before_accept", "lost_ack"):
            with self.subTest(failure=failure), TemporaryDirectory() as folder:
                self.service = FakeService()
                self.service.failure = failure
                path = Path(folder) / "agent.sqlite3"
                app = self.open(path)
                policy = self.seed(app)
                result = self.decide(app, policy)
                effect_id = result["effect_id"]
                with self.assertRaises(TimeoutError):
                    app.dispatch(effect_id)
                reopened = self.open(path)
                self.assertEqual(reopened.timeline.effects()[0].status, "uncertain")
                self.assertEqual(self.decide(reopened, policy), result)
                self.assertEqual(reopened.query(self.Job).count(), 1)
                self.assertEqual(len(reopened.timeline.effects()), 1)
                with self.assertRaises(RuleViolation):
                    self.decide(reopened, policy, score=81)
                with self.assertRaises(EffectDispatchError):
                    reopened.dispatch(effect_id)
                receipt = self.service.lookup(effect_id)
                if failure == "before_accept":
                    self.assertIsNone(receipt)
                else:
                    self.assertIsNotNone(receipt)
                    bad = {**receipt, "request_key": "wrong"}
                    before = reopened.timeline.revision
                    with self.assertRaises(RuleViolation):
                        reopened.run("agent.record_receipt", "1", job_id=result["job_id"], **bad)
                    self.assertEqual(reopened.timeline.revision, before)
                    reopened.run("agent.record_receipt", "1", job_id=result["job_id"], **receipt)
                    self.assertEqual(reopened.get(self.Job, result["job_id"]).answer, receipt["answer"])
                    # Business receipt evidence does not rewrite claim status.
                    self.assertEqual(reopened.timeline.effects()[0].status, "uncertain")
                self.assertEqual(self.service.attempts, [effect_id])

    def test_remote_success_then_local_status_write_failure(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "agent.sqlite3"
            app = self.open(path)
            result = self.decide(app, self.seed(app))
            effect_id = result["effect_id"]
            transition = app.timeline._storage.transition

            def fail_completion(effect_id, previous, target, **kwargs):
                if target == "succeeded":
                    raise StorageError("Synthetic status write failure")
                return transition(effect_id, previous, target, **kwargs)

            with patch.object(app.timeline._storage, "transition", side_effect=fail_completion):
                with self.assertRaises(StorageError):
                    app.dispatch(effect_id)
            reopened = self.open(path)
            self.assertEqual(reopened.timeline.effects()[0].status, "running")
            self.assertIsNotNone(self.service.lookup(effect_id))
            with self.assertRaises(EffectDispatchError):
                reopened.dispatch(effect_id)
            self.assertEqual(self.service.attempts, [effect_id])


if __name__ == "__main__":
    unittest.main()
