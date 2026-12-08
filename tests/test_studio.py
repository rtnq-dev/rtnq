"""Generic Studio inspection, isolation and local HTTP integration."""
import json
from datetime import datetime, timezone, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from rtnq import App, model, derived
from rtnq.studio import Studio


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.app = App("Studio test", clock=lambda: STAMP)
        self.calls = []
        self.Item = model("Item", price=10, token="private",
                          total=derived(lambda p: self.calls.append("derived") or p.price))
        self.app.register(self.Item)
        @self.app.action("price", "1")
        def change(ctx, item_id, price):
            ctx.get(self.Item, item_id).price = price
            return price
        self.item = self.app.create(self.Item)
        self.app.run("price", "1", item_id=self.item.id, price=20)
        self.studio = Studio(self.app)

    def get(self, path, status=200):
        code, body, _ = self.studio.web.dispatch("GET", "/api/" + path)
        self.assertEqual(code, status, body)
        return json.loads(body)

    def test_diagnostic_groups_filters_and_live_links(self):
        self.app.log.set_level("DEBUG")
        @self.app.action("logged", "1")
        def logged(ctx, price):
            ctx.log.warning("Changing item price", api_token="private value")
            ctx.get(self.Item, self.item.id).price = price
            return price
        self.app.run("logged", "1", price=30)
        branch = self.app.fork()
        branch.run("logged", "1", price=40)
        branch.discard()
        self.app.log.info("standalone")
        d = self.get("diagnostics/operations?search=changing+item&level=WARNING")
        self.assertEqual(len(d["items"]), 2)
        simulated, live = d["items"]
        self.assertEqual(simulated["mode"], "SIMULATE")
        self.assertIsNone(simulated["live_revision"])
        self.assertEqual(live["live_revision"], 3)
        self.assertEqual(live["outcome"], "success")
        self.assertGreaterEqual(live["duration_ms"], 0)
        self.assertEqual(live["record_count"], 3)
        self.assertEqual(self.get("diagnostics/operations?mode=LIVE&level=WARNING")["items"], [live])
        self.assertEqual(d["counts"]["message"], 1)
        detail = self.get("diagnostics/detail?id=" + live["id"])
        self.assertEqual([r["event"] for r in detail["items"]],
                         ["operation.start", "message", "operation.success"])
        self.assertEqual(detail["items"][1]["fields"]["api_token"], "[REDACTED]")
        self.assertNotIn("private value", json.dumps(detail))
        self.assertEqual(self.app.timeline.revision, 3)

    def test_diagnostic_failures_and_pagination(self):
        def fail(ctx):
            ctx.log.info("Before failure")
            raise RuntimeError("private traceback")
        self.app.register_action("broken", "1", fail)
        with self.assertRaises(RuntimeError):
            self.app.run("broken", "1")
        failure = self.get("diagnostics/operations?outcome=failure")["items"][0]
        self.assertEqual(failure["error_type"], "RuntimeError")
        self.assertEqual(failure["live_revision"], 2)
        self.assertNotIn("private traceback", json.dumps(failure))
        detail = self.get("diagnostics/detail?id=" + failure["id"] + "&limit=1")
        self.assertEqual(len(detail["items"]), 1)
        more = self.get("diagnostics/detail?id=" + failure["id"] + "&after=" + str(detail["next_after"]))
        self.assertEqual(more["items"][0]["event"], "operation.failure")
        self.assertIsNone(more["next_after"])
        page = self.get("diagnostics/operations?limit=1")
        older = self.get("diagnostics/operations?limit=1&before=" + str(page["next_before"]))
        self.assertLess(older["items"][0]["sequence"], page["items"][0]["sequence"])
        self.get("diagnostics/operations?mode=invalid", 400)
        self.get("diagnostics/operations?level=invalid", 400)
        self.get("diagnostics/operations?outcome=invalid", 400)
        self.get("diagnostics/detail?id=missing", 404)

    def test_diagnostic_missing_terminal_and_dropped_records(self):
        from rtnq import Logger
        log = Logger(self.app.timeline.id, capacity=2, level="DEBUG")
        self.app._logger = log
        with log.operation(mode="LIVE", target=self.app.timeline, action="test"):
            log.info("intermediate")
            d = self.get("diagnostics/operations?outcome=unknown")
            self.assertEqual(d["items"][0]["outcome"], "unknown")
            self.assertIsNone(d["items"][0]["live_revision"])
        self.assertEqual(self.get("diagnostics/operations")["dropped"], 1)
        self.assertEqual(self.get("diagnostics/operations")["retained"], 2)

    def scheduler_post(self, route, body, status=200):
        code, data, _ = self.studio.web.dispatch("POST", "/api/scheduler/" + route,
            body=json.dumps(body).encode(), content_type="application/json")
        self.assertEqual(code, status, data)
        return json.loads(data)

    def scheduler_request(self, **overrides):
        return {"head": self.app.timeline.revision, "confirm": True,
                "name": "price", "version": "1",
                "arguments": {"item_id": self.item.id, "price": 30},
                "delay_seconds": 86400, "every_seconds": 86400, **overrides}

    def test_scheduler_permission_and_validation(self):
        self.assertFalse(self.get("scheduler")["enabled"])
        self.scheduler_post("add", self.scheduler_request(), 403)
        self.scheduler_post("preview", {"head": 2, "horizon_seconds": 60, "limit": 10}, 403)
        self.studio = Studio(self.app, enable_scheduler=True)
        self.scheduler_post("add", self.scheduler_request(), 403)
        self.assertEqual(self.scheduler_post("preview", {"head": 2, "horizon_seconds": 60, "limit": 10})["runs"], [])
        self.studio = Studio(self.app, enable_scheduler=True, allow_apply=True)
        for overrides in ({"confirm": False}, {"delay_seconds": True}, {"every_seconds": 0}, {"arguments": {}}):
            self.scheduler_post("add", self.scheduler_request(**overrides), 400)
        self.scheduler_post("add", self.scheduler_request(head=1), 409)
        self.assertEqual(self.app.timeline.revision, 2)

    def test_scheduler_create_preview_and_cancel(self):
        @self.app.action("increase", "1")
        def increase(ctx, amount):
            p = ctx.get(self.Item, self.item.id)
            p.price += amount
            return p.price
        self.studio = Studio(self.app, enable_scheduler=True, allow_apply=True)
        d = self.scheduler_post("add", self.scheduler_request(name="increase", arguments={"amount": 5}))
        self.assertEqual(d["head"], 3)
        self.assertEqual(d["schedules"][0]["next_at"], (STAMP + timedelta(days=1)).isoformat())
        self.assertFalse(d["schedules"][0]["due"])
        before = self.app.timeline.history()
        preview = self.scheduler_post("preview", {"head": 3, "horizon_seconds": 7*86400, "limit": 100})
        self.assertEqual(len(preview["runs"]), 7)
        self.assertEqual(preview["updated"][0]["before"]["fields"]["price"], 20)
        self.assertEqual(preview["updated"][0]["after"]["fields"]["price"], 55)
        self.assertEqual(preview["updated"][0]["changed_fields"], ["price"])
        self.assertEqual(preview["runs"][-1]["result"], 55)
        self.assertFalse(preview["truncated"])
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 20)
        partial = self.scheduler_post("preview", {"head": 3, "horizon_seconds": 7*86400, "limit": 2})
        self.assertTrue(partial["truncated"])
        self.assertEqual(len(partial["runs"]), 2)
        self.assertEqual(self.scheduler_post("run", {"head": 3, "confirm": True, "limit": 10})["committed"], 0)
        cancelled = self.scheduler_post("cancel", {"head": 3, "confirm": True, "id": d["schedules"][0]["id"]})
        self.assertEqual(cancelled["head"], 4)
        self.assertEqual(cancelled["schedules"][0]["status"], "cancelled")

    def test_scheduler_run_once_and_replay(self):
        self.studio = Studio(self.app, enable_scheduler=True, enable_replay=True, allow_apply=True)
        d = self.scheduler_post("add", self.scheduler_request(delay_seconds=0, every_seconds=None))
        self.assertTrue(d["schedules"][0]["due"])
        r = self.scheduler_post("run", {"head": 3, "confirm": True, "limit": 10})
        self.assertFalse(r["failed"])
        self.assertEqual(r["committed"], 1)
        self.assertEqual(r["runs"][0]["result"], 30)
        self.assertEqual(r["schedules"][0]["status"], "completed")
        self.assertEqual(self.item.price, 30)
        self.assertTrue(self.replay_post(4)["verified"])
        self.scheduler_post("run", {"head": 3, "confirm": True, "limit": 10}, 409)

    def test_scheduler_partial_failure_reports_durable_progress(self):
        self.studio = Studio(self.app, enable_scheduler=True, allow_apply=True)
        def fail(ctx):
            raise RuntimeError("private failure")
        self.app.register_action("fail", "1", fail)
        self.scheduler_post("add", self.scheduler_request(delay_seconds=0, every_seconds=None))
        # Order by due time, not the randomly assigned schedule identity.
        self.app.schedule("fail", version="1", at=STAMP + timedelta(seconds=1))
        self.app.timeline._clock = lambda: STAMP + timedelta(seconds=2)
        d = self.scheduler_post("run", {"head": 4, "confirm": True, "limit": 10})
        self.assertTrue(d["failed"])
        self.assertEqual(d["committed"], 1)
        self.assertEqual(d["head"], 5)
        self.assertEqual(self.item.price, 30)
        self.assertNotIn("private failure", json.dumps(d))

    def test_scheduler_preview_effects_are_not_dispatched(self):
        calls = []
        self.app.register_effect("notify", calls.append)
        self.app.register_action("notice", "1", lambda ctx: ctx.effect("notify", value=1))
        self.app.schedule("notice", version="1", at=STAMP + timedelta(seconds=1))
        self.studio = Studio(self.app, enable_scheduler=True)
        d = self.scheduler_post("preview", {"head": 3, "horizon_seconds": 60, "limit": 10})
        self.assertEqual(d["effects"], 1)
        self.assertEqual(calls, [])
        self.assertEqual(self.app.timeline.effects(), ())
        self.assertEqual(self.app.timeline.revision, 3)

    def correction_post(self, route, body, status=200):
        code, data, _ = self.studio.web.dispatch("POST", "/api/correction/" + route,
            body=json.dumps(body).encode(), content_type="application/json")
        self.assertEqual(code, status, data)
        return json.loads(data)

    def correction_request(self, **overrides):
        return {"revision": 2, "head": self.app.timeline.revision,
                "model": "Item", "record_id": self.item.id,
                "changes": {"price": 25}, "reason": "Original value incorrect",
                "actor": "operator", **overrides}

    def correction_history(self):
        @self.app.action("increase", "1")
        def increase(ctx, amount):
            record = ctx.get(self.Item, self.item.id)
            record.price += amount
            return record.price
        self.app.run("increase", "1", amount=5)
        branch = self.app.fork(clock=lambda: STAMP)
        branch.run("increase", "1", amount=2)
        branch.commit()

    def test_correction_preflight_and_preview_without_apply(self):
        self.correction_history()
        before = self.app.timeline.history()
        p = self.get("correction/preflight?revision=2")
        self.assertTrue(p["can_preview"])
        self.assertEqual([s["action_count"] for s in p["steps"]], [1, 1])
        self.assertFalse(self.get("correction")["enabled"])
        self.correction_post("preview", self.correction_request(), 403)
        self.studio = Studio(self.app, enable_corrections=True)
        plan = self.correction_post("preview", self.correction_request())["plan"]
        self.assertEqual(plan["base_revision"], 4)
        self.assertEqual(plan["updated"][0]["before"]["fields"]["price"], 27)
        self.assertEqual(plan["updated"][0]["after"]["fields"]["price"], 32)
        self.assertEqual(plan["updated"][0]["changed_fields"], ["price"])
        self.assertEqual([s["corrected_result"] for s in plan["steps"]], [30, [32]])
        self.assertEqual([s["original_result"] for s in plan["steps"]], [25, [27]])
        self.assertFalse(plan["can_apply"])
        self.correction_post("apply", {"id": plan["id"], "confirm": True}, 403)
        self.correction_post("discard", {"id": "wrong"}, 409)
        self.correction_post("discard", {"id": plan["id"]})
        self.assertIsNone(self.get("correction")["plan"])
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 27)

    def test_correction_apply_preserves_original_history(self):
        self.correction_history()
        before = self.app.timeline.history()
        self.studio = Studio(self.app, enable_corrections=True, allow_apply=True)
        self.assertFalse(self.get("overview")["read_only"])
        plan = self.correction_post("preview", self.correction_request())["plan"]
        self.assertTrue(plan["can_apply"])
        self.correction_post("preview", self.correction_request(), 409)
        self.correction_post("apply", {"id": plan["id"], "confirm": False}, 400)
        d = self.correction_post("apply", {"id": plan["id"], "confirm": True})
        self.assertEqual(d["applied_revision"], 5)
        self.assertEqual(self.item.price, 32)
        self.assertEqual(self.app.timeline.history()[:4], before)
        self.assertEqual(self.app.timeline.history()[-1].action_id, "correction.apply")
        self.assertEqual(self.app.timeline.history()[-1].inputs["actor"], "operator")
        self.assertFalse(self.get("correction/preflight?revision=2")["can_preview"])

    def test_correction_stale_and_invalid_requests(self):
        self.studio = Studio(self.app, enable_corrections=True, allow_apply=True)
        self.correction_post("preview", self.correction_request(head=1), 409)
        self.correction_post("preview", self.correction_request(revision=True), 400)
        self.correction_post("preview", self.correction_request(reason=" "), 400)
        self.correction_post("preview", self.correction_request(changes={"total": 1}), 400)
        plan = self.correction_post("preview", self.correction_request())["plan"]
        self.item.price = 99
        self.assertTrue(self.get("correction")["plan"]["stale"])
        self.correction_post("apply", {"id": plan["id"], "confirm": True}, 409)
        self.correction_post("discard", {"id": plan["id"]})
        p = self.get("correction/preflight?revision=2")
        self.assertFalse(p["can_preview"])
        self.assertEqual(p["blockers"][0]["revision"], 3)
        self.assertEqual(self.item.price, 99)

    def test_correction_effect_review_and_no_dispatch(self):
        calls = []
        self.app.register_effect("notify", calls.append)
        self.app.register_action("notice", "1", lambda ctx: ctx.effect("notify", value=1))
        self.app.run("notice", "1")
        self.studio = Studio(self.app, enable_corrections=True, allow_apply=True)
        self.assertTrue(self.get("correction/preflight?revision=2")["effect_review"])
        plan = self.correction_post("preview", self.correction_request())["plan"]
        self.assertTrue(plan["requires_effect_review"])
        self.assertFalse(plan["can_apply"])
        self.correction_post("apply", {"id": plan["id"], "confirm": True}, 409)
        self.assertEqual(calls, [])
        self.assertEqual(self.app.timeline.revision, 3)

    def test_correction_preflight_does_not_run_callbacks(self):
        calls = []
        self.app.register_action("count", "1", lambda ctx: calls.append(1))
        self.app.run("count", "1")
        self.studio = Studio(self.app, enable_corrections=True)
        self.get("correction/preflight?revision=2")
        self.assertEqual(calls, [1])
        self.correction_post("preview", self.correction_request())
        self.assertEqual(calls, [1, 1, 1])

    def scenario_post(self, route, body, status=200):
        code, data, _ = self.studio.web.dispatch("POST", "/api/scenario/" + route,
            body=json.dumps(body).encode(), content_type="application/json")
        self.assertEqual(code, status, data)
        return json.loads(data)

    def scenario_run(self, branch, name="price", arguments=None, status=200):
        return self.scenario_post("run", {"id": branch["id"], "revision": branch["revision"],
            "name": name, "version": "1",
            "arguments": {"item_id": self.item.id, "price": 30} if arguments is None else arguments}, status)

    def test_scenario_default_disabled_and_permission(self):
        self.assertFalse(self.get("scenario")["enabled"])
        self.scenario_post("new", {"base": 2}, 403)
        self.studio = Studio(self.app, enable_scenarios=True)
        self.assertTrue(self.get("overview")["read_only"])
        self.assertTrue(self.get("overview")["scenarios_enabled"])
        action = self.get("scenario/actions")[0]
        self.assertEqual(action["name"], "price")
        self.assertEqual([p["name"] for p in action["parameters"]], ["item_id", "price"])
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        self.assertEqual(self.get("scenario/records")["records"][0]["fields"]["price"], 20)
        branch = self.scenario_run(branch)["scenario"]
        self.assertFalse(branch["can_apply"])
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True}, 403)

    def test_scenario_multistep_preview_discard_and_rollback(self):
        self.studio = Studio(self.app, enable_scenarios=True)
        before = self.app.timeline.history()
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        self.scenario_post("new", {"base": 2}, 409)
        branch = self.scenario_run(branch)["scenario"]
        self.assertEqual(branch["updated"][0]["before"]["fields"]["price"], 20)
        self.assertEqual(branch["updated"][0]["after"]["fields"]["price"], 30)
        self.scenario_run(branch, arguments={}, status=400)
        self.assertEqual(self.get("scenario")["scenario"]["revision"], 1)
        branch = self.scenario_run(branch, arguments={"item_id": self.item.id, "price": 40})["scenario"]
        self.assertEqual(branch["revision"], 2)
        self.assertEqual(len(branch["actions"]), 2)
        self.assertEqual(branch["actions"][1]["result"], 40)
        self.assertEqual(self.get("scenario/records")["records"][0]["fields"]["price"], 40)
        self.scenario_post("discard", {"id": branch["id"], "revision": 1}, 409)
        self.scenario_post("discard", {"id": branch["id"], "revision": 2})
        self.assertIsNone(self.get("scenario")["scenario"])
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 20)

    def test_scenario_visible_field_differences(self):
        self.studio = Studio(self.app, enable_scenarios=True)
        self.app.register_action("secret_change", "1",
            lambda ctx: setattr(ctx.get(self.Item, self.item.id), "token", "new secret"))
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        branch = self.scenario_run(branch, arguments={"item_id": self.item.id, "price": 20.0})["scenario"]
        self.assertEqual(branch["updated"][0]["changed_fields"], ["price"])
        branch = self.scenario_run(branch, name="secret_change", arguments={})["scenario"]
        self.assertEqual(branch["updated"][0]["changed_fields"], ["price"])
        self.assertEqual(branch["updated"][0]["after"]["fields"]["token"], "[REDACTED]")
        branch = self.scenario_run(branch, arguments={"item_id": self.item.id, "price": 20})["scenario"]
        self.assertEqual(branch["updated"][0]["changed_fields"], [])
        self.assertEqual(self.item.price, 20)
        self.assertEqual(self.app.timeline.revision, 2)

    def test_scenario_apply_confirm_and_trace(self):
        self.studio = Studio(self.app, enable_scenarios=True, allow_apply=True)
        self.assertFalse(self.get("overview")["read_only"])
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        branch = self.scenario_run(branch)["scenario"]
        self.assertTrue(branch["can_apply"])
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": False}, 400)
        d = self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True})
        self.assertEqual(d["applied_revision"], 3)
        self.assertIsNone(d["scenario"])
        self.assertEqual(self.item.price, 30)
        commit = self.app.timeline.history()[-1]
        self.assertEqual(commit.action_id, "scenario.commit")
        self.assertEqual(len(commit.inputs["action_trace"]), 1)
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True}, 409)

    def test_scenario_historical_and_stale_application_blocked(self):
        self.studio = Studio(self.app, enable_scenarios=True, allow_apply=True)
        branch = self.scenario_post("new", {"base": 1})["scenario"]
        self.assertTrue(branch["stale"])
        branch = self.scenario_run(branch)["scenario"]
        self.assertFalse(branch["can_apply"])
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True}, 409)
        self.scenario_post("discard", {"id": branch["id"], "revision": 1})
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        branch = self.scenario_run(branch)["scenario"]
        self.item.price = 50
        self.assertTrue(self.get("scenario")["scenario"]["stale"])
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True}, 409)
        self.assertEqual(self.item.price, 50)

    def test_scenario_effect_intents_and_bad_requests(self):
        calls = []
        self.app.register_effect("notify", calls.append)
        self.app.register_action("notify", "1", lambda ctx: ctx.effect("notify", secret="hidden"))
        self.studio = Studio(self.app, enable_scenarios=True, allow_apply=True)
        self.scenario_post("new", {"base": True}, 400)
        branch = self.scenario_post("new", {"base": 2})["scenario"]
        self.scenario_run(branch, name="missing", arguments={}, status=409)
        branch = self.scenario_run(branch, name="notify", arguments={})["scenario"]
        self.assertEqual(len(branch["effects"]), 1)
        self.assertNotIn("payload", branch["effects"][0])
        self.assertFalse(branch["can_apply"])
        self.scenario_post("apply", {"id": branch["id"], "revision": 1, "confirm": True}, 409)
        self.assertEqual(calls, [])
        self.assertEqual(self.app.timeline.effects(), ())

    def replay_post(self, revision, status=200, **extra):
        code, body, _ = self.studio.web.dispatch("POST", "/api/replay",
            body=json.dumps({"revision": revision, **extra}).encode(),
            content_type="application/json")
        self.assertEqual(code, status, body)
        return json.loads(body)

    def test_replay_opt_in_and_preview_never_execute(self):
        calls = []
        self.app.register_action("count", "1", lambda ctx: calls.append(1) or 7)
        self.app.run("count", "1")
        self.assertFalse(self.get("overview")["replay_enabled"])
        d = self.get("replay?revision=3")
        self.assertTrue(d["eligible"])
        self.assertFalse(d["enabled"])
        self.replay_post(3, 403)
        self.assertEqual(calls, [1])
        self.assertEqual(self.app.timeline.revision, 3)

    def test_replay_verification_and_original_parent(self):
        self.item.price = 999
        self.studio = Studio(self.app, enable_replay=True)
        before = self.app.timeline.history()
        d = self.replay_post(2)
        self.assertTrue(d["verified"])
        self.assertEqual(d["head_after"], 3)
        self.assertEqual(d["original"], d["actual"])
        self.assertEqual(d["actual"]["result"], 20)
        self.assertEqual(len(d["checks"]), 3)
        self.assertTrue(all(c["match"] for c in d["checks"]))
        self.assertEqual(d["actual"]["changes"][0]["record"]["fields"]["token"], "[REDACTED]")
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 999)
        self.assertEqual(self.calls, [])

    def test_replay_mismatch_shows_all_comparisons(self):
        factor = [1]
        def calculate(ctx):
            item = ctx.get(self.Item, self.item.id)
            item.price += factor[0]
            return factor[0]
        self.app.register_action("calculate", "1", calculate)
        self.app.run("calculate", "1")
        factor[0] = 2
        self.studio = Studio(self.app, enable_replay=True)
        before = self.app.timeline.history()
        d = self.replay_post(3)
        self.assertEqual(d["outcome"], "mismatch")
        self.assertFalse(d["verified"])
        self.assertEqual([c["match"] for c in d["checks"]], [False, True, False])
        self.assertEqual((d["original"]["result"], d["actual"]["result"]), (1, 2))
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 21)
        self.assertEqual(self.app.log.records()[-1]["event"], "operation.failure")

    def test_replay_failure_and_intent_isolation(self):
        fail = [False]
        dispatched = []
        self.app.register_effect("notify", dispatched.append)
        def action(ctx):
            if fail[0]:
                raise RuntimeError("private traceback")
            return ctx.effect("notify", token="hidden")
        self.app.register_action("notify", "1", action)
        self.app.run("notify", "1")
        self.studio = Studio(self.app, enable_replay=True)
        d = self.replay_post(3)
        self.assertTrue(d["verified"])
        self.assertEqual(d["actual"]["effects"][0]["payload"]["token"], "[REDACTED]")
        self.assertEqual(dispatched, [])
        fail[0] = True
        d = self.replay_post(3)
        self.assertEqual(d["outcome"], "failed")
        self.assertIsNone(d["actual"])
        self.assertEqual(d["checks"], [])
        self.assertNotIn("private traceback", json.dumps(d))
        self.assertEqual(self.app.timeline.effects()[0].status, "pending")

    def test_replay_rejects_invalid_revision_and_missing_version(self):
        self.studio = Studio(self.app, enable_replay=True)
        self.replay_post(True, 400)
        self.replay_post(2, 400, arguments={})
        self.replay_post(99, 404)
        self.replay_post(1, 409)
        self.assertFalse(self.get("replay?revision=1")["eligible"])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "replay.sqlite3"
            app = App("Original", database=path)
            app.register_action("value", "1", lambda ctx: 1)
            app.run("value", "1")
            other = App("Reopened", database=path)
            self.studio = Studio(other, enable_replay=True)
            self.assertFalse(self.get("replay?revision=1")["version_available"])
            self.replay_post(1, 409)

    def test_overview_catalog_and_history(self):
        d = self.get("overview")
        self.assertEqual((d["application"], d["revision"], d["records"],
                          d["models"], d["actions"]), ("Studio test", 2, 1, 1, 1))
        self.assertTrue(d["read_only"])
        catalog = self.get("catalog")
        self.assertEqual(catalog["actions"], [{"name": "price", "version": "1"}])
        self.assertTrue(catalog["models"][0]["fields"][-1]["derived"])
        h = self.get("history?limit=1")
        self.assertEqual(h["items"][0]["revision"], 2)
        self.assertEqual(h["next_before"], 2)
        self.assertEqual(self.get("history?before=2")["items"][0]["revision"], 1)
        self.assertEqual(self.get("revision?revision=2")["inputs"]["result"], 20)

    def test_snapshots_no_derived_or_mutation(self):
        before = self.app.timeline.history()
        self.assertEqual(self.get("state?revision=0")["records"], [])
        p = self.get("state?revision=1&model=Item")["records"][0]
        self.assertEqual(p["fields"], {"price": 10, "token": "[REDACTED]"})
        self.assertEqual(self.get("state")["records"][0]["fields"]["price"], 20)
        self.assertEqual(self.get("state?offset=1")["records"], [])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.item.price, 20)

    def test_snapshot_comparison_and_selected_record(self):
        before = self.app.timeline.history()
        d = self.get("snapshot?revision=2&compare=1&model=Item&selected=" + self.item.id)
        self.assertEqual(d["fields"], ["price", "token"])
        self.assertEqual(d["counts"], {"created": 0, "updated": 1, "deleted": 0, "unchanged": 0})
        row = d["rows"][0]
        self.assertEqual(row["changed_fields"], ["price"])
        self.assertEqual(row["before"]["fields"]["price"], 10)
        self.assertEqual(row["after"]["fields"]["price"], 20)
        self.assertEqual(d["selected"], row)
        self.assertEqual(d["action"], "action:price")
        self.assertEqual(self.get("snapshot?revision=1&compare=2")["rows"][0]["after"]["fields"]["price"], 10)
        self.assertEqual(self.app.timeline.history(), before)
        self.assertEqual(self.calls, [])

    def test_snapshot_created_deleted_and_redacted_changes(self):
        self.item.token = "different secret"
        second = self.app.create(self.Item, price=5)
        self.app.delete(self.item)
        d = self.get("snapshot?revision=5&compare=2")
        self.assertEqual(d["counts"], {"created": 1, "updated": 0, "deleted": 1, "unchanged": 0})
        rows = {r["id"]: r for r in d["rows"]}
        self.assertIsNone(rows[self.item.id]["after"])
        self.assertIsNone(rows[second.id]["before"])
        self.assertEqual(rows[self.item.id]["before"]["fields"]["token"], "[REDACTED]")
        unchanged = self.get("snapshot?revision=3&compare=2&changed=1")
        self.assertEqual(unchanged["rows"], [])
        self.assertEqual(unchanged["counts"]["unchanged"], 1)
        self.assertEqual(self.get("snapshot?search=different%20secret")["total"], 0)

    def test_snapshot_sort_filter_pagination_and_retained_selection(self):
        second = self.app.create(self.Item, price=3)
        third = self.app.create(self.Item, price=100)
        d = self.get("snapshot?revision=4&compare=4&model=Item&sort=price&direction=asc&limit=1&selected=" + third.id)
        self.assertEqual(d["total"], 3)
        self.assertEqual(d["rows"][0]["id"], second.id)
        self.assertEqual(d["selected"]["id"], third.id)
        self.assertEqual(self.get("snapshot?revision=4&compare=4&sort=price&direction=desc&limit=1")["rows"][0]["id"], third.id)
        self.assertEqual(self.get("snapshot?revision=4&compare=4&search=100")["rows"][0]["id"], third.id)
        self.assertEqual(self.get("snapshot?revision=4&compare=4&offset=99&limit=2")["offset"], 2)

    def test_snapshot_type_sensitive_changes(self):
        self.item.price = 20.0
        d = self.get("snapshot?revision=3&compare=2")
        self.assertEqual(d["rows"][0]["changed_fields"], ["price"])
        self.assertEqual(d["rows"][0]["status"], "updated")
        self.assertEqual(self.get("snapshot?revision=0&compare=0")["rows"], [])

    def test_snapshot_ruler_types_and_zero(self):
        empty = App("Empty", clock=lambda: STAMP)
        original = self.studio
        self.studio = Studio(empty)
        self.assertEqual(self.get("snapshot")["ticks"],
                         [{"revision": 0, "action": "Initial state", "kind": "initial"}])
        self.studio = original
        trial = self.app.fork(clock=lambda: STAMP)
        trial.run("price", "1", item_id=self.item.id, price=30)
        trial.commit()
        plan = self.app.correct(revision=1, model=self.Item, record_id=self.item.id,
                                changes={"price": 15}, reason="Fix", actor="tester")
        plan.commit()
        self.app.schedule("price", version="1", at=STAMP,
                          inputs={"item_id": self.item.id, "price": 40})
        self.app.run_due()
        d = self.get("snapshot?revision=4")
        self.assertEqual([t["revision"] for t in d["ticks"]], list(range(7)))
        self.assertEqual([t["kind"] for t in d["ticks"]],
                         ["initial", "other", "action", "scenario", "correction",
                          "scheduler", "scheduler"])
        self.assertEqual(d["selected_kind"], "correction")
        self.assertEqual(self.get("overview")["revision"], 6)

    def test_snapshot_ruler_is_bounded_for_long_history(self):
        for price in range(23):
            self.app.run("price", "1", item_id=self.item.id, price=price)
        d = self.get("snapshot?revision=3")
        ticks = [t["revision"] for t in d["ticks"]]
        self.assertEqual(len(ticks), 13)
        self.assertEqual((ticks[0], ticks[-1]), (0, 25))
        self.assertEqual(ticks, sorted(set(ticks)))
        self.assertEqual(d["selected_kind"], "action")

    def test_snapshot_invalid_options(self):
        for path in ("snapshot?revision=99", "snapshot?compare=99"):
            self.get(path, 404)
        for path in ("snapshot?sort=unknown", "snapshot?direction=wrong",
                     "snapshot?changed=2", "snapshot?compare=-1", "snapshot?limit=101"):
            self.get(path, 400)

    def test_input_validation_and_missing_revisions(self):
        for path in ("state?revision=-1", "state?revision=1&revision=2",
                     "state?limit=101", "history?before=0", "overview?other=1"):
            self.get(path, 400)
        self.get("state?revision=99", 404)
        self.get("revision?revision=99", 404)

    def test_separate_routes_and_no_mutations(self):
        @self.app.post("/api/overview")
        def mutate():
            self.item.price = 999
        status, _, allowed = self.studio.web.dispatch("POST", "/api/overview",
            body=b"{}", content_type="application/json")
        self.assertEqual((status, allowed), (405, ("GET",)))
        self.assertEqual(self.item.price, 20)
        self.get("missing", 404)

    def test_schedule_diagnostics_and_redaction(self):
        self.app.schedule("price", version="1", at=STAMP+timedelta(days=1),
                          inputs={"item_id": self.item.id, "price": 30})
        self.app.log.info("message", password="hidden")
        schedule = self.get("schedules")[0]
        self.assertEqual(schedule["status"], "active")
        self.assertNotIn("inputs", schedule)
        self.assertEqual(self.get("diagnostics")["items"][0]["fields"]["password"], "[REDACTED]")
        self.assertEqual(self.item.price, 20)

    def test_scenario_trace_not_exposed(self):
        branch = self.app.fork()
        branch.run("price", "1", item_id=self.item.id, price=40)
        branch.commit()
        detail = self.get("revision?revision=3")
        self.assertEqual(detail["scenario_actions"], 1)
        self.assertNotIn("action_trace", detail["inputs"])

    def test_stale_sqlite_handle(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "app.sqlite3"
            a = App("A", database=path)
            b = App("B", database=path)
            b.create(b.register(model("Other", value=1)))
            self.studio = Studio(a)
            self.get("overview", 409)

    def test_http_page_and_readonly(self):
        with self.studio.web.server(port=0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path, status, media in (("/", 200, "text/html"),
                                            ("/api/overview", 200, "application/json")):
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        conn.request("GET", path)
                        response = conn.getresponse()
                        data = response.read()
                        self.assertEqual(response.status, status)
                        self.assertTrue(response.getheader("Content-Type").startswith(media))
                        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
                        if path == "/":
                            self.assertIn(b"RTNQ Studio", data)
                            self.assertIn(b"Model Inspector", data)
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
