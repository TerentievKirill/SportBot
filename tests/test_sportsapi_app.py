"""Offline tests for quota-safe schedule gaps and cross-provider ID matching."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from catalog_db import import_fixture, init_catalog
import collect_sportsapi_app as source
from collect_sportsapi_app import gap_entities, parse_fixture, reconcile_fixture


class SportsApiAppTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        self.now = datetime.now(timezone.utc)

    def tearDown(self):
        self.db.close()

    def fixture(self, *, provider, sport, external_id, time_delta,
                home_id, home, away_id, away):
        return import_fixture(
            self.db, provider=provider, sport=sport, fixture_id=external_id,
            kickoff=(self.now + time_delta).isoformat(), status="Scheduled",
            league_id=1, league_name="Demo League",
            home_id=home_id, home_name=home, away_id=away_id, away_name=away,
        )

    def test_sportsapi_fixture_field_mapping(self):
        item = {
            "id": 123, "startTime": "2026-12-05T12:30:00Z",
            "status": {"type": "notstarted"},
            "league": {"id": 77, "name": "ATP"}, "home": {"id": 3, "name": "Sinner"},
            "away": {"id": 4, "name": "Alcaraz"},
        }
        parsed = parse_fixture("tennis", item)
        self.assertEqual(parsed["kickoff"], "2026-12-05T12:30:00Z")
        self.assertEqual(parsed["home_id"], 3)
        self.assertEqual(parsed["away_name"], "Alcaraz")
        self.assertEqual(parsed["status"], "notstarted")

    def test_gap_queue_includes_only_missing_teams_and_tennis_players(self):
        self.fixture(
            provider="api-sports", sport="volleyball", external_id=1,
            time_delta=timedelta(days=-1), home_id=1, home="Team A",
            away_id=2, away="Team B",
        )
        self.fixture(
            provider="sportapi", sport="football", external_id=2,
            time_delta=timedelta(days=2), home_id=1, home="Chelsea",
            away_id=2, away="Liverpool",
        )
        self.fixture(
            provider="sportsapi_app", sport="tennis", external_id=3,
            time_delta=timedelta(days=-1), home_id=3, home="Sinner",
            away_id=4, away="Alcaraz",
        )
        candidates = gap_entities(
            self.db, self.now, self.now + timedelta(days=14),
            ["football", "volleyball", "tennis"], None, None, None,
        )
        names = {(r["kind"], r["sport"], r["name"]) for r in candidates}
        self.assertIn(("team", "volleyball", "Team A"), names)
        self.assertIn(("player", "tennis", "Sinner"), names)
        self.assertNotIn(("team", "football", "Chelsea"), names)

    def test_verifies_and_merges_existing_match_and_team_ids(self):
        prior = self.fixture(
            provider="sportapi", sport="football", external_id=11,
            time_delta=timedelta(days=1), home_id=1, home="Chelsea",
            away_id=2, away="Liverpool",
        )
        added = self.fixture(
            provider="sportsapi_app", sport="football", external_id=99,
            time_delta=timedelta(days=1, minutes=1),
            home_id=100, home="Chelsea", away_id=200, away="Liverpool",
        )
        self.assertTrue(reconcile_fixture(self.db, added, "football"))
        ids = [
            row[0] for row in self.db.execute(
                "SELECT match_id FROM match_external_ids "
                "WHERE provider IN ('sportapi','sportsapi_app') ORDER BY provider"
            )
        ]
        self.assertEqual(ids, [prior, prior])
        team_ids = [
            row[0] for row in self.db.execute(
                "SELECT team_id FROM team_external_ids WHERE sport='football' "
                "AND external_id IN ('1','100') ORDER BY external_id"
            )
        ]
        self.assertEqual(len(set(team_ids)), 1)
        league_ids = self.db.execute(
            "SELECT DISTINCT competition_id FROM competition_external_ids "
            "WHERE sport='football' AND provider IN ('sportapi','sportsapi_app')"
        ).fetchall()
        self.assertEqual(len(league_ids), 1)

    def test_verified_competition_merge_preserves_matching_seasons(self):
        prior = self.fixture(
            provider="sportapi", sport="football", external_id=510,
            time_delta=timedelta(days=1), home_id=1, home="Chelsea",
            away_id=2, away="Liverpool",
        )
        added = self.fixture(
            provider="sportsapi_app", sport="football", external_id=511,
            time_delta=timedelta(days=1), home_id=101, home="Chelsea",
            away_id=102, away="Liverpool",
        )
        a, b = self.db.execute(
            "SELECT id FROM competitions ORDER BY id"
        ).fetchall()
        self.db.execute("INSERT INTO seasons(competition_id,label) VALUES(?,?)",(a[0],"2026"))
        self.db.execute("INSERT INTO seasons(competition_id,label) VALUES(?,?)",(b[0],"2026"))
        newer_season = self.db.execute(
            "SELECT id FROM seasons WHERE competition_id=?",(b[0],)
        ).fetchone()[0]
        self.db.execute(
            "UPDATE canonical_matches SET season_id=? WHERE id=?",(newer_season,added)
        )
        self.assertTrue(reconcile_fixture(self.db,added,"football"))
        count = self.db.execute("SELECT COUNT(*) FROM seasons").fetchone()[0]
        self.assertEqual(count,1)
        self.assertEqual(self.db.execute(
            "SELECT competition_id FROM canonical_matches WHERE id=?",(prior,)
        ).fetchone()[0],a[0])

    def test_verifies_and_merges_tennis_player_ids(self):
        prior = self.fixture(
            provider="sportapi", sport="tennis", external_id=41,
            time_delta=timedelta(days=1), home_id=1, home="Sinner",
            away_id=2, away="Alcaraz",
        )
        added = self.fixture(
            provider="sportsapi_app", sport="tennis", external_id=49,
            time_delta=timedelta(days=1, minutes=1),
            home_id=101, home="Sinner", away_id=102, away="Alcaraz",
        )
        self.assertTrue(reconcile_fixture(self.db, added, "tennis"))
        matches = self.db.execute(
            "SELECT DISTINCT match_id FROM match_external_ids WHERE sport='tennis'"
        ).fetchall()
        self.assertEqual([row[0] for row in matches], [prior])
        ids = self.db.execute(
            "SELECT DISTINCT player_id FROM player_external_ids "
            "WHERE sport='tennis' AND external_id IN ('1','101')"
        ).fetchall()
        self.assertEqual(len(ids), 1)

    def test_no_false_merge_when_kickoff_differs(self):
        self.fixture(
            provider="sportapi", sport="football", external_id=111,
            time_delta=timedelta(days=1), home_id=1, home="Chelsea",
            away_id=2, away="Liverpool",
        )
        new_id = self.fixture(
            provider="sportsapi_app", sport="football", external_id=199,
            time_delta=timedelta(days=1, hours=3), home_id=101, home="Chelsea",
            away_id=102, away="Liverpool",
        )
        self.assertFalse(reconcile_fixture(self.db, new_id, "football"))
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM canonical_matches").fetchone()[0], 2
        )

    def test_bulk_summary_backfill_imports_multiple_sports_and_records_coverage(self):
        class FakeApi:
            budget=4
            used=0
            remaining=95
            blocked=False

            def get(self, sport, endpoint, params, ttl_hours):
                self.used += 1
                self.remaining -= 1
                self_endpoint = endpoint
                assert self_endpoint == "/fixtures/summary"
                start = params["date"] + "T12:00:00Z"
                tennis = sport == "tennis"
                return {"data": [{
                    "id": 1000 + self.used,
                    "startTime": start,
                    "status": "notstarted",
                    "league": {"id": 50, "name": "ATP" if tennis else "PlusLiga",
                               "country": "World" if tennis else "Poland"},
                    "home": {"id": 1000 + self.used, "name": f"HomeClub{self.used}"},
                    "away": {"id": 2000 + self.used, "name": f"AwayClub{self.used}"},
                }], "meta": {"hasNextPage": False, "complete": True}}

        args=SimpleNamespace(
            from_date=date.today().isoformat(),days=2,
            sports=["tennis","volleyball"],max_pages_per_day=3,
            max_requests=4,reserve_requests=0,dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory, patch.object(
            source,"ROOT",Path(directory)
        ):
            api=FakeApi()
            source.run_backfill(self.db,api,args)
            self.assertEqual(api.used,4)
            report=json.loads((Path(directory)/"outputs"/
                    "sportsapi_backfill_report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["coverage"]),4)
        self.assertTrue(all(row["complete"] for row in report["coverage"]))
        self.assertEqual(report["net_new_canonical_matches"],4)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM player_external_ids WHERE sport='tennis'"
        ).fetchone()[0],4)

    def test_backfill_reports_incomplete_pagination(self):
        class PartialApi:
            used=0
            budget=1
            remaining=95
            blocked=False

            def get(self, sport, endpoint, params, ttl_hours):
                self.used+=1
                return {"data": [], "meta": {"hasNextPage": True,
                                               "complete": True}}

        args=SimpleNamespace(
            from_date=date.today().isoformat(),days=1,sports=["football"],
            max_pages_per_day=3,max_requests=1,reserve_requests=0,dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory, patch.object(
            source,"ROOT",Path(directory)
        ):
            source.run_backfill(self.db,PartialApi(),args)
            report=json.loads((Path(directory)/"outputs"/
                "sportsapi_backfill_report.json").read_text(encoding="utf-8"))
        self.assertFalse(report["coverage"][0]["complete"])
        self.assertEqual(report["coverage"][0]["next_page"],1)


if __name__ == "__main__":
    unittest.main()
