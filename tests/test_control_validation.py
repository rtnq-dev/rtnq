"""VS03: validate four modes using the synthetic Control validation fixture."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtnq import App, RuleViolation
from fixtures.control.actions import register_actions, register_correction_policy
from fixtures.control.models import MODELS, Line, Workpiece, Observation

START = datetime(2026, 12, 3, tzinfo=timezone.utc)


class ControlValidationTests(unittest.TestCase):
    def open(self, database=None, *, existing=False):
        app = App("Control validation", database=database,
                  database_mode="existing" if existing else "open_or_create",
                  clock=lambda: self.now)
        for definition in MODELS:
            app.register(definition)
        register_actions(app)
        register_correction_policy(app)
        return app

    def setUp(self):
        self.now = START

    def seed(self, app):
        ids = app.run("fixture.seed", "1")
        return ids["line_id"], ids["stations"]["INSPECT"], ids["stations"]["INFEED"]

    def prepare(self, app, line, serial):
        piece = app.run("piece.feed", "1", line_id=line, serial=serial)
        app.run("piece.advance_to_inspection", "1", piece_id=piece)
        return piece

    def measure(self, view, piece, station, sample, mass):
        return view.run("sensor.measure", "1", piece_id=piece, station_id=station,
                        sample_no=sample, mass_mg=mass)

    def unchanged(self, app, call):
        before = app.timeline.history()
        with self.assertRaises(RuleViolation):
            call()
        self.assertEqual(app.timeline.history(), before)

    def test_process_boundaries_and_rejected_transitions(self):
        for backend in ("memory", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as folder:
                app = self.open(Path(folder) / "control.sqlite3" if backend == "sqlite" else None)
                line, station, wrong = self.seed(app)
                self.unchanged(app, lambda: app.run("piece.feed", "1", line_id=line, serial="W-0"))
                app.run("line.start", "1", line_id=line)
                for i, (mass, expected) in enumerate(
                    [(98999, "REJECTED"), (99000, "ACCEPTED"), (100000, "ACCEPTED"),
                     (101000, "ACCEPTED"), (101001, "REJECTED")], 1
                ):
                    piece = self.prepare(app, line, f"W-{i}")
                    self.unchanged(app, lambda: app.run("piece.feed", "1", line_id=line, serial="other"))
                    self.unchanged(app, lambda: app.run("quality.classify", "1", piece_id=piece))
                    self.unchanged(app, lambda: self.measure(app, piece, wrong, i, mass))
                    self.unchanged(app, lambda: self.measure(app, piece, station, i + 1, mass))
                    app.run("line.pause", "1", line_id=line)
                    self.unchanged(app, lambda: self.measure(app, piece, station, i, mass))
                    app.run("line.start", "1", line_id=line)
                    observation = self.measure(app, piece, station, i, mass)
                    self.unchanged(app, lambda: self.measure(app, piece, station, i, mass))
                    self.assertEqual(app.run("quality.classify", "1", piece_id=piece), expected)
                    self.assertEqual(app.replay(revision=app.timeline.revision).result, expected)
                    self.assertEqual(app.get(Observation, observation).mass_mg, mass)
                    self.assertEqual(app.get(Line, line).cycle, i)
                    self.unchanged(app, lambda: app.run("quality.classify", "1", piece_id=piece))
                self.unchanged(app, lambda: app.run("piece.feed", "1", line_id=line, serial="W-1"))
                self.assertEqual(app.query(Workpiece).count(), 5)
                self.assertEqual(app.query(Observation).count(), 5)

    def test_reopen_replay_simulation_and_correction(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "control.sqlite3"
            app = self.open(path)
            line, station, wrong = self.seed(app)
            app.run("line.start", "1", line_id=line)
            piece = self.prepare(app, line, "W-1")
            base = app.timeline.revision
            observation = self.measure(app, piece, station, 1, 105000)
            measured = app.timeline.revision
            self.assertEqual(app.run("quality.classify", "1", piece_id=piece), "REJECTED")
            original = app.timeline.history()
            app = self.open(path, existing=True)
            self.assertEqual(app.replay(revision=measured).result, observation)
            self.assertEqual(app.replay(revision=measured + 1).result, "REJECTED")
            branch = app.fork(revision=base, clock=lambda: self.now)
            try:
                alternative = self.measure(branch, piece, station, 1, 100000)
                self.assertEqual(branch.run("quality.classify", "1", piece_id=piece), "ACCEPTED")
                self.assertEqual(branch.get(Observation, alternative).mass_mg, 100000)
                self.assertEqual(app.get(Workpiece, piece).phase, "REJECTED")
                self.assertEqual(app.timeline.history(), original)
            finally:
                branch.discard()
            def correction(**changes):
                return app.correct(revision=measured, model=Observation, record_id=observation,
                                   changes=changes, actor="validation", reason="Synthetic sensor error")
            self.unchanged(app, lambda: correction(station_id=wrong))
            plan = correction(mass_mg=100000)
            self.assertEqual(plan.at(revision=measured).get(Workpiece, piece).phase, "MEASURED")
            self.assertEqual(plan.at().get(Workpiece, piece).phase, "ACCEPTED")
            self.assertEqual(plan.at().get(Observation, observation).mass_mg, 100000)
            self.assertEqual(plan.at().get(Line, line).cycle, 1)
            self.assertEqual(app.timeline.history(), original)
            self.assertEqual(plan.commit(), measured + 2)
            reopened = self.open(path, existing=True)
            self.assertEqual(reopened.timeline.history(through=measured + 1), original)
            self.assertEqual(reopened.get(Workpiece, piece).phase, "ACCEPTED")
            self.assertEqual(reopened.get(Observation, observation).mass_mg, 100000)
            self.assertEqual(reopened.at(revision=measured + 1).get(Workpiece, piece).phase, "REJECTED")
            self.assertEqual(reopened.get(Line, line).cycle, 1)
            self.assertEqual(reopened.timeline.effects(), ())

    def test_scheduled_measurement_failure_and_simulation(self):
        app = self.open()
        line, station, _ = self.seed(app)
        app.run("line.start", "1", line_id=line)
        piece = self.prepare(app, line, "W-1")
        due = START + timedelta(seconds=1)
        job = app.schedule("sensor.measure", version="1", at=due,
                           inputs={"piece_id": piece, "station_id": station,
                                   "sample_no": 1, "mass_mg": 100000})
        preview = app.simulate_schedule(until=due)
        self.assertEqual(len(preview.runs), 1)
        self.assertEqual(preview.state.get(Workpiece, piece).phase, "MEASURED")
        self.assertEqual(app.get(Workpiece, piece).phase, "INSPECTION")
        app.run("line.pause", "1", line_id=line)
        self.now = due
        self.unchanged(app, app.run_due)
        self.assertEqual(app.schedules()[0].id, job.id)
        self.assertEqual(app.schedules()[0].next_at, due)
        app.run("line.start", "1", line_id=line)
        run, = app.run_due()
        self.assertEqual(app.replay(revision=run.revision).result, run.result)
        self.assertEqual(app.run_due(), ())
        self.assertEqual(app.run("quality.classify", "1", piece_id=piece), "ACCEPTED")


if __name__ == "__main__":
    unittest.main()
