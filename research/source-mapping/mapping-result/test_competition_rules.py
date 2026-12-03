import json
from pathlib import Path
import unittest

from resolver import SOURCES


class CompetitionRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name("competition_rules.json")
        cls.rows = json.loads(path.read_text(encoding="utf-8"))
        cls.rules = {row["id"]: row for row in cls.rows}

    def test_rules_have_distinct_refs_and_one_label_for_each_ref(self):
        refs = set()
        self.assertEqual(len(self.rules), len(self.rows))
        for row in self.rows:
            self.assertGreaterEqual(sum(bool(row[source]) for source in SOURCES), 2)
            for source in SOURCES:
                evidence = row["evidence"].get(source, [])
                self.assertEqual(len(evidence), len(row[source]))
                self.assertTrue(all(evidence))
                for identifier in row[source]:
                    ref = (row["sport"], source, identifier)
                    self.assertIsInstance(identifier, str)
                    self.assertTrue(identifier)
                    self.assertNotIn(ref, refs)
                    refs.add(ref)

    def test_same_country_divisions_and_genders_remain_distinct(self):
        self.assertEqual(self.rules["football.germany_bundesliga"]["xbet"], ["96463"])
        self.assertEqual(self.rules["football.germany_bundesliga_2"]["xbet"], ["109313"])
        self.assertEqual(self.rules["volleyball.brazil_top_m"]["flashscore"], ["QeWI9hz2"])
        self.assertEqual(self.rules["volleyball.brazil_top_w"]["flashscore"], ["pQYVZyD2"])

    def test_tennis_singles_and_doubles_remain_distinct(self):
        self.assertEqual(self.rules["tennis.wta125_angers_2026"]["flashscore"], ["MsozfevR"])
        self.assertEqual(self.rules["tennis.wta125_angers_doubles"]["flashscore"], ["SON2kFnr"])

    def test_example_world_cup_id_does_not_create_cross_provider_rule(self):
        self.assertNotIn("football.world_cup", self.rules)
        self.assertTrue(all("lvUBR5F8" not in row["flashscore"] for row in self.rows))


if __name__ == "__main__":
    unittest.main()
