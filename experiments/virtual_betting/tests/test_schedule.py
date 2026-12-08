import unittest

from schedule import parse_fixture


class ScheduleParsingTests(unittest.TestCase):
    def test_fixture_is_saved_in_utc_and_almaty(self):
        item = {
            "fixture": {"id": 123, "date": "2026-12-09T18:30:00+00:00", "status": {"short": "NS"}},
            "league": {"id": 39, "name": "Premier League", "country": "England"},
            "teams": {"home": {"name": "Home FC"}, "away": {"name": "Away FC"}},
            "goals": {"home": None, "away": None},
        }
        parsed = parse_fixture(item)
        self.assertEqual(parsed["fixture_id"], "123")
        self.assertEqual(parsed["kickoff_utc"], "2026-12-09T18:30:00+00:00")
        self.assertEqual(parsed["kickoff_local"], "2026-12-09T23:30+05:00")
        self.assertEqual(parsed["match_key"], "api-sports:123")

    def test_incomplete_fixture_is_ignored(self):
        self.assertIsNone(parse_fixture({"fixture": {"id": 1}, "teams": {}, "league": {}}))


if __name__ == "__main__":
    unittest.main()
