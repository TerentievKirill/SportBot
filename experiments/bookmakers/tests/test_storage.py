from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from storage import connect, save


class StorageTest(unittest.TestCase):
    def test_resume_repeat_and_reschedule(self):
        with TemporaryDirectory() as directory, closing(connect(Path(directory) / "test.db")) as db:
            record = {
                "external_id": "test-id",
                "home": "Test Home",
                "away": "Test Away",
                "kickoff": "2030-01-01T12:00:00",
                "kickoff_raw": "1 January 12:00",
                "observed_at": "2029-12-30T12:00:00+00:00",
            }
            event = save(db, record, "schedule")
            record["odds"] = [{"market": "Test market", "outcome": "Home", "price": "2.00"}]
            self.assertEqual(save(db, record, "first"), event)
            self.assertEqual(save(db, record, "first"), event)
            record.update(kickoff="2030-01-01T13:00:00", kickoff_raw="1 January 13:00",
                          observed_at="2029-12-31T12:00:00+00:00")
            record["odds"] = [{"market": "Test market", "outcome": "Home", "price": "2.10"}]
            self.assertEqual(save(db, record, "second"), event)
            self.assertEqual(db.execute("SELECT count(*) FROM matches").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM teams").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM odds_snapshots").fetchone()[0], 2)
            self.assertEqual([row[0] for row in db.execute("SELECT price FROM odds ORDER BY id")],
                             ["2.00", "2.10"])
            self.assertEqual(tuple(db.execute(
                "SELECT old_kickoff, new_kickoff FROM kickoff_changes"
            ).fetchone()), ("2030-01-01T12:00:00", "2030-01-01T13:00:00"))
