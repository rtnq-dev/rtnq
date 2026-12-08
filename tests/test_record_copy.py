"""PERF02-B1: scalar record copy equivalence and detachment."""
from copy import deepcopy
import unittest

from rtnq.timeline import Record, Timeline, _copy_record


class RecordCopyTests(unittest.TestCase):
    def test_scalar_record(self):
        record = Record("id", "Product", {"a": None, "b": True, "c": 42,
                                         "d": 1.5, "e": "text"})
        clone = _copy_record(record)
        self.assertEqual(clone, deepcopy(record))
        self.assertIsNot(clone, record)
        self.assertIsNot(clone.fields, record.fields)
        clone.fields["c"] = 0
        self.assertEqual(record.fields["c"], 42)

    def test_nested_and_alias_fallback(self):
        shared = [1, {"a": 2}]
        record = Record("id", "Product", {"a": shared, "b": shared})
        clone = _copy_record(record)
        self.assertEqual(clone, deepcopy(record))
        self.assertIs(clone.fields["a"], clone.fields["b"])
        clone.fields["a"][1]["a"] = 9
        self.assertEqual(shared[1]["a"], 2)

    def test_runtime_copy_isolation(self):
        timeline = Timeline()
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=100, stock=10)
            tx.get(rid).fields["price"] = -1
            tx.all()[0].fields["stock"] = -1
            self.assertEqual(tx.get(rid).fields, {"price": 100, "stock": 10})
        timeline._get_current(rid).fields["price"] = -1
        timeline._all_current()[0].fields["stock"] = -1
        self.assertEqual(timeline.at().get(rid).fields, {"price": 100, "stock": 10})
        with timeline.transaction() as tx:
            tx.update(rid, data={"nested": [1]})
            tx.get(rid).fields["data"]["nested"].append(2)
        self.assertEqual(timeline.at().get(rid).fields["data"], {"nested": [1]})
        self.assertEqual(timeline.at(revision=1).get(rid).fields["price"], 100)

    def test_validator_receives_detached_record(self):
        timeline = Timeline()
        def validate(records):
            records[0].fields["price"] = -1
        timeline._validate_records = validate
        with timeline.transaction() as tx:
            rid = tx.create("Product", price=100)
        self.assertEqual(timeline.at().get(rid).fields["price"], 100)


if __name__ == "__main__":
    unittest.main()
