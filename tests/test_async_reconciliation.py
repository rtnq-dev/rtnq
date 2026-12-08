"""DX05 A03: native async effect recovery and explicit receipt evidence.

Disposable RTNQ and independent synthetic provider SQLite ledgers only.
Abrupt child exit tests process interruption, not hardware/power-loss durability.
"""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, EffectDispatchError, RuleViolation, field, model, require

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)
RECEIPT_FIELDS = {"provider", "effect_id", "request_key", "subject", "receipt_id"}


class SyntheticProvider:
    """Independent durable fake service; never call a real external provider."""

    def __init__(self, path):
        self.path = path
        self.accepted = asyncio.Event()
        self.release = asyncio.Event()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (effect_id TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS receipts (effect_id TEXT PRIMARY KEY, "
                       "request_key TEXT, subject TEXT, receipt_id TEXT)")

    async def submit(self, intent, mode):
        if mode == "after_claim":
            os._exit(73)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO attempts VALUES (?)", (intent.id,))
        await asyncio.sleep(0)
        if mode == "before_acceptance":
            raise TimeoutError("Synthetic timeout before acceptance")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?)",
                       (intent.id, intent.payload["request_key"],
                        intent.payload["subject"], "receipt-" + intent.id))
        self.accepted.set()
        if mode == "after_acceptance":
            os._exit(73)
        if mode == "lost_ack":
            raise TimeoutError("Synthetic acceptance with lost acknowledgement")
        if mode == "cancel_after_acceptance":
            await self.release.wait()
        return "handler acknowledgement, not recorded evidence"

    def attempts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute("SELECT effect_id FROM attempts ORDER BY rowid")]

    async def lookup(self, effect_id):
        await asyncio.sleep(0)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT effect_id, request_key, subject, receipt_id FROM receipts "
                             "WHERE effect_id=?", (effect_id,)).fetchone()
        if row is None:
            return None
        return dict(zip(("effect_id", "request_key", "subject", "receipt_id"), row),
                    provider="synthetic")


def open_app(path, provider, mode="normal", *, existing=False):
    app = App("Async receipt recovery", database=path, clock=lambda: STAMP,
              database_mode="existing" if existing else "open_or_create")
    Submission = model("Submission", request_key=field("", nonempty=True, unique=True),
                       subject=field("", nonempty=True), effect_id="", receipt={}).strict()
    app.register(Submission)

    @app.action("submit.request", "1")
    def request(ctx, request_key, subject):
        require(type(request_key) is str and bool(request_key.strip()), "Invalid request")
        require(type(subject) is str and bool(subject.strip()), "Invalid subject")
        matches = ctx.query(Submission).where(lambda row: row.request_key == request_key).all()
        if matches:
            row = matches[0]
            require(row.subject == subject, "Conflicting request")
            return row.id
        row = ctx.create(Submission, request_key=request_key, subject=subject)
        row.effect_id = ctx.effect("provider.submit", request_key=request_key, subject=subject)
        return row.id

    @app.action("submit.receipt", "1")
    def record(ctx, submission_id, evidence):
        row = ctx.require_record(Submission, submission_id)
        require(type(evidence) is dict and evidence.keys() == RECEIPT_FIELDS, "Invalid evidence")
        require(evidence["provider"] == "synthetic"
                and evidence["effect_id"] == row.effect_id
                and evidence["request_key"] == row.request_key
                and evidence["subject"] == row.subject, "Receipt correlation mismatch")
        require(type(evidence["receipt_id"]) is str and bool(evidence["receipt_id"].strip()),
                "Invalid receipt identity")
        require(row.receipt in ({}, evidence), "Conflicting receipt")
        row.receipt = evidence
        return row.id

    async def dispatch(intent):
        return await provider.submit(intent, mode)

    app.register_async_effect("provider.submit", dispatch)
    return app, Submission


def effect_status(app, effect_id):
    return next(item.status for item in app.timeline.effects() if item.intent.id == effect_id)


def crash_worker(path, provider_path, effect_id, phase):
    provider = SyntheticProvider(provider_path)
    app, _ = open_app(path, provider, phase, existing=True)
    if phase == "after_completion":
        storage = app.timeline._storage
        transition = storage.transition

        def crash_after_commit(key, previous, target, **kwargs):
            result = transition(key, previous, target, **kwargs)
            if result and key == effect_id and previous == "running" and target == "succeeded":
                os._exit(73)
            return result

        storage.transition = crash_after_commit
    asyncio.run(app.dispatch_async(effect_id))
    # A missed injection must fail, even if normal dispatch succeeded.
    sys.exit(99)


class AsyncEffectRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def seed(self, path, provider, mode="normal"):
        app, Submission = open_app(path, provider, mode)
        submission_id = app.run("submit.request", "1", request_key="request-1", subject="document")
        effect_id = app.get(Submission, submission_id).effect_id
        return app, Submission, submission_id, effect_id

    async def reconcile(self, app, Submission, submission_id, effect_id, provider):
        evidence = await provider.lookup(effect_id)
        self.assertIsNotNone(evidence)
        before = app.timeline.history()
        for changed in ({"effect_id": "wrong"}, {"subject": "other"},
                        {"request_key": "wrong"}, {"provider": "unknown"},
                        {"receipt_id": ""}, {"extra": "unselected"}):
            with self.subTest(changed=changed), self.assertRaises(RuleViolation):
                app.run("submit.receipt", "1", submission_id=submission_id,
                        evidence={**evidence, **changed})
            self.assertEqual(app.timeline.history(), before)
        self.assertEqual(app.run("submit.receipt", "1", submission_id=submission_id,
                                 evidence=evidence), submission_id)
        revision = app.timeline.revision
        self.assertEqual(app.replay(revision=revision).result, submission_id)
        self.assertEqual(app.get(Submission, submission_id).receipt, evidence)
        self.assertEqual(app.run("submit.receipt", "1", submission_id=submission_id,
                                 evidence=evidence), submission_id)
        before = app.timeline.history()
        with self.assertRaisesRegex(RuleViolation, "Conflicting receipt"):
            app.run("submit.receipt", "1", submission_id=submission_id,
                    evidence={**evidence, "receipt_id": "another-receipt"})
        self.assertEqual(app.timeline.history(), before)
        return revision, evidence

    async def test_process_exit_after_claim_acceptance_and_completion(self):
        for phase in ("after_claim", "after_acceptance", "after_completion"):
            with self.subTest(phase=phase), TemporaryDirectory() as folder:
                path = Path(folder) / "rtnq.sqlite3"
                provider_path = Path(folder) / "provider.sqlite3"
                provider = SyntheticProvider(provider_path)
                app, _, submission_id, effect_id = self.seed(path, provider)
                initial_history = app.timeline.history()
                result = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                         "--crash-worker", str(path), str(provider_path),
                                         effect_id, phase], capture_output=True, text=True,
                                        timeout=30, env=os.environ.copy())
                self.assertEqual(result.returncode, 73, result.stderr + result.stdout)
                # Reopen both independent databases, not the child's memory.
                provider = SyntheticProvider(provider_path)
                app, Submission = open_app(path, provider, existing=True)
                expected = "succeeded" if phase == "after_completion" else "running"
                self.assertEqual(effect_status(app, effect_id), expected)
                self.assertEqual(app.timeline.history(), initial_history)
                self.assertEqual(app.get(Submission, submission_id).receipt, {})
                self.assertEqual(app.replay(revision=1).result, submission_id)
                with self.assertRaises(EffectDispatchError):
                    await app.dispatch_async(effect_id)
                attempts = [] if phase == "after_claim" else [effect_id]
                self.assertEqual(provider.attempts(), attempts)
                if phase == "after_claim":
                    self.assertIsNone(await provider.lookup(effect_id))
                else:
                    revision, evidence = await self.reconcile(app, Submission, submission_id,
                                                              effect_id, provider)
                    app, Submission = open_app(path, provider, existing=True)
                    self.assertEqual(app.replay(revision=revision).result, submission_id)
                    self.assertEqual(app.get(Submission, submission_id).receipt, evidence)
                self.assertEqual(app.run("submit.request", "1", request_key="request-1",
                                         subject="document"), submission_id)
                before = app.timeline.history()
                with self.assertRaisesRegex(RuleViolation, "Conflicting request"):
                    app.run("submit.request", "1", request_key="request-1", subject="other")
                self.assertEqual(app.timeline.history(), before)
                self.assertEqual(app.query(Submission).count(), 1)
                self.assertEqual(len(app.timeline.effects()), 1)
                self.assertEqual(effect_status(app, effect_id), expected)
                self.assertEqual(provider.attempts(), attempts)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    async def test_timeout_and_cancellation_do_not_imply_remote_failure(self):
        for mode in ("before_acceptance", "lost_ack", "cancel_after_acceptance", "normal"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                path = Path(folder) / "rtnq.sqlite3"
                provider_path = Path(folder) / "provider.sqlite3"
                provider = SyntheticProvider(provider_path)
                app, _, submission_id, effect_id = self.seed(path, provider, mode)
                if mode == "cancel_after_acceptance":
                    task = asyncio.create_task(app.dispatch_async(effect_id))
                    try:
                        await asyncio.wait_for(provider.accepted.wait(), 5)
                        self.assertEqual(effect_status(app, effect_id), "running")
                    finally:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                elif mode == "normal":
                    self.assertEqual((await app.dispatch_async(effect_id)).status, "succeeded")
                else:
                    with self.assertRaises(TimeoutError):
                        await app.dispatch_async(effect_id)
                provider = SyntheticProvider(provider_path)
                app, Submission = open_app(path, provider, existing=True)
                expected = "succeeded" if mode == "normal" else "uncertain"
                self.assertEqual(effect_status(app, effect_id), expected)
                self.assertEqual(app.get(Submission, submission_id).receipt, {})
                if mode == "before_acceptance":
                    self.assertIsNone(await provider.lookup(effect_id))
                    self.assertEqual(app.get(Submission, submission_id).receipt, {})
                else:
                    await self.reconcile(app, Submission, submission_id, effect_id, provider)
                reopened, Submission = open_app(path, provider, existing=True)
                self.assertEqual(effect_status(reopened, effect_id), expected)
                with self.assertRaises(EffectDispatchError):
                    await reopened.dispatch_async(effect_id)
                self.assertEqual(provider.attempts(), [effect_id])
                self.assertEqual(len(reopened.timeline.effects()), 1)


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--crash-worker":
        crash_worker(*sys.argv[2:])
    else:
        unittest.main()
