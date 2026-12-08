"""DX05 A02: explicit native async effect dispatch; no network."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from rtnq import (App, Timeline, EffectDispatchError, EffectNotAllowed,
                  StorageConflict, StorageError, ValidationError, model)

STAMP = datetime(2026, 12, 3, tzinfo=timezone.utc)


def emit(root, name="async", **payload):
    with root.transaction() as tx:
        return tx.effect(name, **payload)


def status(root, key):
    return next(item.status for item in root.effects() if item.intent.id == key)


class AsyncEffectTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_shared_registration_namespace(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                path = Path(folder) / "fixture.sqlite3" if backend == "sqlite" else None
                root = Timeline(database=path, clock=lambda: STAMP)
                seen = []
                async def handler(intent):
                    seen.append(intent.id)
                    intent.payload["data"].append(99)
                    return "ignored"
                root.register_async_effect("async", handler)
                root.register_effect("sync", lambda intent: None)
                for name, callback in (("async", lambda intent: None),):
                    with self.assertRaises(ValidationError):
                        root.register_effect(name, callback)
                with self.assertRaises(ValidationError):
                    root.register_async_effect("sync", handler)
                with self.assertRaises(ValidationError):
                    root.register_async_effect("wrong", lambda intent: None)
                with self.assertRaises(ValidationError):
                    root.register_effect("wrong", handler)
                key = emit(root, data=[1])
                sync = emit(root, "sync")
                missing = emit(root, "missing")
                history = root.history()
                with self.assertRaises(EffectDispatchError):
                    root.dispatch(key)
                for other in (sync, missing, "unknown"):
                    with self.assertRaises(EffectDispatchError):
                        await root.dispatch_async(other)
                self.assertTrue(all(item.status == "pending" for item in root.effects()))
                result = await root.dispatch_async(key)
                self.assertEqual(result.status, "succeeded")
                self.assertEqual(result.intent.payload, {"data": [1]})
                result.intent.payload["data"].append(8)
                self.assertEqual(root.history(), history)
                self.assertEqual(root.effects()[0].intent.payload, {"data": [1]})
                self.assertEqual(seen, [key])
                with self.assertRaises(EffectDispatchError):
                    await root.dispatch_async(key)
                self.assertEqual(root.dispatch(sync).status, "succeeded")
                if path is not None:
                    self.assertEqual(status(Timeline(database=path), key), "succeeded")

    async def test_concurrent_handlers_and_write_while_waiting(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                path = Path(folder) / "fixture.sqlite3" if backend == "sqlite" else None
                root = Timeline(database=path, clock=lambda: STAMP)
                entered = asyncio.Queue()
                release = asyncio.Event()
                async def handler(intent):
                    await entered.put(intent.id)
                    with self.assertRaises(EffectDispatchError):
                        await root.dispatch_async(intent.id)
                    await release.wait()
                root.register_async_effect("async", handler)
                first, second = emit(root), emit(root)
                tasks = [asyncio.create_task(root.dispatch_async(key)) for key in (first, second)]
                try:
                    self.assertEqual({await asyncio.wait_for(entered.get(), 5),
                                      await asyncio.wait_for(entered.get(), 5)}, {first, second})
                    self.assertEqual(status(root, first), "running")
                    self.assertEqual(status(root, second), "running")
                    with self.assertRaises(EffectDispatchError):
                        await root.dispatch_async(first)
                    if path is not None:
                        peer = Timeline(database=path, clock=lambda: STAMP)
                        peer.register_async_effect("async", handler)
                        with self.assertRaises(EffectDispatchError):
                            await peer.dispatch_async(first)
                    # Another OS thread must acquire the lock and commit while
                    # both async handlers are waiting. Not just RLock reentry.
                    def write():
                        with root.transaction() as tx:
                            tx.create("Counter", value=1)
                    await asyncio.wait_for(asyncio.to_thread(write), 5)
                    self.assertEqual(root.revision, 3)
                finally:
                    release.set()
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                self.assertEqual([r.status for r in results], ["succeeded", "succeeded"])
                self.assertEqual(root.revision, 3)

    async def test_cancellation_before_and_after_claim(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                path = Path(folder) / "fixture.sqlite3" if backend == "sqlite" else None
                root = Timeline(database=path, clock=lambda: STAMP)
                entered = asyncio.Event()
                calls = []
                async def handler(intent):
                    calls.append(intent.id)
                    entered.set()
                    await asyncio.Event().wait()
                root.register_async_effect("async", handler)
                key = emit(root)
                task = asyncio.create_task(root.dispatch_async(key))
                task.cancel()  # No event-loop turn has started the coroutine.
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(status(root, key), "pending")
                self.assertEqual(calls, [])
                task = asyncio.create_task(root.dispatch_async(key))
                await asyncio.wait_for(entered.wait(), 5)
                self.assertEqual(status(root, key), "running")
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                if path is not None:
                    root = Timeline(database=path, clock=lambda: STAMP)
                    root.register_async_effect("async", handler)
                self.assertEqual(status(root, key), "uncertain")
                with self.assertRaises(EffectDispatchError):
                    await root.dispatch_async(key)
                self.assertEqual(calls, [key])

    async def test_handler_failure_and_nested_awaitable_are_uncertain(self):
        root = Timeline(clock=lambda: STAMP)
        async def fail(intent):
            raise TimeoutError("mock remote timeout")
        async def nested(intent):
            return fail(intent)
        root.register_async_effect("fail", fail)
        root.register_async_effect("nested", nested)
        for name, error in (("fail", TimeoutError), ("nested", EffectDispatchError)):
            key = emit(root, name)
            with self.assertRaises(error):
                await root.dispatch_async(key)
            self.assertEqual(status(root, key), "uncertain")

    async def test_completion_failure_and_dual_failure(self):
        for failure in ("success", "handler", "cancel"):
            with self.subTest(failure=failure), TemporaryDirectory() as folder:
                path = Path(folder) / "fixture.sqlite3"
                root = Timeline(database=path, clock=lambda: STAMP)
                seen = []
                async def handler(intent):
                    seen.append(intent.id)
                    if failure == "handler":
                        raise TimeoutError("remote")
                    if failure == "cancel":
                        raise asyncio.CancelledError()
                root.register_async_effect("async", handler)
                key = emit(root)
                transition = root._storage.transition
                def fail_finish(effect_id, previous, target, **kwargs):
                    if previous == "running":
                        raise StorageError("mock completion failure")
                    return transition(effect_id, previous, target, **kwargs)
                with patch.object(root._storage, "transition", side_effect=fail_finish):
                    if failure == "success":
                        with self.assertRaises(StorageError):
                            await root.dispatch_async(key)
                    else:
                        with self.assertRaises(BaseExceptionGroup) as caught:
                            await root.dispatch_async(key)
                        first, second = caught.exception.exceptions
                        self.assertIsInstance(first, TimeoutError if failure == "handler"
                                              else asyncio.CancelledError)
                        self.assertIsInstance(second, StorageError)
                reopened = Timeline(database=path, clock=lambda: STAMP)
                reopened.register_async_effect("async", handler)
                self.assertEqual(status(reopened, key), "running")
                with self.assertRaises(EffectDispatchError):
                    await reopened.dispatch_async(key)
                self.assertEqual(seen, [key])

    async def test_context_stale_head_and_format_fence_prevent_handler(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.sqlite3"
            root = Timeline(database=path, clock=lambda: STAMP)
            calls = []
            async def handler(intent):
                calls.append(intent.id)
            root.register_async_effect("async", handler)
            key = emit(root)
            branch = root.fork(clock=lambda: STAMP)
            for target in (root, branch):
                with target.transaction():
                    # These coroutines reject before any suspension.
                    with self.assertRaises(EffectNotAllowed):
                        await root.dispatch_async(key)
                    with self.assertRaises(EffectNotAllowed):
                        root.register_async_effect("other", handler)
            branch.discard()
            peer = Timeline(database=path, clock=lambda: STAMP)
            with peer.transaction() as tx:
                tx.create("Counter", value=1)
            with self.assertRaises(StorageConflict):
                await root.dispatch_async(key)
            self.assertEqual(status(peer, key), "pending")
            peer.register_async_effect("async", handler)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA user_version=2")
            with self.assertRaises(StorageError):
                await peer.dispatch_async(key)
            self.assertEqual(calls, [])

    async def test_app_temporal_modes_do_not_dispatch(self):
        app = App("Fixture", clock=lambda: STAMP)
        Policy = model("Policy", enabled=True).strict()
        app.register(Policy)
        policy = app.create(Policy).id
        calls = []
        async def handler(intent):
            calls.append(intent.id)
        app.register_async_effect("async", handler)

        @app.action("request", "1")
        def request(ctx, policy_id):
            if ctx.get(Policy, policy_id).enabled:
                return ctx.effect("async")
            return ""

        key = app.run("request", "1", policy_id=policy)
        self.assertEqual(app.replay(revision=2).result, key)
        branch = app.fork(clock=lambda: STAMP)
        hypothetical = branch.run("request", "1", policy_id=policy)
        self.assertTrue(hypothetical)
        with self.assertRaises(EffectNotAllowed):
            branch.commit()
        branch.discard()
        plan = app.correct(revision=1, model=Policy, record_id=policy,
                           changes={"enabled": False}, reason="fixture", actor="test")
        self.assertTrue(plan.compare().requires_effect_review)
        with self.assertRaises(EffectNotAllowed):
            plan.commit()
        plan.discard()
        self.assertEqual(calls, [])
        self.assertEqual((await app.dispatch_async(key)).status, "succeeded")
        self.assertEqual(calls, [key])


if __name__ == "__main__":
    unittest.main()
