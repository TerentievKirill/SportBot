"""Offline smoke tests for fresh canonical v2 SQLite.

Run: python -m unittest discover -s tests -p "test_data_model.py"
No network, API keys, or old database required.
"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/"scripts"))

from catalog_db import (
    init_catalog, import_fixture, link_article_mentions, merge_matches, merge_teams,
)
from match_card import build_card, search
from sync_data import ingest_schedule


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        init_catalog(self.db)

    def tearDown(self) -> None:
        self.db.close()

    def add_match(self, provider="sportapi", fixture_id="18862626",
                  home_id="322", away_id="312") -> int:
        return import_fixture(
            self.db,provider=provider,sport="football",fixture_id=fixture_id,
            kickoff="2026-12-05T12:30:00Z",status="Scheduled",
            league_id="24",league_name="Premier League",
            home_id=home_id,home_name="Chelsea",
            away_id=away_id,away_name="Liverpool",
        )

    def test_schema_has_no_legacy_tables(self) -> None:
        tables={x["name"] for x in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"teams","players","canonical_matches",
                         "news_articles","provider_payloads"}.issubset(tables))
        self.assertFalse({"matches","external_matches","api_cache"} & tables)

    def test_fixture_deduplication_and_card(self) -> None:
        match_id=self.add_match()
        self.assertEqual(match_id,self.add_match())
        self.assertEqual(1,self.db.execute(
            "SELECT COUNT(*) FROM canonical_matches").fetchone()[0])
        self.assertEqual(2,self.db.execute(
            "SELECT COUNT(*) FROM teams").fetchone()[0])
        found=search(self.db,"Chelsea","football",10)
        self.assertEqual(1,len(found))
        card=build_card(self.db,"canonical","football",str(match_id))
        self.assertEqual("Chelsea",card["home"])
        self.assertEqual("Liverpool",card["away"])

    def test_provider_mapping_merge_is_explicit(self) -> None:
        keep=self.add_match()
        remove=self.add_match("api-sports","100","49","40")
        self.assertNotEqual(keep,remove)
        merge_matches(self.db,keep,remove)
        self.assertEqual(1,self.db.execute(
            "SELECT COUNT(*) FROM canonical_matches").fetchone()[0])
        self.assertEqual(2,self.db.execute(
            "SELECT COUNT(*) FROM match_external_ids").fetchone()[0])

    def test_news_source_mentions_are_not_verified_facts(self) -> None:
        self.add_match()
        self.db.execute("""
            INSERT INTO news_articles
                (id,canonical_url,original_url,first_seen_at,last_seen_at,title)
            VALUES(1,'https://example.com/article','https://example.com/article',
                   '2026-11-30','2026-11-30','Chelsea team update')
        """)
        linked=link_article_mentions(
            self.db,1,"Chelsea team update","","football")
        self.assertEqual(1,linked)
        row=self.db.execute(
            "SELECT link_basis FROM news_article_teams").fetchone()
        self.assertEqual("name_mention",row["link_basis"])

    def test_tennis_uses_players(self) -> None:
        import_fixture(
            self.db,provider="example",sport="tennis",fixture_id="20",
            kickoff="2026-12-01",status="NS",league_id="1",
            league_name="ATP",home_id="10",home_name="Carlos Alcaraz",
            away_id="20",away_name="Jannik Sinner")
        self.assertEqual(2,self.db.execute(
            "SELECT COUNT(*) FROM players").fetchone()[0])
        self.assertEqual(0,self.db.execute(
            "SELECT COUNT(*) FROM teams").fetchone()[0])


if __name__=="__main__":
    unittest.main()
