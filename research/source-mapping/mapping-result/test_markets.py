from dataclasses import replace
import unittest

from markets import Market, Selection, Settlement, decimal_line, match_markets, scoped_id


REGULATION = Settlement(
    period="match", time_basis="regulation", scoring="goals",
    tie="draw-is-selection", line_method="none", incomplete="void-if-unfinished",
)


class MarketMatchingTests(unittest.TestCase):
    def setUp(self):
        self.a = Market(
            "olimpbet", "A", "hockey", "1x2", REGULATION,
            (Selection("A-X", "draw"),), scope="event", event_id="event-1",
        )
        self.b = replace(
            self.a, provider="winline", source_id="B",
            selections=(Selection("B-X", "draw"),),
        )

    def test_identical_complete_semantics_join(self):
        result = match_markets([self.a, self.b, self.a])
        self.assertEqual(len(result["markets"]), 1)
        self.assertEqual(len(result["outcomes"]), 1)
        self.assertEqual(result["outcomes"][0]["winline"], ["B-X"])
        self.assertEqual(result["outcomes"][0]["olimpbet"], ["A-X"])
        self.assertEqual(result, match_markets([self.b, self.a]))

    def test_material_rule_differences_stay_separate(self):
        for field, value in (
            ("period", "first-period"), ("time_basis", "overtime-and-shootout"),
            ("scoring", "shots-on-goal"), ("tie", "push"),
            ("line_method", "asian-split"), ("incomplete", "settle-when-decided"),
            ("conditions", ("must-score-first",)), ("incomplete", None),
        ):
            with self.subTest(field=field):
                updated = replace(self.b, settlement=replace(REGULATION, **{field: value}))
                result = match_markets([self.a, updated])
                self.assertEqual(len(result["markets"]), 2)
                self.assertEqual(len(result["outcomes"]), 2)

    def test_duplicate_provider_signature_is_ambiguous(self):
        duplicate = replace(self.a, source_id="another", selections=())
        result = match_markets([self.a, self.b, duplicate])
        self.assertEqual(len(result["markets"]), 3)
        self.assertEqual(len(result["outcomes"]), 2)

    def test_unresolved_market_and_mismatched_scope_do_not_join(self):
        for updated in (
            replace(self.b, settlement=None),
            replace(self.b, scope="definition", event_id=None),
            replace(self.b, event_id="event-2"),
            replace(self.b, event_id=None),
        ):
            with self.subTest(market=updated):
                self.assertEqual(len(match_markets([self.a, updated])["markets"]), 2)

    def test_selection_follows_canonical_participant(self):
        a = replace(self.a, selections=(Selection("A-1", "participant", "p2"),))
        b = replace(self.b, selections=(Selection("B-2", "participant", "p2"),))
        self.assertEqual(len(match_markets([a, b])["outcomes"]), 1)
        b = replace(b, selections=(Selection("B-2", "participant", "p1"),))
        self.assertEqual(len(match_markets([a, b])["outcomes"]), 2)

    def test_unoriented_slot_is_not_matched_in_event_scope(self):
        a = replace(self.a, selections=(Selection("A-1", "home"),))
        b = replace(self.b, selections=(Selection("B-1", "home"),))
        self.assertEqual(len(match_markets([a, b])["outcomes"]), 2)

    def test_scoped_ids_and_decimal_lines(self):
        self.assertEqual(decimal_line("+02,500"), "2.5")
        self.assertEqual(decimal_line("-0.00"), "0")
        self.assertEqual(decimal_line("100"), "100")
        self.assertNotEqual(scoped_id("a,b", "c"), scoped_id("a", "b,c"))
        equivalent = match_markets([replace(self.a, line="2.50"), replace(self.b, line="2,5")])
        self.assertEqual(len(equivalent["markets"]), 1)
        self.assertEqual(len(match_markets([self.a, replace(self.b, line="2.5")])["markets"]), 2)

    def test_conflicting_snapshot_keeps_source_key_singly(self):
        conflict = replace(self.a, settlement=replace(REGULATION, tie="push"))
        result = match_markets([self.a, self.b, conflict])
        self.assertEqual(len(result["markets"]), 2)
        self.assertTrue(all(not (row["olimpbet"] and row["winline"]) for row in result["markets"]))


if __name__ == "__main__":
    unittest.main()
