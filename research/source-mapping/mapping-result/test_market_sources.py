import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from market_sources import VerifiedMarket, load_market_mappings, source_key
from markets import Settlement


def _write(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class MarketSourceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_olimpbet_keeps_event_subtype_and_virtual_market_context(self):
        folder = self.root / "olimpbet"
        event = {
            "tournament": {"sportId": 100}, "eventType": {"id": 1},
            "probabilities": {"markets": [{
                "marketId": 1000, "originalCategoryId": 1002,
                "probabilities": [
                    {"outcomeTypeId": 1001, "virtualMarketId": "virtual-a", "odd": 2.3},
                    {"outcomeTypeId": 1001, "virtualMarketId": "virtual-b", "odd": 1.5},
                ],
            }]},
        }
        event["linkedEvents"] = [{"eventType": {"id": 2}, "probabilities": event["probabilities"]}]
        _write(folder, "events.json", [event])
        result, _ = load_market_mappings({"olimpbet": folder})
        self.assertEqual(len(result["markets"]), 4)
        self.assertEqual(len(result["outcomes"]), 4)
        self.assertEqual(
            {row["olimpbet"][0] for row in result["markets"]},
            {
                source_key(100, 1, 1000, 1002, "virtual-a"),
                source_key(100, 1, 1000, 1002, "virtual-b"),
                source_key(100, 2, 1000, 1002, "virtual-a"),
                source_key(100, 2, 1000, 1002, "virtual-b"),
            },
        )
        for row in (*result["markets"], *result["outcomes"]):
            self.assertEqual(set(row), {"id", "sport", "olimpbet", "winline", "xbet", "flashscore"})
            self.assertEqual(row["sport"], "football")

    def test_xbet_scopes_rules_by_game_type_period_and_group(self):
        folder = self.root / "xbet"
        _write(folder, "events.json", [])
        _write(folder, "events/1-105759.json", [{
            "sports": [{"id": 1, "ligas": [{"subLigas": [{"games": [{"id": 10}]}]}]}],
        }])
        groups = [{
            "groupId": 1, "shortGroupId": 2, "groupRuleId": 3,
            "events": [[{"type": 1, "ruleId": 6}, {"type": 1, "ruleId": 7}]],
        }]
        _write(folder, "matches/10.json", {
            "id": 10,
            "eventGroups": groups,
            "subGamesForMainGame": [
                {"id": 11, "period": 1, "eventGroups": groups},
                {"id": 12, "gameTypeId": 2, "eventGroups": groups},
                {"id": 13, "gameTypeId": 2, "eventGroups": [{**groups[0], "shortGroupId": 8}]},
            ],
        })
        result, stats = load_market_mappings({"xbet": folder})
        self.assertEqual(len(result["markets"]), 4)
        self.assertEqual(len(result["outcomes"]), 8)
        self.assertEqual(stats["xbet"]["market_with_rule_code"], 4)
        self.assertIn(source_key(1, None, 1, 1, 2, 3, 1, 6), {r["xbet"][0] for r in result["outcomes"]})

    def test_winline_reused_outcome_type_is_scoped_by_market_and_sport(self):
        folder = self.root / "winline"
        _write(folder, "catalog.json", {"categories": [{"id": 10, "name": "Киберфутбол"}]})
        _write(folder, "events.json", [
            {"sport_id": 149, "category_id": 1, "markets": [
                {"id": 1, "outcomes": [{"id": 1, "odds": 1.2}]},
                {"id": 7, "outcomes": [{"id": 1, "odds": 2.1}]},
            ]},
            {"sport_id": 102, "category_id": 2, "markets": [{"id": 1, "outcomes": [{"id": 1}]}]},
            {"sport_id": 149, "category_id": 10, "markets": [{"id": 9, "outcomes": [{"id": 1}]}]},
        ])
        result, _ = load_market_mappings({"winline": folder})
        self.assertEqual(
            {r["winline"][0] for r in result["outcomes"]},
            {source_key(149, 1, 1), source_key(149, 7, 1), source_key(102, 1, 1)},
        )

    def test_verified_configuration_is_required_for_cross_book_mapping(self):
        winline = self.root / "winline"
        olimpbet = self.root / "olimpbet"
        _write(winline, "events.json", [{
            "sport_id": 149, "markets": [{"id": 1, "outcomes": [{"id": 2}]}],
        }])
        _write(olimpbet, "events.json", [{
            "tournament": {"sportId": 100}, "eventType": {"id": 1},
            "probabilities": {"markets": [{
                "marketId": 1000, "originalCategoryId": 1000, "probabilities": [{"outcomeTypeId": 1001}],
            }]},
        }])
        paths = {"winline": winline, "olimpbet": olimpbet}
        unresolved, _ = load_market_mappings(paths)
        self.assertEqual(len(unresolved["markets"]), 2)
        rules = Settlement("match", "regulation", "goals", "draw-is-selection", "none", "void-if-unfinished")
        profiles = {
            ("winline", source_key(149, 1)): VerifiedMarket("1x2", rules, {source_key(149, 1, 2): "draw"}),
            ("olimpbet", source_key(100, 1, 1000, 1000, None)): VerifiedMarket(
                "1x2", rules, {source_key(100, 1, 1000, 1000, None, 1001): "draw"}
            ),
        }
        resolved, _ = load_market_mappings(paths, profiles=profiles)
        self.assertEqual(len(resolved["markets"]), 1)
        self.assertEqual(len(resolved["outcomes"]), 1)

    def test_zip_input_selects_the_larger_complete_olimpbet_run(self):
        archive = self.root / "olimpbet.zip"
        prefix = "olimpbet/research_raw/olimpbet"
        with ZipFile(archive, "w") as payload:
            payload.writestr(f"{prefix}/large/events.json", "[]")
            payload.writestr(f"{prefix}/large/matches/1.json", json.dumps({
                "tournament": {"sportId": 100}, "eventType": {"id": 1},
                "probabilities": {"markets": [{"marketId": 1}]},
            }))
            payload.writestr(f"{prefix}/small/events.json", "[]")
        result, stats = load_market_mappings({"olimpbet": archive})
        self.assertEqual(stats["olimpbet"]["runs"], ["large"])
        self.assertEqual(len(result["markets"]), 1)


if __name__ == "__main__":
    unittest.main()
