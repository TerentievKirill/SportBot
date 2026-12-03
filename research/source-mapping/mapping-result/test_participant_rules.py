import json
from pathlib import Path
import unittest

from resolver import SOURCES


class ParticipantRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name("participant_rules.json")
        cls.rows = json.loads(path.read_text(encoding="utf-8"))
        cls.by_ref = {
            (row["sport"], source, identifier): row
            for row in cls.rows
            for source in SOURCES
            for identifier in row[source]
        }

    def test_rules_have_distinct_refs_and_only_observed_label_entries(self):
        refs = set()
        self.assertEqual(len({row["id"] for row in self.rows}), len(self.rows))
        for row in self.rows:
            self.assertGreaterEqual(sum(bool(row[source]) for source in SOURCES), 2)
            for source in SOURCES:
                if row[source]:
                    self.assertTrue(row["evidence"][source])
                for identifier in row[source]:
                    ref = (row["sport"], source, identifier)
                    self.assertIsInstance(identifier, str)
                    self.assertTrue(identifier)
                    self.assertNotIn(ref, refs)
                    refs.add(ref)

    def test_partizan_sponsor_name_and_city_are_one_team(self):
        group = self.by_ref["basketball", "flashscore", "GAiz1YL6"]
        self.assertEqual(group["olimpbet"], ["662"])
        self.assertEqual(group["winline"], ["15843794"])
        self.assertEqual(group["xbet"], ["6798"])

    def test_winline_domestic_and_european_team_ids_can_share_one_entity(self):
        domestic = self.by_ref["football", "winline", "16462759"]
        european = self.by_ref["football", "winline", "52339515"]
        self.assertEqual(domestic["id"], european["id"])
        self.assertEqual(domestic["winline_domestic_and_uefa_image_id"], 35)

    def test_antagonists_in_nations_league_keep_separate_identities(self):
        croatia = self.by_ref.get(("football", "olimpbet", "1751"), {})
        portugal = self.by_ref.get(("football", "olimpbet", "1743"), {})
        self.assertNotIn("12711", croatia.get("xbet", []))
        self.assertNotIn("12739", portugal.get("xbet", []))


if __name__ == "__main__":
    unittest.main()
