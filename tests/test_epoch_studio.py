"""Read-only Studio epoch inspection, without loading application source."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import unittest
from unittest.mock import patch

from rtnq.cli import main
from rtnq._epoch_studio import EpochStudio
from test_epoch_recovery import fixture, raw


class EpochStudioTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fixture.sqlite3"
        self.key = fixture(self.path)
        self.before = raw(self.path)
        self.studio = EpochStudio(self.path)

    def get(self, path, status=200):
        code, payload, _ = self.studio.web.dispatch("GET", path)
        self.assertEqual(code, status, payload)
        return json.loads(payload)

    def test_revision_selects_declared_model_version(self):
        prior = self.get("/api/overview?revision=1")
        active = self.get("/api/overview")
        self.assertEqual(prior["models"][0]["version"], "1")
        self.assertEqual(prior["provenance"], "legacy_unverified")
        self.assertEqual(active["models"][0]["version"], "2")
        self.assertEqual(active["epoch_start_revision"], 4)
        self.assertEqual(active["captured_head"], 6)
        self.assertFalse(active["replay_enabled"])
        self.assertIn("No executable binding", active["replay_reason"])
        self.assertEqual(len(active["epochs"]), 2)
        self.assertEqual(self.get("/api/state?revision=1")["records"][0]["fields"], {"stock": 10})
        self.assertEqual(self.get("/api/state")["records"][0]["fields"], {"stock": 19, "currency": "EUR"})

    def test_history_and_no_write_routes(self):
        history = self.get("/api/history?limit=3")
        self.assertEqual([c["revision"] for c in history["items"]], [6, 5, 4])
        self.assertEqual(history["next_before"], 4)
        self.assertFalse(any(c["replay_available"] for c in history["items"]))
        for path in ("/api/overview", "/api/state", "/api/history"):
            status, _, allowed = self.studio.web.dispatch("POST", path, body=b"{}",
                                                          content_type="application/json")
            self.assertEqual((status, allowed), (405, ("GET",)))
        self.get("/api/replay", 404)
        self.get("/api/overview?revision=99", 404)
        self.get("/api/state?limit=101", 400)
        self.assertEqual(raw(self.path), self.before)

    def test_html_view_and_cli_no_project_import(self):
        status, body, _ = self.studio.web.dispatch("GET", "/?revision=1")
        self.assertEqual(status, 200)
        self.assertIn(b"Schema Inspector", body)
        self.assertIn(b"Legacy provenance unverified", body)
        with patch("rtnq.cli.check_project", side_effect=AssertionError("must not import project")):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                result = main(["studio", "--epoch-database", str(self.path), "--inspect"])
            self.assertEqual(result, 0, err.getvalue())
            self.assertEqual(json.loads(out.getvalue().split("STUDIO INSPECT: ")[1])["storage_format"], 2)
            for flag in ("--enable-replay", "--enable-scenarios", "--enable-corrections",
                         "--enable-scheduler", "--allow-apply"):
                with redirect_stderr(StringIO()):
                    self.assertEqual(main(["studio", "--epoch-database", str(self.path), flag]), 1)
        self.assertEqual(raw(self.path), self.before)


if __name__ == "__main__":
    unittest.main()
