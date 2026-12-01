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
