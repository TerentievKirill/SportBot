"""Clean-database client scope and safe cross-provider identity tests (offline)."""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))

from catalog_db import init_catalog
from competition_scope import classify
from scoped_ingest import import_target_fixture


class ScopedImportTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        init_catalog(self.db)

    def tearDown(self):
        self.db.close()

    def fixture(self, *, provider="sportapi", sport="football", fixture_id=1,
                league_id=24, league_name="Premier League", league_country="England",
                home="Chelsea", away="Liverpool", home_id=10, away_id=11,
                kickoff="2026-12-05T12:30:00Z"):
        return import_target_fixture(self.db,provider=provider,sport=sport,
            fixture_id=fixture_id,league_id=league_id,league_name=league_name,
            league_country=league_country,home_name=home,away_name=away,
            home_id=home_id,away_id=away_id,kickoff=kickoff,
            status="Scheduled",season="2026")

    def count(self, table):
        return self.db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]

    def test_out_of_scope_events_create_no_teams_competitions_or_matches(self):
        bad=self.fixture(league_id=923,league_name="Greek Super League",
                         league_country="Greece",home="PAOK",away="Olympiakos")
        self.assertEqual("skipped",bad.status)
        for table in ("teams","competitions","canonical_matches","team_external_ids"):
            self.assertEqual(0,self.count(table),table)

    def test_country_and_provider_id_disambiguate_premier_league(self):
        self.assertIsNone(classify("football","sportsapi_app",99,"Premier League",None).scope)
        self.assertIsNotNone(classify("football","sportapi",24,"Premier League",None).scope)
        self.assertIsNotNone(classify("football","api-sports",39,"Premier League",None).scope)
        self.assertIsNone(classify("football","api-sports",39,"Premier League","Russia").scope)
        self.assertIsNone(classify("football","api-sports",39,"Serie A","England").scope)
        self.assertIsNone(classify("football","sportapi",None,"Serie A","Brazil").scope)
        self.assertIsNotNone(classify("football","sportapi",None,"Serie A","Italy").scope)

    def test_men_only_sports_dismiss_womens_and_youth_fixtures(self):
        self.assertEqual("skipped",self.fixture(league_name="Women's Super League",
                         league_id=80,home="Chelsea Women",away="Arsenal Women").status)
        self.assertEqual("skipped",self.fixture(league_name="Premier League U19",
                         league_id=80,home="Chelsea U19",away="Arsenal U19").status)
        self.assertEqual("skipped",self.fixture(league_name="Friendly",
                         league_id=80,home="Chelsea",away="Arsenal").status)
        self.assertEqual(0,self.count("teams"))

    def test_allowed_womens_volleyball_and_basketball_are_labeled(self):
        a=self.fixture(sport="volleyball",league_id=120,league_name="TAURON Liga Women",
                       league_country="Poland",home="Rzeszow",away="Wroclaw")
        b=self.fixture(sport="basketball",league_id=359,league_name="Euroleague Women",
                       league_country="Europe",home="Team C",away="Team D")
        self.assertEqual((a.status,b.status),("stored","stored"))
        self.assertEqual({"women"},{r[0] for r in self.db.execute("SELECT gender FROM teams")})
        self.assertEqual(4,self.count("teams"))

    def test_tennis_itf_doubles_excluded_and_atp_singles_kept_as_players(self):
        doubles=self.fixture(sport="tennis",league_id=1,league_name="ITF M15 Madrid Doubles",
                            home="Player A / Player B",away="Player C / Player D")
        singles=self.fixture(sport="tennis",league_id=2,league_name="ATP 250 Doha Singles",
                            home="Alcaraz",away="Sinner")
        self.assertEqual("skipped",doubles.status)
        self.assertEqual("stored",singles.status)
        self.assertEqual(2,self.count("players"))
        self.assertEqual(0,self.count("teams"))

    def test_atp_label_does_not_admit_doubles_participants(self):
        result=self.fixture(sport="tennis",league_name="ATP",home="Alcaraz / Sinner",
                            away="Djokovic / Medvedev")
        self.assertEqual("skipped",result.status)
        self.assertEqual(0,self.count("players"))

    def test_hockey_playoffs_are_within_requested_scope(self):
        result=self.fixture(sport="hockey",provider="api-sports",league_id=57,
                            league_name="NHL - Playoffs",league_country="USA",
                            home="Boston Bruins",away="New York Rangers")
        self.assertEqual("stored",result.status)

    def test_unique_cross_provider_match_links_teams_competitions_ids(self):
        first=self.fixture(provider="sportapi",fixture_id=123,home="Chelsea",away="Liverpool",
                           home_id=322,away_id=312)
        other=self.fixture(provider="sportsapi_app",fixture_id=567,
                           home="Chelsea FC",away="Liverpool FC",
                           league_id=900,home_id=111,away_id=222,
                           kickoff="2026-12-05T12:34:00Z")
        self.assertEqual((first.status,other.status),("stored","linked"))
        self.assertEqual(1,self.count("canonical_matches"))
        self.assertEqual(1,self.count("competitions"))
        self.assertEqual(2,self.count("teams"))
        self.assertEqual(4,self.count("team_external_ids"))
        self.assertEqual(2,self.count("match_external_ids"))
        self.assertEqual(2,self.count("competition_external_ids"))
        self.assertEqual(first.match_id,other.match_id,
                         "Linked result must reference the surviving canonical event")

    def test_same_provider_alternate_team_ids_not_treated_as_independent(self):
        self.fixture(provider="sportsapi_app",fixture_id=1,league_id=90)
        self.fixture(provider="sportsapi_app",fixture_id=2,league_id=90,
                     home_id=20,away_id=21)
        self.assertEqual(2,self.count("canonical_matches"))
        self.assertEqual(4,self.count("teams"))

    def test_conflicting_opponent_stays_distinct_without_false_merge(self):
        self.fixture(provider="sportapi",fixture_id=1)
        other=self.fixture(provider="sportsapi_app",fixture_id=2,league_id=90,
                           home="Chelsea",away="Manchester City",
                           home_id=20,away_id=21)
        self.assertEqual("stored",other.status)
        self.assertEqual(2,self.count("canonical_matches"))

    def test_provider_team_id_reused_across_genders_is_rejected_atomically(self):
        self.fixture(provider="sportsapi_app",sport="basketball",fixture_id=1,
                     league_id=359,league_name="Euroleague Women",
                     league_country="Europe",home="Arsenal",away="Barcelona",
                     home_id=1,away_id=2)
        before=(self.count("teams"),self.count("competitions"),self.count("canonical_matches"))
        second=self.fixture(provider="sportsapi_app",sport="basketball",fixture_id=2,
                            league_id=120,league_name="Euroleague",league_country="Europe",
                            home="Arsenal",away="Real Madrid",home_id=1,away_id=3)
        self.assertEqual("skipped",second.status)
        self.assertEqual(before,(self.count("teams"),self.count("competitions"),
                                 self.count("canonical_matches")))


if __name__ == "__main__":
    unittest.main()
