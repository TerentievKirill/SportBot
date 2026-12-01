"""Offline tests for read-only, iterative sports team reconciliation."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from catalog_db import import_fixture, init_catalog, merge_teams
from reconcile_teams import candidates, load_teams, reconcile
from team_identity_rules import gender_evidence


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "catalog.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        self.addCleanup(self.db.close)

    def match(self, provider, id_, home, away, day, hour="20:00"):
        import_fixture(self.db, provider=provider, sport="football", fixture_id=id_,
                       kickoff=f"2026-12-{day}T{hour}:00Z", status="Scheduled",
                       league_id=39, league_name="Premier League",
                       home_id="team-" + home, home_name=home,
                       away_id="team-" + away, away_name=away)

    def team(self, provider, name):
        # Fixture importer keeps home/away remote IDs distinct. Find the record
        # actually used for the participant, regardless of its home/away role.
        return self.db.execute("""SELECT t.id FROM teams t
            JOIN team_external_ids e ON e.team_id=t.id
            WHERE e.provider=? AND t.name=? ORDER BY t.id LIMIT 1""",
                               (provider, name)).fetchone()[0]

    def test_two_passes_use_newly_confirmed_opponents_as_anchors(self):
        # A/B have one real shared Chelsea anchor; other names are candidates.
        self.match("api_a", 1, "Manchester United", "Chelsea", "02")
        self.match("api_b", 2, "Man Utd", "Chelsea", "02")
        self.match("api_a", 3, "Manchester United", "Brighton", "09")
        self.match("api_b", 4, "Man Utd", "Brighton", "09")

        # Newcastle has two matching games, but initially none of the opponents
        # share a canonical ID; the Man Utd anchor becomes available in pass 2.
        self.match("api_a", 5, "Newcastle United", "Manchester United", "15")
        self.match("api_b", 6, "Newcastle United", "Man Utd", "15")
        self.match("api_a", 7, "Newcastle United", "Everton", "20")
        self.match("api_b", 8, "Newcastle United", "Everton", "20")

        # Canonical Chelsea identity is already confirmed from earlier data.
        merge_teams(self.db, self.team("api_a", "Chelsea"), self.team("api_b", "Chelsea"))
        self.db.commit()
        before = self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
        one_pass = reconcile(self.db, max_passes=1)
        full = reconcile(self.db, max_passes=5)
        self.assertEqual(1, one_pass["summary"]["proposed_link_pairs"])
        self.assertEqual(2, full["summary"]["proposed_link_pairs"])
        self.assertEqual([1, 1, 0], [x["new_links"] for x in full["passes"]])
        self.assertEqual(before, self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0])
        self.assertTrue(any("Newcastle United" in g["names"] for g in full["proposed_groups"]))

    def test_calendar_conflict_blocks_even_multiple_matches(self):
        self.match("api_a", 1, "Manchester United", "Chelsea", "02")
        self.match("api_b", 2, "Manchester United", "Chelsea", "02")
        self.match("api_a", 3, "Manchester United", "Brighton", "09")
        self.match("api_b", 4, "Manchester United", "Brighton", "09")
        self.match("api_a", 5, "Manchester United", "Arsenal", "13", "12:00")
        self.match("api_b", 6, "Crystal Palace", "Manchester United", "13", "19:00")
        merge_teams(self.db, self.team("api_a", "Chelsea"), self.team("api_b", "Chelsea"))
        report = reconcile(self.db)
        self.assertEqual(0, report["summary"]["proposed_link_pairs"])
        self.assertGreaterEqual(report["summary"]["remaining_by_category"].get("schedule_conflict", 0), 1)

    def test_youth_women_placeholders_are_not_reconciliation_candidates(self):
        self.match("api_a", 1, "Manchester United", "Chelsea", "02")
        self.match("api_b", 2, "Manchester United Women", "Arsenal Women", "02")
        self.match("api_c", 3, "Manchester United U19", "Arsenal U19", "02")
        self.match("api_a", 4, "TBD", "Chelsea", "05")
        self.match("api_b", 5, "TBD", "Chelsea", "06")
        teams = load_teams(self.db)
        # Chelsea can legitimately be a candidate; never mix the different
        # Manchester divisions or treat the TBD placeholders as clubs.
        for a, b in candidates(teams):
            self.assertEqual({"Chelsea"}, {teams[a]["name"], teams[b]["name"]})

    def test_two_ids_from_one_provider_are_not_independent_evidence(self):
        for day in ("02", "09", "15"):
            import_fixture(self.db, provider="one_api", sport="football",
                fixture_id="a-" + day, kickoff=f"2026-12-{day}T20:00:00Z",
                status="Scheduled", league_id="prem", league_name="Premier League",
                home_id="man-1", home_name="Manchester United",
                away_id="che-1", away_name="Chelsea")
            import_fixture(self.db, provider="one_api", sport="football",
                fixture_id="b-" + day, kickoff=f"2026-12-{day}T20:00:00Z",
                status="Scheduled", league_id="prem", league_name="Premier League",
                home_id="man-2", home_name="Manchester United",
                away_id="che-2", away_name="Chelsea")
        report = reconcile(self.db)
        self.assertEqual(0, report["summary"]["proposed_link_pairs"])
        self.assertGreaterEqual(report["summary"]["remaining_by_category"].get("needs_review", 0), 1)

    def test_different_competitions_cannot_support_same_fixture(self):
        import_fixture(self.db, provider="api_a", sport="football",
            fixture_id="a", kickoff="2026-12-05T20:00:00Z", status="Scheduled",
            league_id="prem", league_name="Premier League",
            home_id="man", home_name="Manchester United",
            away_id="chel", away_name="Chelsea")
        import_fixture(self.db, provider="api_b", sport="football",
            fixture_id="b", kickoff="2026-12-05T20:00:00Z", status="Scheduled",
            league_id="cup", league_name="FA Cup",
            home_id="man", home_name="Manchester United",
            away_id="chel", away_name="Chelsea")
        report = reconcile(self.db)
        self.assertEqual(0, report["summary"]["proposed_link_pairs"])
        self.assertEqual(0, report["summary"]["remaining_by_category"].get("needs_review", 0))

    def test_same_feyenoord_opponents_with_spelling_variants_are_not_conflicts(self):
        for provider, first_opponent, second_opponent, league in (
            ("sportapi", "Willem II", "Viking", "Dutch Eredivisie"),
            ("sportsapi_app", "Willem II Tilburg", "Viking FK", "VriendenLoterij Eredivisie"),
        ):
            import_fixture(self.db, provider=provider, sport="football",
                fixture_id=provider + "-1", kickoff="2026-12-05T15:30:00Z",
                status="Scheduled", league_id="dutch", league_name=league,
                home_id="fey", home_name="Feyenoord", away_id="wil", away_name=first_opponent)
            import_fixture(self.db, provider=provider, sport="football",
                fixture_id=provider + "-2", kickoff="2026-12-08T17:45:00Z",
                status="Scheduled", league_id="ucl", league_name="UEFA Champions League",
                home_id="fey", home_name="Feyenoord", away_id="vik", away_name=second_opponent)
        report = reconcile(self.db)
        self.assertEqual(0, report["summary"]["remaining_by_category"].get("schedule_conflict", 0))
        pair = next(x for x in report["review_examples"] if x["names"] == ["Feyenoord", "Feyenoord"])
        self.assertEqual("needs_review", pair["category"])
        self.assertEqual(2, pair["evidence"]["total_matches"])

    def test_slavia_praha_versus_slavia_prague_counts_as_same_opponent(self):
        for provider, opponent in (("sportapi", "Slavia Prague"),
                                    ("sportsapi_app", "SK Slavia Praha")):
            import_fixture(self.db, provider=provider, sport="football",
                fixture_id=provider, kickoff="2026-12-13T17:00:00Z",
                status="Scheduled", league_id="cz", league_name="Czech First League",
                home_id="slovan", home_name="Slovan Liberec",
                away_id="slavia", away_name=opponent)
        report = reconcile(self.db)
        pair = next(x for x in report["review_examples"] if "Slovan Liberec" in x["names"])
        self.assertEqual("needs_review", pair["category"])
        self.assertEqual(1, pair["evidence"]["total_matches"])

    def test_three_same_fixtures_with_opponent_aliases_propose_team_link(self):
        schedule = (
            ("02", "Baník Ostrava", "Baník Ostrava"),
            ("05", "Zbrojovka Brno", "FC Zbrojovka Brno"),
            ("13", "Slavia Prague", "SK Slavia Praha"),
        )
        for day, first_opponent, second_opponent in schedule:
            for provider, opponent in (("sportapi", first_opponent),
                                       ("sportsapi_app", second_opponent)):
                import_fixture(self.db, provider=provider, sport="football",
                    fixture_id=f"{provider}-{day}", kickoff=f"2026-12-{day}T17:00:00Z",
                    status="Scheduled", league_id="cz", league_name="Czech First League",
                    home_id="slovan", home_name="Slovan Liberec" if provider == "sportapi"
                    else "FC Slovan Liberec", away_id="opp-" + day, away_name=opponent)
        before = self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
        report = reconcile(self.db)
        self.assertTrue(any("Slovan Liberec" in g["names"] for g in report["proposed_groups"]))
        self.assertEqual(0, report["summary"]["remaining_by_category"].get("schedule_conflict", 0))
        self.assertEqual(before, self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0])

    def test_men_and_women_same_name_but_different_competition_are_not_candidates(self):
        import_fixture(self.db, provider="sportapi", sport="football",
            fixture_id="men", kickoff="2026-12-13T17:30:00Z", status="Scheduled",
            league_id="pl", league_name="Premier League",
            home_id="chelsea", home_name="Chelsea", away_id="mc", away_name="Manchester City")
        import_fixture(self.db, provider="sportsapi_app", sport="football",
            fixture_id="women", kickoff="2026-12-13T12:45:00Z", status="Scheduled",
            league_id="wsl", league_name="Women's Super League",
            home_id="chelsea", home_name="Chelsea FC",
            away_id="lcl", away_name="London City Lionesses")
        hints = gender_evidence(self.db)
        self.assertEqual("women", hints[self.team("sportsapi_app", "Chelsea FC")]["gender"])
        report = reconcile(self.db)
        self.assertEqual(0, report["summary"]["candidate_pairs"])

    def test_mixed_women_and_unlabeled_competition_is_not_automatically_labeled(self):
        for provider, league in (("sportapi", "Women's Super League"),
                                 ("sportsapi_app", "Premier League")):
            import_fixture(self.db, provider=provider, sport="football",
                fixture_id=provider, kickoff="2026-12-13T12:00:00Z", status="Scheduled",
                league_id=league, league_name=league,
                home_id="chelsea", home_name="Chelsea",
                away_id="brighton", away_name="Brighton")
        # Fixtures from both feeds belong to different canonical team rows;
        # force a single provider identity to observe both competition labels.
        first, second = self.team("sportapi", "Chelsea"), self.team("sportsapi_app", "Chelsea")
        merge_teams(self.db, first, second)
        hints = gender_evidence(self.db)
        self.assertEqual("ambiguous", hints[first]["gender"])
        self.assertEqual("mixed_labeled_and_unlabeled_competitions", hints[first]["reason"])

    def test_cli_report_is_compact_and_preserves_database(self):
        self.match("api_a", 1, "Manchester United", "Chelsea", "02")
        self.match("api_b", 2, "Manchester United", "Chelsea", "02")
        self.db.commit()
        out = self.path.parent / "output.json"
        cmd = [sys.executable, str(ROOT / "scripts" / "reconcile_teams.py"),
               "--db", str(self.path), "--output", str(out), "--limit", "1"]
        before = self.db.execute("SELECT COUNT(*) FROM team_external_ids").fetchone()[0]
        run = subprocess.run(cmd, capture_output=True, text=True, check=True)
        self.assertIn("READ-ONLY", run.stdout)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(0, report["summary"]["proposed_link_pairs"])
        self.assertEqual(before, self.db.execute("SELECT COUNT(*) FROM team_external_ids").fetchone()[0])
        self.assertNotEqual(0, subprocess.run(cmd[:-2] + ["--output", str(self.path)],
                                          capture_output=True).returncode)


if __name__ == "__main__":
    unittest.main()
