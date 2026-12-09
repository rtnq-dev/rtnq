"""Diagnostic logging acceptance tests."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from rtnq import App, Logger, RuleViolation, ReplayMismatch, ValidationError, model, require


class LoggingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 29, tzinfo=timezone.utc)
        self.app = App("Store", clock=lambda: self.now)
        self.Product = model("Product", price=100)

        @self.Product.validate
        def valid(p):
            require(p.price >= 0, "private error detail")

        self.app.register(self.Product)
        self.p = self.app.create(self.Product)

        @self.app.action("price", "1")
        def price(ctx, value):
            ctx.log.info("Changing price", api_token="private-token")
            ctx.get(self.Product, self.p.id).price = value
            return value

    def events(self, event):
        return [r for r in self.app.log.records() if r["event"] == event]

    def test_levels_and_json(self):
        log = Logger("timeline")
        log.debug("hidden")
        log.info("hello", count=2)
        log.warning("warn")
        log.error("error")
        log.critical("critical")
        self.assertEqual([r["level"] for r in log.records()],
                         ["INFO", "WARNING", "ERROR", "CRITICAL"])
        log.set_level("DEBUG")
        log.debug("visible")
        self.assertEqual([json.loads(line) for line in log.to_json().splitlines()], list(log.records()))

    def test_redaction_and_detachment(self):
        data = {"api-key": "hidden", "nested": [{"password": "secret", "count": 2}],
                "Authorization": "Bearer fake", "ordinary": "visible"}
        self.app.log.info("message", **data)
        data["nested"][0]["count"] = 99
        record = self.app.log.records()[-1]
        self.assertEqual(record["fields"]["nested"], [{"password": "[REDACTED]", "count": 2}])
        record["fields"]["ordinary"] = "edited"
        self.assertEqual(self.app.log.records()[-1]["fields"]["ordinary"], "visible")
        self.assertNotIn("Bearer fake", self.app.log.to_json())
        self.assertNotIn('"hidden"', self.app.log.to_json())

    def test_redaction_normalization_equivalence(self):
        from rtnq.logging import _SENSITIVE, _redact

        def original(value):
            if type(value) is dict:
                return {key: ("[REDACTED]" if any(
                    word in "".join(c for c in key.lower() if c.isalnum())
                    for word in _SENSITIVE) else original(item))
                    for key, item in value.items()}
            if type(value) is list:
                return [original(item) for item in value]
            return value

        keys = ["", "ordinary", "count", "duration_ms", "revision",
                "p-a_s.s w/o r d", "API.KEY", "PRIVATE KEY",
                "TÖKEN", "toKen", "paſsword", "🔑token", "123",
                "not_a_secret", "prefixCredentialSuffix"]
        for word in _SENSITIVE:
            keys.extend([word, word.upper(), "-".join(word),
                         "prefix_" + word + "_suffix"])
        data = {key: [{"ordinary": 1, "API-KEY": "fake"}, None, True]
                for key in keys}
        expected = original(data)
        self.assertEqual(_redact(data), expected)
        self.assertEqual(list(_redact(data)), list(data))
        self.assertEqual(data["ordinary"][0]["API-KEY"], "fake")
        self.assertEqual(expected["API.KEY"], "[REDACTED]")
        self.assertEqual(expected["ordinary"][0]["API-KEY"], "[REDACTED]")
        log = Logger("timeline")
        log.info("equivalence", **data)
        self.assertEqual(log.records()[-1]["fields"], expected)

    def test_bounded_buffer(self):
        log = Logger("timeline", capacity=2)
        for i in range(5):
            log.info("item", index=i)
        self.assertEqual(log.dropped, 3)
        self.assertEqual([r["sequence"] for r in log.records()], [4, 5])

    def test_live_revision_and_correlation(self):
        self.app.log.set_level("DEBUG")
        self.app.run("price", "1", value=120)
        message = self.events("message")[-1]
        success = self.events("operation.success")[-1]
        start = self.events("operation.start")[-1]
        self.assertEqual(message["operation_id"], success["operation_id"])
        self.assertEqual(start["operation_id"], success["operation_id"])
        self.assertEqual(success["mode"], "LIVE")
        self.assertEqual(success["timeline_id"], self.app.timeline.id)
        self.assertEqual(success["base_revision"], 1)
        self.assertEqual(success["fields"]["revision"], 2)
        self.assertGreaterEqual(success["fields"]["duration_ms"], 0)
        self.assertNotIn("private-token", self.app.log.to_json())

    def test_rollback_failure_and_no_exception_message(self):
        with self.assertRaises(RuleViolation):
            self.app.run("price", "1", value=-1)
        failure = self.events("operation.failure")[-1]
        self.assertEqual(failure["fields"]["revision"], 1)
        self.assertEqual(failure["fields"]["error_type"], "RuleViolation")
        self.assertEqual(self.p.price, 100)
        self.assertNotIn("private error detail", self.app.log.to_json())
        self.assertFalse(any(r["action"] == "action:price" for r in self.events("operation.success")))

    def test_all_four_modes_and_scope_reset(self):
        self.app.run("price", "1", value=120)
        self.app.replay(revision=2)
        branch = self.app.fork()
        branch.run("price", "1", value=150)
        branch.discard()
        plan = self.app.correct(revision=1, model=self.Product, record_id=self.p.id,
                                changes={"price": 110}, reason="private reason", actor="operator")
        plan.commit()
        messages = self.events("message")
        self.assertTrue(all(
            r["fields"]["api_token"] == "[REDACTED]"
            for r in messages
        ))
        self.assertNotIn("private-token", self.app.log.to_json())
        self.assertEqual([r["mode"] for r in messages],
                         ["LIVE", "REPLAY", "SIMULATE", "REPLAY", "CORRECT"])
        self.assertNotEqual(messages[0]["timeline_id"], messages[1]["timeline_id"])
        self.assertEqual(self.events("operation.success")[-1]["action"], "correction.apply")
        self.app.log.info("outside")
        self.assertEqual(self.events("message")[-1]["mode"], "LIVE")
        self.assertNotIn("operation_id", self.events("message")[-1])
        self.assertNotIn("private reason", self.app.log.to_json())

    def test_replay_mismatch_has_failed_verification(self):
        state = {"value": 1}
        self.app.register_action("changed", "1", lambda ctx: state["value"])
        self.app.run("changed", "1")
        state["value"] = 2
        with self.assertRaises(ReplayMismatch):
            self.app.replay(revision=2)
        failure = self.events("operation.failure")[-1]
        self.assertEqual(failure["action"], "replay.verify")
        self.assertEqual(failure["fields"]["error_type"], "ReplayMismatch")

    def test_scheduler_modes(self):
        self.app.schedule("price", version="1", at=self.now + timedelta(hours=1),
                          inputs={"value": 150})
        self.app.simulate_schedule(until=self.now + timedelta(hours=1))
        self.now += timedelta(hours=1)
        self.app.run_due()
        self.assertEqual([r["mode"] for r in self.events("message")], ["SIMULATE", "LIVE"])

    def test_no_history_changes_and_reopen_empty(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "db.sqlite3"
            app = App("Store", database=path)
            before = app.timeline.history()
            app.log.info("diagnostic", password="fake")
            self.assertEqual(app.timeline.history(), before)
            other = App("Store", database=path)
            self.assertEqual(other.log.records(), ())

    def test_noop_transaction_is_not_new_revision(self):
        with self.app.transaction():
            self.app.log.info("nothing")
        success = self.events("operation.success")[-1]
        self.assertEqual(success["base_revision"], success["fields"]["revision"])

    def test_thread_safe_sequence(self):
        log = Logger("timeline")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda n: log.info("event", n=n), range(100)))
        self.assertEqual([r["sequence"] for r in log.records()], list(range(1, 101)))

    def test_invalid_options(self):
        for capacity in (0, True, 100001):
            with self.assertRaises(ValidationError):
                Logger("timeline", capacity=capacity)
        with self.assertRaises(ValidationError):
            self.app.log.set_level("unknown")
        with self.assertRaises(ValidationError):
            self.app.log.info(123)


if __name__ == "__main__":
    unittest.main()
