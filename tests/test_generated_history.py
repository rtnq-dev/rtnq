"""Seeded generated transaction sequences against an independent state model."""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from rtnq import Timeline


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)
SEEDS = (7, 42, 2026, 65537)
ROUNDS = 60


class AbortTransaction(Exception):
    pass


class GeneratedHistoryTests(unittest.TestCase):
    def assert_state(self, live, expected, revision=None):
        snapshot = live.at(revision=revision)
        self.assertEqual(snapshot.revision, live.revision if revision is None else revision)
        actual = {r.id: r.fields for r in snapshot.all("Item")}
        self.assertEqual(actual, expected)
        self.assertEqual(len(snapshot.all()), len(expected))

    def exercise(self, seed, database=None):
        rng = Random(seed)
        live = Timeline(database=database, clock=lambda: STAMP)
        expected = {}
        snapshots = [{}]
        expected_effects = 0
        for step in range(ROUNDS):
            with self.subTest(seed=seed, step=step):
                candidate = deepcopy(expected)
                abort = step % 7 == 3
                add_effect = step % 5 == 0
                try:
                    with live.transaction(action="generated", inputs={"step": step}) as tx:
                        for _ in range(rng.randint(1, 4)):
                            operation = rng.choice(("create", "update", "delete")) if candidate else "create"
                            if operation == "create":
                                data = {"value": rng.randint(-100, 100), "tags": [step, "new"]}
                                key = tx.create("Item", **data)
                                candidate[key] = deepcopy(data)
                                data["tags"].append("detached")
                            elif operation == "update":
                                key = rng.choice(list(candidate))
                                value = rng.randint(-100, 100)
                                tx.update(key, value=value)
                                candidate[key]["value"] = value
                            else:
                                key = rng.choice(list(candidate))
                                tx.delete(key)
                                del candidate[key]
                        if add_effect:
                            tx.effect("test-only", step=step)
                        self.assertEqual({r.id: r.fields for r in tx.all()}, candidate)
                        self.assert_state(live, expected)
                        if abort:
                            raise AbortTransaction()
                except AbortTransaction:
                    self.assertTrue(abort)
                else:
                    self.assertFalse(abort)
                    expected = candidate
                    snapshots.append(deepcopy(expected))
                    expected_effects += int(add_effect)
                self.assertEqual(live.revision, len(snapshots) - 1)
                self.assert_state(live, expected)
                if database is not None and step % 10 == 0:
                    live = Timeline(database=database, clock=lambda: STAMP)
                    self.assert_state(live, expected)

        if database is not None:
            reopened = Timeline(database=database, clock=lambda: STAMP)
            self.assertEqual(reopened.history(), live.history())
            live = reopened
        self.assertEqual(len(live.effects()), expected_effects)
        self.assertTrue(all(e.status == "pending" for e in live.effects()))
        for revision, state in enumerate(snapshots):
            self.assert_state(live, state, revision=revision)
        self.assertEqual([c.parent_revision for c in live.history()],
                         list(range(len(snapshots) - 1)))
        self.assert_state(live, expected)

    def test_generated_memory_history(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.exercise(seed)

    def test_generated_sqlite_history(self):
        for seed in SEEDS:
            with self.subTest(seed=seed), TemporaryDirectory() as folder:
                self.exercise(seed, Path(folder) / "generated.sqlite3")


if __name__ == "__main__":
    unittest.main()
