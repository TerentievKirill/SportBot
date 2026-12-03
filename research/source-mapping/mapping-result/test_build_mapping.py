from datetime import datetime, timedelta, timezone
import unittest

from build_mapping import build, fixture_checks, summarize
from identity import Groups, accessory_groups
from model import Event, Feed, Record
from resolver import SOURCES, Ref


class BuildMappingTest(unittest.TestCase):
    def test_four_providers_reach_one_id_only_event(self):
        start = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)
        records = []
        events = []
        competitions = []
        for index, source in enumerate(SOURCES):
            competition = Ref(source, "league")
            alpha, beta = Ref(source, "a"), Ref(source, "b")
            records.extend((
                Record("sports", "football", Ref(source, "sport")),
                Record("competitions", "football", competition),
                Record("participants", "football", alpha, "Alpha FC"),
                Record("participants", "football", beta, "Beta FC"),
            ))
            competitions.append(competition)
            sides = ((alpha,), (beta,)) if index < 2 else ((beta,), (alpha,))
            events.append(Event("football", Ref(source, "match"), competition, sides, start + timedelta(minutes=index * 40)))
        feed = Feed(records, events)
        tolerance = timedelta(hours=2)
        mapping, _ = build([feed], {"football": [tuple(competitions)]}, {}, tolerance)
        self.assertEqual(len(mapping["matches"]), 1)
        match = mapping["matches"][0]
        self.assertEqual(set(match), {"id", "sport", *SOURCES})
        self.assertTrue(all(match[source] == ["match"] for source in SOURCES))
        self.assertEqual(summarize(mapping)["matches"]["groups_by_provider_count"]["4"], 1)
        self.assertEqual(fixture_checks(mapping, [feed], tolerance)["max_kickoff_span_seconds"], 7200)

    def test_player_uses_persistent_team_from_distinct_fixtures(self):
        win_team = Ref("winline", "team")
        x_team, x_first, x_second = [Ref("xbet", name) for name in ("team", "first", "second")]
        team_groups = Groups((win_team, x_team, x_first, x_second))
        team_groups.reviewed((win_team, x_team), "test")
        one, two = Ref("xbet", "event-1"), Ref("xbet", "event-2")
        fixtures = [Event("football", ref, None, ((x_team,), (opponent,)), None)
                    for ref, opponent in ((one, x_first), (two, x_second))]
        win_player, x_player = Ref("winline", "person"), Ref("xbet", "person")
        roster = Record("players", "football", win_player, "Ilya Ivanov", parent=win_team)
        market_player = Record("players", "football", x_player, "Ivanov Ilya", observed_events=(one, two))
        self.assertEqual(accessory_groups({win_player: roster, x_player: market_player}, team_groups, fixtures).groups(),
                         [frozenset({win_player, x_player})])
        one_fixture = Record("players", "football", x_player, "Ivanov Ilya", observed_events=(one,))
        self.assertEqual(len(accessory_groups({win_player: roster, x_player: one_fixture}, team_groups, fixtures).groups()), 2)


if __name__ == "__main__":
    unittest.main()
