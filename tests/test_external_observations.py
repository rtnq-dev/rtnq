"""DX05 A01: asynchronous host, synchronous deterministic business actions.

Local synthetic provider only. No network, new runtime API or dependency.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, EffectDispatchError, RuleViolation, field, model, require

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


class FakeProvider:
    def __init__(self):
        self.score = 80
        self.reads = []
        self.attempts = []
        self.receipt_reads = []
        self.receipts = {}
        self.failure = False

    async def observe(self, subject, request_key, generation):
        self.reads.append((subject, request_key, generation))
        await asyncio.sleep(0)
        if self.failure:
            raise TimeoutError("Synthetic observation timeout")
        return {"subject": subject, "request_key": request_key,
                "generation": generation, "provider": "synthetic",
                "observed_at": STAMP.isoformat(), "score": self.score,
                "debug": "synthetic-private-provider-detail"}

    def submit(self, intent):
        self.attempts.append(intent.id)
        self.receipts[intent.id] = {"effect_id": intent.id,
                                    "request_key": intent.payload["request_key"],
                                    "answer": "accepted"}
        raise TimeoutError("Synthetic acceptance with lost acknowledgement")

    async def lookup_receipt(self, effect_id):
        self.receipt_reads.append(effect_id)
        await asyncio.sleep(0)
        return dict(self.receipts[effect_id])


# Only explicitly selected, business-relevant values become action arguments.
OBSERVATION_FIELDS = ("subject", "request_key", "generation", "provider",
                      "observed_at", "score")


async def fetch_observation(provider, subject, request_key, generation):
    raw = await provider.observe(subject, request_key, generation)
    return {key: raw[key] for key in OBSERVATION_FIELDS}


class ExternalObservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.now = STAMP
        self.Policy = model("Policy", subject=field("", nonempty=True),
                            threshold=field(70, min=0, max=100),
                            generation=field(1, min=1)).strict()
        self.Decision = model("Decision", request_key=field("", nonempty=True, unique=True),
                              policy_id=field("", references="Policy"),
                              observation={}, decision="").strict()
        self.Submission = model("Submission", request_key=field("", nonempty=True, unique=True),
                                effect_id="", answer="").strict()

    def open(self, path=None):
        app = App("External observation fixture", database=path, clock=lambda: self.now)
        app.register_models(self.Policy, self.Decision, self.Submission)
        Policy, Decision, Submission = self.Policy, self.Decision, self.Submission

        @app.action("observation.decide", "1")
        def decide(ctx, policy_id, observation):
            require(type(observation) is dict
                    and observation.keys() == set(OBSERVATION_FIELDS),
                    "Invalid observation shape")
            key = observation["request_key"]
            require(type(key) is str and bool(key.strip()), "Invalid request identity")
            require(type(observation["score"]) is int
                    and 0 <= observation["score"] <= 100, "Invalid score")
            require(type(observation["generation"]) is int, "Invalid generation")
            require(observation["provider"] == "synthetic", "Unknown provider")
            require(type(observation["observed_at"]) is str, "Invalid observation time")
            try:
                observed = datetime.fromisoformat(observation["observed_at"])
            except ValueError:
                require(False, "Invalid observation time")
            require(observed.tzinfo is not None and observed.utcoffset() is not None,
                    "Observation time must include offset")
            policy = ctx.require_record(Policy, policy_id)
            require(observation["subject"] == policy.subject, "Wrong observation subject")
            existing = ctx.query(Decision).where(lambda row: row.request_key == key).all()
            if existing:
                row = existing[0]
                require(row.policy_id == policy_id and row.observation == observation,
                        "Conflicting request")
                return {"id": row.id, "decision": row.decision}
            require(observation["generation"] == policy.generation, "Stale business generation")
            require(timedelta(0) <= ctx.now - observed <= timedelta(minutes=5),
                    "Stale or future observation")
            value = "APPROVED" if observation["score"] >= policy.threshold else "DECLINED"
            row = ctx.create(Decision, request_key=key, policy_id=policy_id,
                             observation=observation, decision=value)
            return {"id": row.id, "decision": value}

        @app.action("submission.request", "1")
        def request(ctx, request_key):
            require(type(request_key) is str and bool(request_key.strip()), "Invalid request")
            existing = ctx.query(Submission).where(
                lambda row: row.request_key == request_key).all()
            if existing:
                return existing[0].id
            row = ctx.create(Submission, request_key=request_key)
            row.effect_id = ctx.effect("provider.submit", request_key=request_key)
            return row.id

        @app.action("submission.receipt", "1")
        def receipt(ctx, submission_id, request_key, effect_id, answer):
            row = ctx.require_record(Submission, submission_id)
            require(row.request_key == request_key and row.effect_id == effect_id
                    and bool(effect_id), "Receipt correlation mismatch")
            require(type(answer) is str and bool(answer)
                    and row.answer in ("", answer), "Conflicting receipt")
            row.answer = answer
            return answer

        app.register_effect("provider.submit", self.provider.submit)
        return app

    def decide(self, view, policy_id, observation):
        return view.run("observation.decide", "1", policy_id=policy_id,
                        observation=observation)

    async def test_async_observation_is_recorded_and_reused_in_all_modes(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                self.provider = FakeProvider()
                self.now = STAMP
                path = Path(folder) / "fixture.sqlite3" if backend == "sqlite" else None
                app = self.open(path)
                policy = app.create(self.Policy, subject="synthetic-document").id
                observation = await fetch_observation(self.provider, "synthetic-document",
                                                      "decision-1", 1)
                result = self.decide(app, policy, observation)
                revision = app.timeline.revision
                self.assertEqual(result["decision"], "APPROVED")
                recorded = app.timeline.history()[-1].inputs["arguments"]["observation"]
                self.assertEqual(recorded, observation)
                self.assertNotIn("debug", recorded)
                observation["score"] = 0
                self.provider.score = 5
                self.now = STAMP + timedelta(days=1)
                before = app.timeline.history()
                for _ in range(3):
                    self.assertEqual(app.replay(revision=revision).result, result)
                branch = app.fork(revision=1, clock=lambda: STAMP)
                try:
                    hypothetical = {**recorded, "request_key": "forecast", "score": 50}
                    self.assertEqual(self.decide(branch, policy, hypothetical)["decision"], "DECLINED")
                finally:
                    branch.discard()
                plan = app.correct(revision=1, model=self.Policy, record_id=policy,
                                   changes={"threshold": 90}, reason="Synthetic threshold correction",
                                   actor="fixture")
                self.assertEqual(plan.at().get(self.Decision, result["id"]).decision, "DECLINED")
                self.assertEqual(app.timeline.history(), before)
                self.assertEqual(app.get(self.Decision, result["id"]).decision, "APPROVED")
                plan.commit()
                self.assertEqual(app.timeline.history()[:len(before)], before)
                self.assertEqual(app.get(self.Decision, result["id"]).decision, "DECLINED")
                if path is not None:
                    app = self.open(path)
                    self.assertEqual(app.get(self.Decision, result["id"]).decision, "DECLINED")
                    self.assertEqual(app.replay(revision=revision).result, result)
                self.assertEqual(self.provider.reads, [("synthetic-document", "decision-1", 1)])
                self.assertEqual(self.provider.attempts, [])
                self.assertEqual(self.provider.receipt_reads, [])

    async def test_timeout_stale_subject_generation_and_duplicate_guards(self):
        app = self.open()
        policy = app.create(self.Policy, subject="document").id
        before = app.timeline.history()
        self.provider.failure = True
        with self.assertRaises(TimeoutError):
            await fetch_observation(self.provider, "document", "request", 1)
        self.assertEqual(app.timeline.history(), before)
        self.provider.failure = False
        observation = await fetch_observation(self.provider, "document", "request", 1)
        for invalid in (
            {**observation, "subject": "other"},
            {**observation, "generation": 2},
            {**observation, "score": True},
            {**observation, "score": 101},
            {**observation, "observed_at": "not a timestamp"},
            {**observation, "observed_at": "2026-12-03T00:00:00"},
            {**observation, "observed_at": (STAMP - timedelta(minutes=6)).isoformat()},
            {**observation, "observed_at": (STAMP + timedelta(seconds=1)).isoformat()},
            {**observation, "debug": "not selected"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(RuleViolation):
                self.decide(app, policy, invalid)
            self.assertEqual(app.timeline.history(), before)
        result = self.decide(app, policy, observation)
        self.now = STAMP + timedelta(hours=1)
        # A duplicate of an already accepted request does not create another row,
        # even after the original observation has aged. It is still an action commit.
        self.assertEqual(self.decide(app, policy, observation), result)
        self.assertEqual(app.query(self.Decision).count(), 1)
        before = app.timeline.history()
        with self.assertRaisesRegex(RuleViolation, "Conflicting request"):
            self.decide(app, policy, {**observation, "score": 81})
        self.assertEqual(app.timeline.history(), before)
        self.assertEqual(len(self.provider.reads), 2)

    async def test_async_receipt_lookup_is_explicit_and_does_not_reset_uncertainty(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "receipt.sqlite3"
            app = self.open(path)
            submission_id = app.run("submission.request", "1", request_key="job")
            effect_id = app.get(self.Submission, submission_id).effect_id
            with self.assertRaises(TimeoutError):
                app.dispatch(effect_id)
            app = self.open(path)
            self.assertEqual(app.timeline.effects()[0].status, "uncertain")
            self.assertEqual(app.get(self.Submission, submission_id).answer, "")
            receipt = await self.provider.lookup_receipt(effect_id)
            before = app.timeline.history()
            with self.assertRaisesRegex(RuleViolation, "correlation"):
                app.run("submission.receipt", "1", submission_id=submission_id,
                        **{**receipt, "request_key": "wrong"})
            self.assertEqual(app.timeline.history(), before)
            answer = app.run("submission.receipt", "1", submission_id=submission_id, **receipt)
            revision = app.timeline.revision
            self.assertEqual(answer, "accepted")
            self.assertEqual(app.replay(revision=revision).result, answer)
            self.assertEqual(app.run("submission.receipt", "1",
                                     submission_id=submission_id, **receipt), answer)
            before = app.timeline.history()
            with self.assertRaisesRegex(RuleViolation, "Conflicting receipt"):
                app.run("submission.receipt", "1", submission_id=submission_id,
                        **{**receipt, "answer": "different"})
            self.assertEqual(app.timeline.history(), before)
            self.assertEqual(app.run("submission.request", "1", request_key="job"), submission_id)
            self.assertEqual(len(app.timeline.effects()), 1)
            reopened = self.open(path)
            self.assertEqual(reopened.timeline.effects()[0].status, "uncertain")
            self.assertEqual(reopened.get(self.Submission, submission_id).answer, answer)
            self.assertEqual(reopened.replay(revision=revision).result, answer)
            with self.assertRaises(EffectDispatchError):
                reopened.dispatch(effect_id)
            self.assertEqual(self.provider.attempts, [effect_id])
            self.assertEqual(self.provider.receipt_reads, [effect_id])


if __name__ == "__main__":
    unittest.main()
