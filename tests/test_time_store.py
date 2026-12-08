"""Time Store end-to-end API and local HTML integration."""

from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

spec = importlib.util.spec_from_file_location(
    "time_store_demo", Path(__file__).resolve().parents[1] / "examples/time_store/app.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


class TimeStoreTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 29, tzinfo=timezone.utc)
        self.app = demo.create_app(clock=lambda: self.now)
        self.product = next(p for p in self.get("state")["products"] if p["name"] == "Laptop")

    def call(self, path, data=None, status=200):
        method = "GET" if data is None else "POST"
        body = b"" if data is None else json.dumps(data).encode()
        code, raw, _ = self.app.web.dispatch(method, "/api/" + path, body=body,
                                                content_type="application/json")
        self.assertEqual(code, status, raw)
        return json.loads(raw)

    def get(self, path):
        return self.call(path)

    def post(self, path, **data):
        return self.call(path, data)

    def test_seed_dashboard_and_history(self):
        state = self.get("state")
        self.assertEqual((state["revision"], state["inventory"], state["units"]), (3, 7960, 27))
        self.assertEqual(len(self.get("history")), 3)
        self.assertEqual(self.get("state?revision=1")["inventory"], 5000)

    def test_sell_and_replay(self):
        self.assertEqual(self.post("sell", product_id=self.product["id"], count=2)["result"], 2000)
        state = self.get("state")
        self.assertEqual((state["inventory"], state["revenue"], state["revision"]), (5960, 2000, 4))
        self.assertEqual(self.post("replay", revision=4)["result"], 2000)
        self.assertEqual(self.get("state"), state)

    def test_invalid_sales_rollback(self):
        before = self.get("state")
        self.call("sell", {"product_id": self.product["id"], "count": 6}, 400)
        self.call("sell", {"product_id": self.product["id"], "count": True}, 400)
        self.assertEqual(self.get("state"), before)

    def test_add_and_restock(self):
        product = self.call("products", {"name": "Mouse", "price": 50, "quantity": 10}, 201)
        self.post("restock", product_id=product["id"], count=5)
        self.assertEqual(self.get("state")["inventory"], 8710)

    def test_scenario_apply_and_discard(self):
        before = self.get("state")
        p = self.post("scenario", product_id=self.product["id"], price=1500)
        self.assertEqual(p["preview"]["inventory"], 10460)
        self.assertEqual(self.get("state"), before)
        self.post("plan/scenario/discard", id=p["id"])
        p = self.post("scenario", product_id=self.product["id"], price=1500)
        self.post("plan/scenario/commit", id=p["id"])
        self.assertEqual(self.get("state")["inventory"], 10460)

    def test_stale_preview(self):
        p = self.post("scenario", product_id=self.product["id"], price=1500)
        self.post("sell", product_id=self.product["id"], count=1)
        self.call("plan/scenario/commit", {"id": p["id"]}, 409)
        self.assertEqual(self.get("state")["revenue"], 1000)
        self.post("plan/scenario/discard", id=p["id"])

    def test_correction_recalculates_sales_and_preserves_history(self):
        self.post("sell", product_id=self.product["id"], count=2)
        p = self.post("correction", revision=3, product_id=self.product["id"],
                      price=1200, reason="Wrong price")
        self.assertEqual(p["replayed"], 1)
        self.assertEqual(p["preview"]["revenue"], 2400)
        self.assertEqual(self.get("state")["revenue"], 2000)
        self.post("plan/correction/commit", id=p["id"])
        self.assertEqual(self.get("state")["revenue"], 2400)
        self.assertEqual(self.get("state?revision=4")["revenue"], 2000)
        self.assertEqual(self.get("history")[0]["action"], "correction.apply")

    def test_correction_after_applied_scenario(self):
        self.post("sell", product_id=self.product["id"], count=2)
        trial = self.post("scenario", product_id=self.product["id"], price=1500)
        self.post("plan/scenario/commit", id=trial["id"])
        before = self.get("state")
        p = self.post("correction", revision=3, product_id=self.product["id"],
                      price=1200, reason="Wrong price")
        self.assertEqual(p["replayed"], 2)
        self.assertEqual(p["preview"]["revenue"], 2400)
        self.assertEqual(p["preview"]["inventory"], 7460)
        self.assertEqual(self.get("state"), before)
        self.post("plan/correction/commit", id=p["id"])
        self.assertEqual(self.get("state")["revenue"], 2400)
        self.assertEqual(self.get("state?revision=5"), before)
        self.assertEqual(self.get("state")["revision"], 6)

    def test_scheduler_preview_run_cancel(self):
        job = self.post("schedule", product_id=self.product["id"], count=5, minutes=1440)
        before = self.get("state")
        p = self.post("schedule/preview", days=2)
        self.assertEqual(p["runs"], 2)
        self.assertEqual(p["preview"]["units"], 37)
        self.assertEqual(self.get("state"), before)
        self.now += timedelta(days=1)
        self.assertEqual(self.post("schedule/run")["runs"], 1)
        self.assertEqual(self.post("schedule/run")["runs"], 0)
        self.post("schedule/cancel", id=job["id"])
        self.assertEqual(self.get("schedules")[0]["status"], "cancelled")

    def test_correction_blocked_after_schedule_metadata(self):
        self.post("schedule", product_id=self.product["id"], count=1, minutes=1440)
        self.call("correction", {"revision": 3, "product_id": self.product["id"],
                                 "price": 1200, "reason": "Fix"}, 409)

    def test_reopen_does_not_reseed(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "store.sqlite3"
            self.app = demo.create_app(database=path, clock=lambda: self.now)
            p = next(p for p in self.get("state")["products"] if p["name"] == "Laptop")
            self.post("sell", product_id=p["id"], count=1)
            state = self.get("state")
            self.app = demo.create_app(database=path, clock=lambda: self.now)
            self.assertEqual(self.get("state"), state)
            self.assertTrue(self.post("replay", revision=4)["verified"])

    def test_diagnostics_distinguish_modes(self):
        self.post("sell", product_id=self.product["id"], count=1)
        self.post("replay", revision=4)
        self.post("scenario", product_id=self.product["id"], price=1500)
        self.post("correction", revision=3, product_id=self.product["id"], price=1200, reason="Fix")
        self.assertEqual({l["mode"] for l in self.get("logs")}, {"LIVE", "REPLAY", "SIMULATE", "CORRECT"})

    def test_html_and_json_content_types_over_http(self):
        with self.app.web.server(port=0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path, media in (("/", "text/html"), ("/api/state", "application/json")):
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        conn.request("GET", path)
                        response = conn.getresponse()
                        data = response.read()
                        self.assertEqual(response.status, 200)
                        self.assertTrue(response.getheader("Content-Type").startswith(media))
                        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
                        if path == "/":
                            self.assertIn(b"RTNQ Time Store", data)
                            for section in (b"dashboard", b"products", b"timeline", b"replay",
                                            b"scenarios", b"corrections", b"scheduler", b"diagnostics"):
                                self.assertIn(b'id="' + section + b'"', data)
                        else:
                            self.assertEqual(json.loads(data)["inventory"], 7960)
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
