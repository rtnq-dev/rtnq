"""DX05 A04: explicit host-owned execution; no async temporal transactions.

Events establish ordering without timing assumptions. Cancellation of an asyncio
waiter is not cancellation of a running Python worker or its committed effects.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
import unittest

from rtnq import App, EffectDispatchError, field, model, require

STAMP = datetime(2026, 12, 4, tzinfo=timezone.utc)


def make_app(path, *, existing=False):
    app = App("Host integration", database=path, clock=lambda: STAMP,
              database_mode="existing" if existing else "open_or_create")
    Request = model("Request", key=field("", nonempty=True, unique=True),
                    subject=field("", nonempty=True)).strict()
    app.register(Request)

    @app.action("request", "1")
    def request(ctx, key, subject):
        matches = ctx.query(Request).where(lambda row: row.key == key).all()
        if matches:
            require(matches[0].subject == subject, "Conflicting request")
            return matches[0].id
        return ctx.create(Request, key=key, subject=subject).id

    @app.action("notify", "1")
    def notify(ctx, key):
        return ctx.effect("provider.notify", key=key)

    return app, Request


class AsyncHostIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_waiter_does_not_cancel_started_action_worker(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                path = Path(folder) / "host.sqlite3" if backend == "sqlite" else None
                app, Request = make_app(path)
                loop = asyncio.get_running_loop()
                entered = asyncio.Event()
                release = Event()
                owner = get_ident()

                def operation():
                    # Host scheduling barrier, deliberately outside the action.
                    loop.call_soon_threadsafe(entered.set)
                    if not release.wait(10):
                        raise RuntimeError("Host worker did not receive release")
                    return get_ident(), app.run("request", "1", key="one", subject="document")

                with ThreadPoolExecutor(max_workers=1) as executor:
                    worker = executor.submit(operation)
                    waiter = asyncio.wrap_future(worker)
                    try:
                        await asyncio.wait_for(entered.wait(), 5)
                        waiter.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await waiter
                        self.assertFalse(worker.cancelled())
                        self.assertEqual(app.timeline.revision, 0)
                    finally:
                        release.set()
                    # Explicitly observe/drain the original worker, not a retry.
                    thread, record_id = await asyncio.wait_for(asyncio.wrap_future(worker), 10)
                    self.assertNotEqual(thread, owner)
                if path is not None:
                    app, Request = make_app(path, existing=True)
                self.assertEqual(app.timeline.revision, 1)
                self.assertEqual(app.get(Request, record_id).subject, "document")
                self.assertEqual(app.replay(revision=1).result, record_id)
                self.assertEqual(app.run("request", "1", key="one", subject="document"), record_id)
                self.assertEqual(app.query(Request).count(), 1)

    async def test_cancelled_waiter_does_not_cancel_started_sync_dispatch(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "host.sqlite3"
            app, _ = make_app(path)
            loop = asyncio.get_running_loop()
            entered = asyncio.Event()
            release = Event()
            calls = []

            def notify(intent):
                calls.append(intent.id)
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(10):
                    raise TimeoutError("Host worker did not receive release")

            app.register_effect("provider.notify", notify)
            intent_id = app.run("notify", "1", key="one")
            with ThreadPoolExecutor(max_workers=1) as executor:
                worker = executor.submit(app.dispatch, intent_id)
                waiter = asyncio.wrap_future(worker)
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    self.assertEqual(app.timeline.effects()[0].status, "running")
                    waiter.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await waiter
                    self.assertFalse(worker.cancelled())
                    self.assertEqual(app.timeline.effects()[0].status, "running")
                finally:
                    release.set()
                result = await asyncio.wait_for(asyncio.wrap_future(worker), 10)
                self.assertEqual(result.status, "succeeded")
            reopened, _ = make_app(path, existing=True)
            reopened.register_effect("provider.notify", notify)
            self.assertEqual(reopened.timeline.effects()[0].status, "succeeded")
            self.assertEqual(reopened.replay(revision=1).result, intent_id)
            with self.assertRaises(EffectDispatchError):
                reopened.dispatch(intent_id)
            self.assertEqual(calls, [intent_id])


if __name__ == "__main__":
    unittest.main()
