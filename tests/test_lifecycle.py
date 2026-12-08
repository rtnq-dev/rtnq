"""Application lifecycle acceptance tests."""

from contextlib import contextmanager
from threading import Thread
import unittest

from rtnq import App, LifecycleError, TransactionError, ValidationError, model


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.app = App("Test")
        self.events = []

    def resource(self, name):
        @self.app.resource(name)
        @contextmanager
        def acquire(app):
            self.events.append("open:" + name)
            try:
                yield name
            finally:
                self.events.append("close:" + name)

    def test_order_and_return(self):
        self.resource("a")
        self.resource("b")
        @self.app.on_start
        def start(app):
            self.assertEqual(app.lifecycle_state, "starting")
            self.assertEqual(app.get_resource("b"), "b")
            self.events.append("start")
        @self.app.on_stop
        def stop(app):
            self.assertEqual(app.lifecycle_state, "stopping")
            self.assertEqual(app.get_resource("a"), "a")
            self.events.append("stop")
        def main(app):
            self.assertEqual(app.lifecycle_state, "running")
            self.events.append("main")
            return 42
        self.assertEqual(self.app.launch(main), 42)
        self.assertEqual(self.events, ["open:a", "open:b", "start", "main",
                                      "stop", "close:b", "close:a"])
        self.assertEqual(self.app.lifecycle_state, "idle")
        with self.assertRaises(LifecycleError):
            self.app.get_resource("a")

    def test_session_reusable(self):
        self.resource("a")
        for _ in range(2):
            with self.app.session() as app:
                self.assertIs(app, self.app)
                self.assertEqual(app.get_resource("a"), "a")
        self.assertEqual(self.events, ["open:a", "close:a"] * 2)

    def test_resource_dependency(self):
        self.resource("a")
        @self.app.resource("b")
        @contextmanager
        def acquire(app):
            self.assertEqual(app.get_resource("a"), "a")
            yield "b"
            self.assertEqual(app.get_resource("a"), "a")
        with self.app.session():
            self.assertEqual(self.app.get_resource("b"), "b")

    def test_partial_resource_startup_failure(self):
        self.resource("a")
        @self.app.resource("bad")
        @contextmanager
        def acquire(app):
            raise OSError("open failed")
            yield
        with self.assertRaisesRegex(OSError, "open failed"):
            self.app.launch(lambda app: self.fail("must not run"))
        self.assertEqual(self.events, ["open:a", "close:a"])
        self.assertEqual(self.app.lifecycle_state, "idle")

    def test_start_hook_failure_closes_resources(self):
        self.resource("a")
        @self.app.on_start
        def start(app):
            raise ValueError("startup")
        @self.app.on_stop
        def stop(app):
            self.fail("stop hooks require successful startup")
        with self.assertRaisesRegex(ValueError, "startup"):
            self.app.launch(lambda app: self.fail("must not run"))
        self.assertEqual(self.events, ["open:a", "close:a"])

    def test_main_failure_and_cleanup_failures_preserved(self):
        self.resource("a")
        @self.app.resource("bad")
        @contextmanager
        def acquire(app):
            yield 1
            raise OSError("resource")
        @self.app.on_stop
        def first(app):
            self.events.append("first")
        @self.app.on_stop
        def second(app):
            self.events.append("second")
            raise ValueError("stop")
        def main(app):
            raise RuntimeError("main")
        with self.assertRaises(ExceptionGroup) as cm:
            self.app.launch(main)
        self.assertEqual([str(e) for e in cm.exception.exceptions], ["main", "stop", "resource"])
        self.assertEqual(self.events, ["open:a", "second", "first", "close:a"])
        self.assertEqual(self.app.lifecycle_state, "idle")

    def test_keyboard_interrupt_cleanup(self):
        self.resource("a")
        @self.app.on_stop
        def stop(app):
            self.events.append("stop")
        with self.assertRaises(KeyboardInterrupt):
            with self.app.session():
                raise KeyboardInterrupt()
        self.assertEqual(self.events, ["open:a", "stop", "close:a"])

    def test_cleanup_cannot_suppress_body_error(self):
        class Resource:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return True
        self.app.resource("resource")(lambda app: Resource())
        with self.assertRaisesRegex(RuntimeError, "body"):
            with self.app.session():
                raise RuntimeError("body")

    def test_registration_and_reentrancy(self):
        self.resource("a")
        with self.assertRaises(ValidationError):
            self.app.resource("a")(lambda app: None)
        with self.app.session():
            with self.assertRaises(LifecycleError):
                self.app.launch(lambda app: None)
            with self.assertRaises(LifecycleError):
                self.app.on_start(lambda app: None)
            with self.assertRaises(LifecycleError):
                self.app.resource("b")(lambda app: None)

    def test_wrong_thread_resource_and_session(self):
        self.resource("a")
        errors = []
        def worker():
            for operation in (lambda: self.app.get_resource("a"),
                              lambda: self.app.launch(lambda app: None)):
                try:
                    operation()
                except LifecycleError as exc:
                    errors.append(exc)
        with self.app.session():
            thread = Thread(target=worker)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 2)

    def test_reject_async_and_invalid_resource(self):
        async def fn(app):
            return 1
        with self.assertRaises(ValidationError):
            self.app.on_start(fn)
        with self.assertRaises(ValidationError):
            self.app.launch(fn)
        with self.assertRaises(LifecycleError):
            self.app.launch(lambda app: fn(app))
        self.app.resource("bad")(lambda app: 1)
        with self.assertRaises(LifecycleError):
            with self.app.session():
                pass
        self.assertEqual(self.app.lifecycle_state, "idle")

    def test_transactions_and_replay_remain_separate(self):
        Product = model("Product", price=100)
        self.app.register(Product)
        p = self.app.create(Product)
        @self.app.on_start
        def start(app):
            self.events.append("start")
        @self.app.action("reprice", "1")
        def reprice(ctx, record_id):
            ctx.get(Product, record_id).price = 120
        with self.app.transaction():
            with self.assertRaises(TransactionError):
                self.app.launch(lambda app: None)
        scenario = self.app.fork()
        with scenario.transaction():
            with self.assertRaises(TransactionError):
                self.app.launch(lambda app: None)
        scenario.discard()
        self.app.launch(lambda app: app.run("reprice", "1", record_id=p.id))
        self.app.replay(revision=2)
        self.assertEqual(self.events, ["start"])
        self.assertEqual(p.price, 120)

    def test_lifecycle_failure_does_not_rollback_prior_commits(self):
        Product = model("Product", price=100)
        self.app.register(Product)
        with self.assertRaises(RuntimeError):
            with self.app.session():
                self.app.create(Product)
                raise RuntimeError("later failure")
        self.assertEqual(self.app.timeline.revision, 1)


if __name__ == "__main__":
    unittest.main()
