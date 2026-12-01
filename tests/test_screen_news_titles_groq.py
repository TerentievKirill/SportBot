"""Offline tests for two-model, whole-title-list screening."""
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

from catalog_db import ensure_news_ai_screenings, init_catalog
from screen_news_titles_groq import (
    PROMPT_VERSION, SCREEN_SCHEMA, build_messages, load_search_matches, persist_screenings,
    sample_review, screen_one_model,
    validate_response,
)


class BulkNewsScreenTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        init_catalog(self.db)
        current = datetime.now(timezone.utc).isoformat()
        for id_, title, text in [
            (1, "Arsenal midfielder injured", "Arsenal striker is back"),
            (2, "Liverpool derby review", "Also mentioned: Arsenal."),
            (3, "Volleyball league report", "No football news"),
        ]:
            self.db.execute("""
                INSERT INTO news_articles(id,canonical_url,original_url,
                                          first_seen_at,last_seen_at,published_at,
                                          title,article_text)
                VALUES(?,?,?,?,?,?,?,?)
            """, (id_, f"https://example.com/{id_}", f"https://example.com/{id_}",
                  current, current, current, title, text))

    def tearDown(self):
        self.db.close()

    def test_search_equals_loose_title_and_full_text_matching(self):
        matches = load_search_matches(self.db, "Arsenal", 14)
        self.assertEqual({1, 2}, {article["id"] for article in matches})
        messages = build_messages("Arsenal", matches)
        self.assertIn("Liverpool derby review", messages[1]["content"])
        self.assertNotIn("Also mentioned: Arsenal", messages[1]["content"])

    def test_validation_removes_hallucinated_and_duplicate_ids(self):
        articles = load_search_matches(self.db, "Arsenal", 14)
        result = validate_response({
            "candidates": [{"id": 1, "category": "injury", "reason_ru": "Травма"},
                           {"id": 999, "category": "transfer", "reason_ru": "?"}],
            "uncertain_ids": [1, 2, 999],
        }, articles)
        self.assertEqual([1], [x["id"] for x in result["candidates"]])
        self.assertEqual("https://example.com/1", result["candidates"][0]["url"])
        self.assertEqual([2], result["uncertain_ids"])
        self.assertEqual([], result["excluded_ids"])
        self.assertEqual([999, 1, 999], result["invalid_or_duplicate_ids"])

    def test_russian_titles_and_event_ids_are_validated(self):
        articles = load_search_matches(self.db, "Arsenal", 14)
        result = validate_response({
            "candidates": [
                {"id": 1, "category": "injury", "reason_ru": "Травма",
                 "title_ru": "  Травмирован полузащитник Арсенала  ", "event_id": 1},
                {"id": 2, "category": "other", "reason_ru": "Контекст",
                 "title_ru": "Другой материал", "event_id": 999},
            ], "uncertain_ids": [],
        }, articles)
        self.assertEqual("Травмирован полузащитник Арсенала",
                         result["candidates"][0]["title_ru"])
        self.assertEqual([1, 2], [item["event_id"] for item in result["candidates"]])
        self.assertIn("title_ru", SCREEN_SCHEMA["properties"]["candidates"]["items"]["required"])
        self.assertIn("event_id", SCREEN_SCHEMA["properties"]["candidates"]["items"]["required"])

    def test_comparison_produces_examples_of_disagreement(self):
        articles = load_search_matches(self.db, "Arsenal", 14)
        results = {
            "20b": {"candidates": [{"id": 1}], "uncertain_ids": []},
            "120b": {"candidates": [{"id": 2}], "uncertain_ids": []},
        }
        samples = sample_review(articles, results)
        self.assertEqual({1, 2}, {x["id"] for x in samples["disagreements"]})

    def test_single_model_review_and_persistent_decisions_without_news_copy(self):
        articles = load_search_matches(self.db, "Arsenal", 14)
        labels = {"openai/gpt-oss-20b": {
            "candidates": [{"id": 1, "category": "injury", "reason_ru": "Травма"}],
            "uncertain_ids": [], "excluded_ids": [2],
        }}
        samples = sample_review(articles, labels)
        self.assertEqual([1], [x["id"] for x in samples["selected"]])
        # Existing user databases may predate the new screening table.
        self.db.execute("DROP TABLE news_ai_screenings")
        self.assertEqual(2, persist_screenings(self.db, "Arsenal", articles, labels))
        self.assertEqual(2, persist_screenings(self.db, "Arsenal", articles, labels))
        stored = self.db.execute("""
            SELECT article_id,decision,category FROM news_ai_screenings
            WHERE team='Arsenal' ORDER BY article_id
        """).fetchall()
        self.assertEqual([(1, "selected", "injury"), (2, "rejected", None)],
                         [tuple(row) for row in stored])
        self.assertEqual(3, self.db.execute(
            "SELECT COUNT(*) FROM news_articles").fetchone()[0])

    def test_in_place_migration_keeps_existing_screenings(self):
        self.db.execute("DROP TABLE news_ai_screenings")
        self.db.execute("""CREATE TABLE news_ai_screenings (
            article_id INTEGER NOT NULL, team TEXT NOT NULL, model TEXT NOT NULL,
            decision TEXT NOT NULL, category TEXT, reason_ru TEXT,
            prompt_version TEXT NOT NULL, screened_at TEXT NOT NULL,
            PRIMARY KEY(article_id,team,model))""")
        self.db.execute("""INSERT INTO news_ai_screenings
            VALUES (1,'Arsenal','old-model','selected','injury','старое','v1','2026-11-30')""")
        ensure_news_ai_screenings(self.db)
        ensure_news_ai_screenings(self.db)  # must be safe on every startup
        row = self.db.execute("""SELECT decision,reason_ru,title_ru,event_id
            FROM news_ai_screenings WHERE article_id=1""").fetchone()
        self.assertEqual(("selected", "старое", None, None), tuple(row))
        articles = load_search_matches(self.db, "Arsenal", 14)
        selected = {"candidates": [{"id": 1, "category": "injury",
            "reason_ru": "Травма", "title_ru": "Травма игрока Арсенала", "event_id": 1}],
            "uncertain_ids": [], "excluded_ids": [2]}
        self.assertEqual(2, persist_screenings(self.db, "Arsenal", articles,
                                                {"new-model": selected}))
        row = self.db.execute("""SELECT title_ru,event_id,prompt_version
            FROM news_ai_screenings WHERE article_id=1 AND model='new-model'""").fetchone()
        self.assertEqual(("Травма игрока Арсенала", 1, PROMPT_VERSION), tuple(row))
        self.assertEqual(3, self.db.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0])

    def test_one_model_call_contains_all_titles(self):
        class FakeCompletions:
            def create(self, **kwargs):
                self.args = kwargs
                return SimpleNamespace(model_dump=lambda mode: {
                    "choices": [{"message": {"content": json.dumps({
                        "candidates": [{"id": 1, "category": "injury", "reason_ru": "Травма",
                                        "title_ru": "Травма игрока", "event_id": 1}],
                        "uncertain_ids": [2]})}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 50},
                })

        fake = FakeCompletions()
        client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
        messages = build_messages("Arsenal", load_search_matches(self.db, "Arsenal", 14))
        record = screen_one_model(client, "openai/gpt-oss-20b", messages)
        self.assertEqual([2], record["result"]["uncertain_ids"])
        self.assertTrue(fake.args["response_format"]["json_schema"]["strict"])
        self.assertEqual("Травма игрока", record["result"]["candidates"][0]["title_ru"])


if __name__ == "__main__":
    unittest.main()
