"""Offline regression tests for the read-only team-identity audit."""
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

from audit_teams import audit, identity_parts
from catalog_db import import_fixture, init_catalog


class TeamAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "catalog.sqlite3"
        self.db = sqlite3.connect(self.db_path)
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        self.addCleanup(self.db.close)

    def add_fixture(self, provider, fixture_id, home_id, home, away_id, away, kickoff,
                    *, sport="football"):
        return import_fixture(
            self.db, provider=provider, sport=sport, fixture_id=fixture_id,
            kickoff=kickoff, status="Scheduled", league_id=39,
            league_name="Premier League", home_id=home_id, home_name=home,
            away_id=away_id, away_name=away,
        )

    def test_age_and_gender_variants_are_not_main_team_duplicates(self):
        self.assertEqual("manchester united", identity_parts("Man Utd", "unknown")[0])
        self.assertEqual("u19", identity_parts("Manchester United U19", "unknown")[1])
        self.assertEqual(identity_parts("Manchester United U19", "unknown"),
                         identity_parts("Manchester United U-19", "unknown"))
        self.assertEqual("women", identity_parts("Manchester United Women", "unknown")[2])
        self.add_fixture("api-sports", 1, 1, "Manchester United", 5, "Brighton",
                         "2026-12-13T12:00:00Z")
        self.add_fixture("sportsapi_app", 2, 2, "Manchester United Women", 6, "Arsenal Women",
                         "2026-12-13T12:00:00Z")
        self.add_fixture("sportsapi_app", 3, 3, "Manchester United U19", 7, "Arsenal U19",
                         "2026-12-13T12:00:00Z")
        self.db.commit()
        self.assertEqual(0, audit(self.db)["summary"]["candidate_groups"])

    def test_manchester_conflicting_calendars_flagged_but_not_merged(self):
        self.add_fixture("sportapi", 1, 11, "Manchester United", 12, "Brighton",
                         "2026-12-13T12:00:00Z")
        self.add_fixture("sportsapi_app", 2, 21, "Crystal Palace", 22, "Manchester United",
                         "2026-12-13T19:00:00Z")
        self.db.commit()
        before = self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
        report = audit(self.db, sport="football")
        self.assertEqual(1, report["summary"]["candidate_groups"])
        group = report["groups"][0]
        self.assertEqual("schedule_conflict", group["grade"])
        self.assertEqual(1, group["schedule_conflict_examples"])
        self.assertEqual({"Brighton", "Crystal Palace"},
                         set(group["pairs"][0]["schedule_conflicts"][0]["opponents"]))
        self.assertEqual(before, self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0])

    def test_same_fixture_and_compatible_alias_yield_review_candidate(self):
        self.add_fixture("sportapi", 1, 11, "Manchester United", 12, "Chelsea",
                         "2026-12-15T20:00:00Z")
        self.add_fixture("sportsapi_app", 2, 22, "Man Utd", 23, "Chelsea FC",
                         "2026-12-15T20:05:00Z")
        report = audit(self.db)
        self.assertEqual(2, report["summary"]["candidate_groups"])
        group = next(g for g in report["groups"] if g["name_key"] == "manchester united")
        self.assertFalse(group["same_spelling"])
        self.assertEqual("matching_fixtures", group["grade"])
        self.assertEqual(1, group["matching_fixture_examples"])
        self.assertEqual(0, group["schedule_conflict_examples"])

    def test_different_countries_do_not_create_merge_candidates(self):
        self.add_fixture("provider1", 1, 11, "Rangers", 12, "Ajax", "2026-12-15T20:00:00Z")
        self.add_fixture("provider2", 2, 21, "Rangers", 22, "Chelsea", "2026-12-15T21:00:00Z")
        self.db.execute("UPDATE teams SET country='Scotland' WHERE id=1")
        self.db.execute("UPDATE teams SET country='USA' WHERE id=3")
        self.assertEqual(0, audit(self.db)["summary"]["candidate_groups"])

    def test_cli_produces_json_without_modifying_database(self):
        self.add_fixture("sportapi", 1, 11, "Manchester United", 12, "Brighton",
                         "2026-12-13T12:00:00Z")
        self.add_fixture("sportsapi_app", 2, 22, "Manchester United", 23, "Arsenal",
                         "2026-12-13T19:00:00Z")
        self.db.commit()
        out = Path(self.tmp.name) / "reports" / "audit.json"
        proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "audit_teams.py"),
                               "--db", str(self.db_path), "--output", str(out),
                               "--limit", "1"], capture_output=True, text=True, check=True)
        self.assertIn("read-only", proc.stdout)
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(1, data["summary"]["groups_with_schedule_conflicts"])
        self.assertEqual(4, self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0])
        focused = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "audit_teams.py"),
            "--db", str(self.db_path), "--output", str(out), "--name", "Manchester",
            "--limit", "1"], capture_output=True, text=True, check=True)
        self.assertIn("groups matching 'Manchester': 1", focused.stdout)
        forbidden = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "audit_teams.py"),
            "--db", str(self.db_path), "--output", str(self.db_path)],
            capture_output=True, text=True)
        self.assertNotEqual(0, forbidden.returncode)
        self.assertIn("must not point at the SQLite", forbidden.stderr)


if __name__ == "__main__":
    unittest.main()
