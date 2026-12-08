"""PERF02-D: comparison equivalence and inspection detachment."""
from dataclasses import asdict
from types import SimpleNamespace
import unittest

from rtnq import App, ReplayMismatch
from rtnq.effects import EffectIntent
from rtnq.replay import _verification_checks, replay_action
from rtnq.scenario import _same_value
from rtnq.timeline import Change, Record


def original_checks(original, actual, result):
    comparisons = (
        ("ordered changes", [asdict(c) for c in original.changes],
         [asdict(c) for c in actual.changes]),
        ("ordered effect intents", [asdict(i) for i in original.effect_intents],
         [asdict(i) for i in actual.effect_intents]),
        ("return value", original.inputs["result"], result),
    )
    return [(label, _same_value(left, right)) for label, left, right in comparisons]



class ReplayComparisonTests(unittest.TestCase):
    def test_comparison_equivalence(self):
        record = Record("r", "Product", {"nested": [True, {"n": 1}]})
        other = Record("r", "Product", {"nested": [1, {"n": 1}]})
        change = Change("update", "r", record)
        deletion = Change("delete", "r", None)
        effect = EffectIntent("e", "notify", {"nested": [1, False]})
        expected = SimpleNamespace(changes=(change, deletion),
                                   effect_intents=(effect,), inputs={"result": [True]})
        cases = [
            (expected, [True]),
            (expected, [1]),
            (SimpleNamespace(changes=(deletion, change), effect_intents=(effect,)), [True]),
            (SimpleNamespace(changes=(Change("update", "r", other), deletion),
                             effect_intents=(effect,)), [True]),
            (SimpleNamespace(changes=(change,), effect_intents=(effect,)), [True]),
            (SimpleNamespace(changes=(change, deletion),
                             effect_intents=(EffectIntent("e", "notify", {"nested": [1, 0]}),)), [True]),
            (SimpleNamespace(changes=(change, deletion), effect_intents=()), [True]),
        ]
        for actual, result in cases:
            with self.subTest(actual=actual, result=result):
                self.assertEqual(_verification_checks(expected, actual, result),
                                 original_checks(expected, actual, result))

    def test_mismatch_inspection_remains_detached(self):
        app = App("Inspection")
        state = {"value": True}

        @app.action("nested", "1")
        def nested(ctx):
            ctx.effect("notify", nested={"items": [state["value"]]})
            return {"items": [state["value"]]}

        app.run("nested", "1")
        before = app.timeline.history()
        state["value"] = 1
        with self.assertRaisesRegex(ReplayMismatch, "ordered effect intents") as caught:
            replay_action(app, 1, inspection=True)
        detail = caught.exception.inspection
        self.assertEqual([entry["match"] for entry in detail["checks"]], [True, False, False])
        detail["actual"]["effects"][0]["payload"]["nested"]["items"].append(9)
        detail["actual"]["result"]["items"].append(9)
        self.assertEqual(app.timeline.history(), before)
        state["value"] = True
        self.assertEqual(app.replay(revision=1).result, {"items": [True]})


if __name__ == "__main__":
    unittest.main()
