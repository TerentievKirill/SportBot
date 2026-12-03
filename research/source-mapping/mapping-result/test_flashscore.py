from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from flashscore import parse_flashscore
from resolver import Ref


class FlashscoreTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def test_deduplicates_daily_and_html_and_keeps_permanent_competition_id(self):
        header = (
            "ZA÷EUROPE: Conference League - Qualification¬ZEE÷TempleID¬"
            "ZC÷PlayoffS¬ZE÷Season01¬ZY÷Europe¬ZL÷/football/europe/conference-league/¬"
        )
        match = (
            "AA÷Match001¬AD÷1796315400¬PX÷HomeTeam¬PY÷AwayTeam¬"
            "JA÷HomeSlot¬JB÷AwaySlot¬AE÷Home¬AF÷Away¬ER÷Round 2¬"
        )
        feed = "SA÷1¬~" + header + "~" + match + "~"
        self.write("football/daily_0.txt", feed)
        self.write("football/leagues/europe_conference/fixtures.html",
                   '<div class="heading__info">2026/2027</div>'
                   '<script>window.tournamentId = "Season01"; info = {data: `' + feed + '`};</script>')
        bundle = parse_flashscore(self.root)
        competition, = [record for record in bundle.records if record.section == "competitions"]
        event, = bundle.events
        self.assertEqual(competition.ref, Ref("flashscore", "TempleID"))
        self.assertEqual(competition.name, "Conference League")
        self.assertEqual(event.competition, competition.ref)
        self.assertEqual(event.phase, "qualifying")
        self.assertEqual(event.round, "2")
        self.assertEqual(event.season, "2026-2027")
        self.assertEqual(event.starts, datetime.fromtimestamp(1796315400, timezone.utc))
        self.assertEqual({record.ref.id for record in bundle.records if record.section == "participants"},
                         {"HomeTeam", "AwayTeam"})

    def test_doubles_use_native_athlete_ids_and_preserve_pairs(self):
        self.write("tennis/daily_0.txt", (
            "SA÷2¬~ZA÷CHALLENGER WOMEN - DOUBLES: Town (France), hard¬ZEE÷CupDbl01¬"
            "~AA÷Match002¬AD÷1796315400¬PX÷AthleteA/AthleteB¬PY÷AthleteC/AthleteD¬"
            "FH÷One A.¬FJ÷Two B.¬FK÷Three C.¬FL÷Four D.¬"
        ))
        bundle = parse_flashscore(self.root)
        event, = bundle.events
        competitors = tuple(tuple(ref.id for ref in side) for side in event.sides)
        self.assertEqual(competitors, (("AthleteA", "AthleteB"), ("AthleteC", "AthleteD")))
        self.assertEqual({record.kind for record in bundle.records if record.section == "participants"}, {"athlete"})
        tournament, = [record for record in bundle.records if record.section == "competitions"]
        self.assertEqual((tournament.kind, tournament.country, tournament.gender), ("doubles", "France", "W"))

    def test_player_uid_and_team_use_different_paths_and_venue_labels_stay_out(self):
        self.write("football/events.json", [{
            "AA": "Match003", "AD": "1796315400", "PX": "HomeTeam", "PY": "AwayTeam",
            "JA": "HomeSlot", "JB": "AwaySlot", "AE": "Home", "AF": "Away",
        }])
        self.write("football/matches/Match003/lineups.json", {"data": {"findEventById": {
            "eventParticipants": [{"id": "HomeSlot", "lineup": {"players": [{
                "id": "ScopedID", "participantId": "Player01", "listName": "Player A.",
                "participant": {"url": "player-alice"}, "gender": "WOMEN",
            }]}}],
        }}})
        self.write("football/matches/Match003/summary.txt", "MIT÷VEN¬MIV÷Stadium¬MIT÷TWN¬MIV÷City¬")
        bundle = parse_flashscore(self.root)
        player, = [record for record in bundle.records if record.section == "players"]
        self.assertEqual(player.ref.id, "Player01")
        self.assertEqual(player.parent, Ref("flashscore", "HomeTeam"))
        self.assertIn("player alice", player.aliases)
        self.assertEqual(bundle.details["football"]["venue_city_labels_without_ids"], 1)
        self.assertEqual(bundle.details["football"]["city_labels_without_ids"], 1)
        self.assertFalse(any(record.section in {"venues", "cities"} for record in bundle.records))

    def test_reads_zip_and_rejects_parent_path_traversal(self):
        archive = self.root / "fixture.zip"
        manifest = {"source": "flashscore", "complete_run": False, "full_tz_coverage_verified": False,
                    "requests": [{"http": "200"}, {"http": "404"}], "errors": ["Fixture unavailable"],
                    "coverage": {"hockey": {"tournaments": [{"fixtures": {"expected": 2, "received": 1}}]}}}
        with ZipFile(archive, "w") as payload:
            payload.writestr("flashscore/snapshot/manifest.json", json.dumps(manifest))
            payload.writestr("flashscore/snapshot/hockey/catalog.json", "[]")
        bundle = parse_flashscore(archive)
        sport, = bundle.records
        self.assertEqual(sport.ref, Ref("flashscore", "4"))
        details, = bundle.details["manifests"]
        self.assertFalse(details["complete_run"])
        self.assertEqual(details["request_status_counts"], {"200": 1, "404": 1})
        self.assertEqual(details["collector_coverage"]["hockey"]["fixtures"]["received"], 1)
        with ZipFile(archive, "a") as payload:
            payload.writestr("flashscore/../../escaped.txt", "should not be written")
        with self.assertRaisesRegex(ValueError, "Unsafe archive member"):
            parse_flashscore(archive)
