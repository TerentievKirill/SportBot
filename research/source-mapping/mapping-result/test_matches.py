from datetime import datetime, timedelta, timezone
import unittest

from resolver import Match, Ref, match_events


OLIMP = "olimpbet"
WINLINE = "winline"
XBET = "xbet"
FLASH = "flashscore"
START = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def event(source, match_id, *, offset=timedelta(), sides=(("a",), ("b",)),
          competition="league", phase="", round="", season="", tz=timezone.utc):
    return Match(
        ref=Ref(source, match_id),
        competition=Ref(source, competition),
        sides=tuple(tuple(Ref(source, name) for name in side) for side in sides),
        starts=(START + offset).astimezone(tz),
        phase=phase,
        round=round,
        season=season,
    )


class MatchEventsTest(unittest.TestCase):
    def assert_groups(self, events, *groups, tolerance=timedelta(hours=2)):
        competitions = {match.competition: match.competition.id for match in events}
        participants = {
            member: member.id
            for match in events
            for side in match.sides
            for member in side
        }
        resolved = match_events(events, competitions, participants, tolerance=tolerance)
        expected = {frozenset(match.ref for match in group) for group in groups}
        self.assertEqual(set(resolved), expected)
        self.assertEqual(len(resolved), len(expected))

    def test_four_sources_with_swapped_sides_and_two_hour_boundary(self):
        olimp = event(OLIMP, "o")
        winline = event(WINLINE, "w", offset=timedelta(hours=1), sides=(("b",), ("a",)))
        xbet = event(XBET, "x", offset=timedelta(hours=1, minutes=15))
        flash = event(FLASH, "f", offset=timedelta(hours=2), tz=timezone(timedelta(hours=5)))
        self.assert_groups([flash, xbet, olimp, winline], (olimp, winline, xbet, flash))

    def test_two_hours_and_one_second_is_outside_default_tolerance(self):
        olimp = event(OLIMP, "o")
        winline = event(WINLINE, "w", offset=timedelta(hours=2, seconds=1))
        self.assert_groups([olimp, winline], (olimp,), (winline,))

    def test_custom_tolerance_changes_the_inclusive_boundary(self):
        olimp = event(OLIMP, "o")
        xbet = event(XBET, "x", offset=timedelta(minutes=15))
        self.assert_groups([olimp, xbet], (olimp, xbet), tolerance=timedelta(minutes=15))
        self.assert_groups([olimp, xbet], (olimp,), (xbet,), tolerance=timedelta(minutes=14))

    def test_two_candidates_from_one_provider_remain_separate(self):
        first = event(OLIMP, "first")
        second = event(OLIMP, "second", offset=timedelta(minutes=90))
        flash = event(FLASH, "f", offset=timedelta(minutes=10))
        self.assert_groups([first, second, flash], (first,), (second,), (flash,))

    def test_time_chain_cannot_bridge_two_hours(self):
        olimp = event(OLIMP, "o")
        winline = event(WINLINE, "w", offset=timedelta(minutes=90))
        flash = event(FLASH, "f", offset=timedelta(hours=3))
        self.assert_groups([olimp, winline, flash], (olimp,), (winline,), (flash,))

    def test_competition_identity_disambiguates_same_teams_and_time(self):
        league = event(OLIMP, "o", competition="league")
        cup = event(OLIMP, "cup", competition="cup")
        flash = event(FLASH, "f", competition="league")
        self.assert_groups([league, cup, flash], (league, flash), (cup,))

    def test_compares_internal_ids_across_different_provider_ids(self):
        olimp = event(OLIMP, "11", competition="12", sides=(("13",), ("14",)))
        flash = event(FLASH, "QRfZv7cY", competition="111", sides=(("222",), ("333",)))
        competitions = {olimp.competition: "league", flash.competition: "league"}
        participants = {
            Ref(OLIMP, "13"): "team_a", Ref(OLIMP, "14"): "team_b",
            Ref(FLASH, "222"): "team_b", Ref(FLASH, "333"): "team_a",
        }
        resolved = match_events([olimp, flash], competitions, participants)
        self.assertEqual(resolved, [frozenset({olimp.ref, flash.ref})])

    def test_phase_conflict_blocks_match(self):
        olimp = event(OLIMP, "o", phase="main")
        flash = event(FLASH, "f", phase="qualifying")
        self.assert_groups([olimp, flash], (olimp,), (flash,))

    def test_round_conflict_blocks_match(self):
        olimp = event(OLIMP, "o", round="1")
        flash = event(FLASH, "f", round="2")
        self.assert_groups([olimp, flash], (olimp,), (flash,))

    def test_season_conflict_blocks_match(self):
        olimp = event(OLIMP, "o", season="2026")
        flash = event(FLASH, "f", season="2026-2027")
        self.assert_groups([olimp, flash], (olimp,), (flash,))

    def test_doubles_requires_correct_side_rosters(self):
        olimp = event(OLIMP, "o", sides=(("a", "b"), ("c", "d")))
        different = event(WINLINE, "w", sides=(("a", "c"), ("b", "d")))
        same = event(FLASH, "f", sides=(("d", "c"), ("b", "a")))
        self.assert_groups([olimp, different, same], (olimp, same), (different,))

    def test_missing_canonical_participant_id_does_not_link(self):
        olimp = event(OLIMP, "o")
        flash = event(FLASH, "f")
        competitions = {olimp.competition: "league", flash.competition: "league"}
        participants = {Ref(src, "a"): "a" for src in (OLIMP, FLASH)}
        resolved = match_events([olimp, flash], competitions, participants)
        self.assertEqual(set(resolved), {frozenset({olimp.ref}), frozenset({flash.ref})})

    def test_same_raw_competition_id_does_not_replace_missing_link(self):
        olimp = event(OLIMP, "o")
        flash = event(FLASH, "f")
        participants = {Ref(src, term): term for src in (OLIMP, FLASH) for term in ("a", "b")}
        resolved = match_events([olimp, flash], {flash.competition: "league"}, participants)
        self.assertEqual(set(resolved), {frozenset({olimp.ref}), frozenset({flash.ref})})


if __name__ == "__main__":
    unittest.main()
