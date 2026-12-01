"""Read-only gender inference and explicit opt-in SQLite updates."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from catalog_db import import_fixture, init_catalog
from team_identity_rules import competition_gender, gender_evidence


class TeamGenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "catalog.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        self.addCleanup(self.db.close)

    def fixture(self, provider, fixture_id, league, home, away):
        import_fixture(self.db, provider=provider, sport="football",
            fixture_id=fixture_id, kickoff="2026-12-12T16:00:00Z",
            status="Scheduled", league_id=league, league_name=league,
            home_id=home, home_name=home, away_id=away, away_name=away)

    def test_known_female_competitions(self):
        for name in ("Women's Super League", "Frauen Bundesliga", "Liga F Moeve",
                     "Professional Women's Hockey League", "CEV Cup Women"):
            self.assertEqual("women", competition_gender(name), name)
        for name in ("Premier League", "UEFA Champions League", "NBA"):
            self.assertIsNone(competition_gender(name), name)
        self.assertEqual("men", competition_gender("NCAA Division I Men's Basketball"))

    def test_safe_womens_marking_is_opt_in_and_idempotent(self):
        self.fixture("a", "a-1", "Women's Super League", "Chelsea FC", "Brighton FC")
        self.fixture("a", "a-2", "Premier League", "Manchester United", "Newcastle")
        self.db.commit()
        labels = gender_evidence(self.db)
        self.assertEqual(2, sum(x["gender"] == "women" for x in labels.values()))
        cmd = [sys.executable, str(ROOT / "scripts" / "mark_team_genders.py"),
               "--db", str(self.path), "--limit", "0"]
        dry = subprocess.run(cmd, capture_output=True, text=True, check=True)
        self.assertIn("READ-ONLY", dry.stdout)
        self.assertEqual(0, self.db.execute(
            "SELECT COUNT(*) FROM teams WHERE gender='women'").fetchone()[0])
        written = subprocess.run(cmd + ["--apply"], capture_output=True,
                                 text=True, check=True)
        self.assertIn("Applied women's labels to 2 team rows.", written.stdout)
        self.assertEqual(2, self.db.execute(
            "SELECT COUNT(*) FROM teams WHERE gender='women'").fetchone()[0])
        again = subprocess.run(cmd + ["--apply"], capture_output=True,
                               text=True, check=True)
        self.assertIn("Applied women's labels to 0 team rows.", again.stdout)
        self.assertEqual(4, self.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0])

    def test_name_marking_does_not_use_generic_sponsor_words(self):
        self.fixture("a", "a-1", "Premier League", "Arsenal Women", "Chelsea")
        hints = gender_evidence(self.db)
        arsenal = self.db.execute("SELECT id FROM teams WHERE name='Arsenal Women'").fetchone()[0]
        chelsea = self.db.execute("SELECT id FROM teams WHERE name='Chelsea'").fetchone()[0]
        self.assertEqual("women", hints[arsenal]["gender"])
        self.assertEqual("unknown", hints[chelsea]["gender"])


if __name__ == "__main__":
    unittest.main()
