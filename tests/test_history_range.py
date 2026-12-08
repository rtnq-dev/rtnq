"""Bounded history copies only requested committed revisions."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from rtnq import Timeline, HistoryUnavailable
import rtnq.timeline as module

STAMP=datetime(2026,11,29,tzinfo=timezone.utc)


class HistoryRangeTests(unittest.TestCase):
    def populate(self,timeline):
        with timeline.transaction(action="create",inputs={"tags":["original"]}) as tx:
            rid=tx.create("Product",tags=["original"],price=1)
        for i in range(2,6):
            with timeline.transaction(action="reprice") as tx:
                tx.update(rid,price=i)
        return rid

    def test_ranges_and_detachment(self):
        timeline=Timeline(clock=lambda:STAMP)
        rid=self.populate(timeline)
        full=timeline.history()
        self.assertEqual(timeline.history(after=2,through=4),full[2:4])
        self.assertEqual(timeline.history(after=3),full[3:])
        self.assertEqual(timeline.history(through=1),full[:1])
        self.assertEqual(timeline.history(after=5),())
        self.assertEqual(timeline.history(through=0),())
        part=timeline.history(through=1)
        part[0].inputs["tags"].append("changed")
        part[0].changes[0].record.fields["tags"].append("changed")
        self.assertEqual(timeline.history(),full)
        self.assertEqual(timeline.at().get(rid).fields["tags"],["original"])

    def test_invalid_intervals_and_empty(self):
        timeline=Timeline()
        self.assertEqual(timeline.history(),())
        self.assertEqual(timeline.history(after=0,through=0),())
        for args in ({"after":True},{"through":False},{"after":-1},
                     {"after":1},{"through":1},{"after":"0"},{"through":0.0}):
            with self.subTest(args=args),self.assertRaises(HistoryUnavailable):
                timeline.history(**args)
        self.populate(timeline)
        with self.assertRaises(HistoryUnavailable):
            timeline.history(after=3,through=2)

    def test_copies_only_selected_commits(self):
        timeline=Timeline(clock=lambda:STAMP)
        self.populate(timeline)
        original=module.deepcopy
        with patch.object(module,"deepcopy",wraps=original) as copy:
            result=timeline.history(after=3,through=4)
            copy.assert_called_once()
            self.assertEqual([c.revision for c in copy.call_args.args[0]],[4])
        self.assertEqual([c.revision for c in result],[4])

    def test_scenario_local_and_closed(self):
        timeline=Timeline(clock=lambda:STAMP)
        rid=self.populate(timeline)
        branch=timeline.fork()
        with branch.transaction() as tx:
            tx.update(rid,price=6)
        with branch.transaction() as tx:
            tx.update(rid,price=7)
        self.assertEqual([c.revision for c in branch.history(after=1)],[2])
        self.assertEqual(branch.history(through=0),())
        self.assertEqual(timeline.revision,5)
        branch.discard()

    def test_reopened_and_staged(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/"history.sqlite3"
            timeline=Timeline(database=path,clock=lambda:STAMP)
            rid=self.populate(timeline)
            opened=Timeline(database=path,database_mode="existing",clock=lambda:STAMP)
            self.assertEqual(opened.history(after=3),timeline.history(after=3))
            with opened.transaction() as tx:
                tx.update(rid,price=8)
                self.assertEqual(opened.history(after=5),())
            self.assertEqual([c.revision for c in opened.history(after=5)],[6])


if __name__=="__main__":
    unittest.main()
