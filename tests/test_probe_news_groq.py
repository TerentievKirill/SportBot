"""Offline checks for the Groq news-event experiment (no Groq account needed)."""
from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from catalog_db import init_catalog
from probe_news_groq import (
    build_messages, estimate_usd, groq_extract, select_articles, validate_quotes,
)


class GroqNewsProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        self.db.execute("""
            INSERT INTO teams(sport, name, created_at)
            VALUES('football', 'Arsenal', '2026-11-30')
        """)
        self.team_id = self.db.execute("SELECT id FROM teams").fetchone()[0]
        for id_, title, linked in (
            (11, "Arsenal player is injured", True),
            (12, "Unrelated Liverpool match", False),
        ):
            self.db.execute("""
                INSERT INTO news_articles(
                    id,canonical_url,original_url,title,article_text,
                    first_seen_at,last_seen_at,published_at,download_status
                ) VALUES(?,?,?,?,?,?,?,?,?)
            """, (id_, f"https://news.example/{id_}",
                  f"https://news.example/{id_}", title,
                  title + ". Official statement followed.",
                  "2026-11-30", "2026-11-30",
                  datetime.now(timezone.utc).isoformat(), "ok"))
            if linked:
                self.db.execute("""
                    INSERT INTO news_article_teams(
                        article_id,team_id,link_basis,created_at
                    ) VALUES(?,?,?,?)
                """, (id_, self.team_id, "source_feed", "2026-11-30"))

    def tearDown(self) -> None:
        self.db.close()

    def test_team_selection_only_links_and_explicit_ids_allow_negative_controls(self):
        linked = select_articles(self.db, "Arsenal", None, 14, 10)
        self.assertEqual([11], [article["id"] for article in linked])
        controls = select_articles(self.db, "Arsenal", [12, 11], 14, 10)
        self.assertEqual([12, 11], [article["id"] for article in controls])

    def test_evidence_quote_checked_against_submitted_text_only(self):
        article = dict(select_articles(self.db, "Arsenal", [11], 14, 10)[0])
        parsed = {"events": [
            {"evidence_quote": "Arsenal player is injured"},
            {"evidence_quote": "He will miss eight months"},
        ]}
        checked = validate_quotes(parsed, article, 6000)
        self.assertEqual([True, False], [
            event["quote_found_in_input"] for event in checked["events"]
        ])
        self.assertIn("Arsenal", build_messages("Arsenal", article, 6000)[1]["content"])

    def test_token_cost_is_estimate_of_paid_rates(self):
        self.assertAlmostEqual(
            0.000375, estimate_usd("openai/gpt-oss-20b",
                                      {"prompt_tokens": 1000,
                                       "completion_tokens": 1000}), places=9)
        self.assertIsNone(estimate_usd("unknown", {"prompt_tokens": 1000}))

    def test_mock_completion_is_strict_json_without_network(self):
        class FakeCompletions:
            def create(self, **kwargs):
                self.kwargs = kwargs
                result = {"relevance": "direct", "reason_ru": "О клубе",
                          "events": []}
                return SimpleNamespace(model_dump=lambda mode: {
                    "choices": [{"message": {"content": json.dumps(result)},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 180, "completion_tokens": 30},
                })

        completions = FakeCompletions()
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=completions))
        result = groq_extract(client, "openai/gpt-oss-20b",
                              [{"role": "user", "content": "Arsenal"}], 1200)
        self.assertEqual("direct", result["extraction"]["relevance"])
        self.assertEqual(180, result["usage"]["prompt_tokens"])
        self.assertTrue(completions.kwargs["response_format"]["json_schema"]["strict"])


if __name__ == "__main__":
    unittest.main()
