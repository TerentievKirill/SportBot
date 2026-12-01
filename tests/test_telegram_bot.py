"""Offline Telegram demo tests: no Telegram, Groq or bookmaker network calls."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bot_data import (connect, find_teams, get_match, latest_odds, screened_news,
                      session, upcoming_matches)
from catalog_db import import_fixture
from odds_store import save_event
from telegram_bot import (Bot, allowed_users, format_kickoff, refresh_match_odds,
                          render_news_messages, render_odds_messages, run_news_screen,
                          _verified_odds_matches)


class FakeTelegram:
    def __init__(self):
        self.calls = []

    def call(self, method, payload, **kwargs):
        self.calls.append((method, payload))
        return True

    def last_message(self):
        return next(payload for method, payload in reversed(self.calls)
                    if method == "sendMessage")


def msg(user_id, content):
    return {"message": {"chat": {"id": user_id, "type": "private"},
                        "from": {"id": user_id}, "text": content}}


def cb(user_id, data):
    return {"callback_query": {"id": "cb123", "from": {"id": user_id},
                               "data": data,
                               "message": {"chat": {"id": user_id, "type": "private"}}}}


class BotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sportbot.sqlite3"
        self.now = datetime.now(timezone.utc)
        with closing(connect(self.path)) as db:
            self.match_id = import_fixture(
                db, provider="api-sports", sport="football", fixture_id="12345",
                kickoff=(self.now + timedelta(days=3)).isoformat(),
                status="Scheduled", league_id=39, league_name="Premier League",
                home_id="11", home_name="Chelsea", away_id="12", away_name="Liverpool",
            )
            import_fixture(
                db, provider="api-sports", sport="football", fixture_id="12346",
                kickoff=(self.now + timedelta(days=4)).isoformat(),
                status="Scheduled", league_id=39, league_name="Premier League",
                home_id="13", home_name="Chelsea Women", away_id="14", away_name="Arsenal Women",
            )
            self.team_id = int(db.execute("SELECT id FROM teams WHERE name='Chelsea'").fetchone()[0])
            db.execute("""INSERT INTO news_articles
                (id,canonical_url,original_url,title,published_at,first_seen_at,last_seen_at)
                VALUES(1,?,?,?,?,?,?)""", (
                    "https://example.org/news/1", "https://example.org/news/1",
                    "Chelsea player injured", self.now.isoformat(), self.now.isoformat(),
                    self.now.isoformat()))
            db.execute("""INSERT INTO news_ai_screenings
                (article_id,team,model,decision,category,reason_ru,prompt_version,screened_at)
                VALUES(1,'Chelsea','openai/gpt-oss-20b','selected','injury','Проверить травму','v1',?)""",
                (self.now.isoformat(),))
            db.commit()
        self.api = FakeTelegram()
        self.news_calls = []
        self.odds_calls = []

        def fake_news(db_path, team, days, model):
            self.news_calls.append((team, days, model))
            return None

        def fake_odds(db_path, match_id):
            self.odds_calls.append(match_id)
            with closing(connect(db_path)) as db:
                save_event(db, "api-sports", "football", {
                    "fixture": {"id": 12345, "date": (self.now + timedelta(days=3)).isoformat()},
                    "bookmakers": [{"id": 1, "name": "Book", "bets": [{
                        "id": 2, "name": "Match Winner", "values": [
                            {"value": "Home", "odd": "1.8"},
                            {"value": "Away", "odd": "3.9"}]}]}]
                })
                db.commit()
            return "API-Sports: 2 коэффициента."

        self.bot = Bot(self.api, self.path, {42}, news_runner=fake_news,
                       odds_runner=fake_odds)

    def test_latin_exact_name_search_without_transliteration(self):
        with closing(connect(self.path)) as db:
            names = find_teams(db, "football", "Chelsea")
            self.assertEqual(names[0]["name"], "Chelsea")
            self.assertIn("Chelsea Women", [x["name"] for x in names])
            self.assertEqual(find_teams(db, "football", "челси"), [])

    def test_four_sports_and_team_buttons(self):
        self.bot.handle_update(msg(42, "/start"))
        start = self.api.last_message()
        self.assertEqual(len(start["reply_markup"]["inline_keyboard"]), 2)
        self.assertEqual([b["callback_data"] for row in start["reply_markup"]["inline_keyboard"]
                          for b in row], ["s:football", "s:hockey", "s:basketball", "s:volleyball"])
        self.bot.handle_update(cb(42, "s:football"))
        self.bot.handle_update(msg(42, "Chelsea"))
        choices = self.api.last_message()["reply_markup"]["inline_keyboard"]
        self.assertEqual(choices[0][0]["callback_data"], f"t:{self.team_id}")
        self.bot.handle_update(cb(42, f"t:{self.team_id}"))
        team = self.api.last_message()
        buttons = [item["callback_data"] for row in team["reply_markup"]["inline_keyboard"]
                   for item in row]
        self.assertIn(f"m:{self.match_id}", buttons)
        self.assertIn(f"n:{self.team_id}", buttons)
        self.assertEqual(team["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
                         f"n:{self.team_id}")
        with closing(connect(self.path)) as db:
            self.assertEqual(session(db, 42)["team_id"], self.team_id)

    def test_explicit_womens_gender_is_visible_in_search_and_team_card(self):
        with closing(connect(self.path)) as db:
            row = db.execute("SELECT id FROM teams WHERE name='Chelsea Women'").fetchone()
            woman_id = row[0]
            db.execute("UPDATE teams SET gender='women' WHERE id=?", (woman_id,))
            db.commit()
        self.bot.handle_update(cb(42, "s:football"))
        self.bot.handle_update(msg(42, "Chelsea"))
        options = self.api.last_message()["reply_markup"]["inline_keyboard"]
        self.assertTrue(any("♀ жен." in item["text"] for row in options for item in row))
        self.bot.handle_update(cb(42, f"t:{woman_id}"))
        self.assertIn("♀ женская команда", self.api.last_message()["text"])

    def test_news_button_triggers_new_groq_screen(self):
        self.bot.handle_update(cb(42, f"t:{self.team_id}"))
        self.bot.handle_update(cb(42, f"n:{self.team_id}"))
        self.assertEqual(self.news_calls, [("Chelsea", 14, "openai/gpt-oss-20b")])
        text = self.api.last_message()["text"]
        self.assertIn("Chelsea player injured", text)
        self.assertIn("https://example.org/news/1", text)
        self.bot.handle_update(cb(42, f"n:{self.team_id}"))
        self.assertEqual(len(self.news_calls), 2)

    def test_russian_news_groups_duplicate_articles_and_keeps_all_sources(self):
        now = self.now.isoformat()
        with closing(connect(self.path)) as db:
            # Three reports about one managerial departure and one injury.
            for id_, title, title_ru, category, event_id, site in [
                (2, "Wilcox leaves United", "Директор Уилкокс покинул Манчестер Юнайтед",
                 "management_change", 2, "www.bbc.co.uk"),
                (3, "Director Wilcox departs United", "Директор Уилкокс покинул Манчестер Юнайтед",
                 "management_change", 2, "www.theguardian.com"),
                (4, "Manchester United director leaves", "Директор Уилкокс покинул Манчестер Юнайтед",
                 "management_change", 2, "www.skysports.com"),
                (5, "Goalkeeper suffers injury", "Травмировался вратарь",
                 "injury", 5, "www.espn.com"),
            ]:
                url = f"https://{site}/news/{id_}"
                db.execute("""INSERT INTO news_articles
                    (id,canonical_url,original_url,title,published_at,first_seen_at,last_seen_at)
                    VALUES (?,?,?,?,?,?,?)""", (id_, url, url, title, now, now, now))
                db.execute("""INSERT INTO news_ai_screenings
                    (article_id,team,model,decision,category,reason_ru,title_ru,event_id,prompt_version,screened_at)
                    VALUES (?,'Chelsea','openai/gpt-oss-20b','selected',?, 'проверить',?,?, 'v2', ?)""",
                           (id_, category, title_ru, event_id, now))
            db.commit()
        before = len(self.api.calls)
        self.bot.handle_update(cb(42, f"t:{self.team_id}"))
        self.bot.handle_update(cb(42, f"n:{self.team_id}"))
        self.assertEqual(len(self.news_calls), 1, "only one new Groq request")
        messages = [payload for method, payload in self.api.calls[before:]
                    if method == "sendMessage"]
        output = "\n".join(item["text"] for item in messages)
        self.assertIn("🏢 Руководство", output)
        self.assertEqual(1, output.count("Директор Уилкокс покинул Манчестер Юнайтед"))
        self.assertIn("Травмировался вратарь", output)
        self.assertIn("https://www.bbc.co.uk/news/2", output)
        self.assertIn("https://www.theguardian.com/news/3", output)
        self.assertIn("https://www.skysports.com/news/4", output)
        self.assertIn("https://www.espn.com/news/5", output)
        self.assertIn("Chelsea player injured", output, "old records remain readable")

    def test_news_messages_split_without_losing_source_urls(self):
        articles = [{"id": n, "event_id": 1, "title_ru": "Событие",
                     "category": "other", "canonical_url": f"https://example.org/very-long-path/{n:06d}"}
                    for n in range(180)]
        chunks = render_news_messages("Chelsea", 14, articles)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) < 4096 for chunk in chunks))
        joined = "\n".join(chunks)
        self.assertIn("https://example.org/very-long-path/000000", joined)
        self.assertIn("https://example.org/very-long-path/000179", joined)

    def test_odds_button_triggers_refresh_and_persists_quote(self):
        self.bot.handle_update(cb(42, f"t:{self.team_id}"))
        self.bot.handle_update(cb(42, f"m:{self.match_id}"))
        match_buttons = [item["callback_data"]
                         for row in self.api.last_message()["reply_markup"]["inline_keyboard"]
                         for item in row]
        self.assertIn(f"n:{self.team_id}", match_buttons)
        self.assertEqual(self.news_calls, [], "opening a match must not trigger Groq")
        self.bot.handle_update(cb(42, f"o:{self.match_id}"))
        self.assertEqual(self.odds_calls, [self.match_id])
        self.assertIn("1.8", self.api.last_message()["text"])
        odds_buttons = [item["callback_data"]
                        for row in self.api.last_message()["reply_markup"]["inline_keyboard"]
                        for item in row]
        self.assertIn(f"n:{self.team_id}", odds_buttons)
        with closing(connect(self.path)) as db:
            self.assertEqual(latest_odds(db, self.match_id)["quote_count"], 2)
        self.bot.handle_update(cb(42, f"p:{self.match_id}:0"))
        self.assertEqual(self.odds_calls, [self.match_id], "page switch must be offline")
        self.bot.handle_update(cb(42, f"n:{self.team_id}"))
        self.assertEqual(len(self.news_calls), 1,
                         "news button on odds screen must request Groq only when clicked")

    def test_long_odds_are_sent_as_complete_inline_messages_without_pagination(self):
        books = []
        for number in range(40):
            bets = []
            for market in range(3):
                bets.append({"name": f"Market-{number}-{market}", "values": [
                    {"value": f"Outcome-{number}-{market}-{n}", "odd": "1.95"}
                    for n in range(6)]})
            books.append({"name": f"Book-{number}", "bets": bets})
        with closing(connect(self.path)) as db:
            save_event(db, "api-sports", "football", {
                "fixture": {"id": 12345, "date": (self.now + timedelta(days=3)).isoformat()},
                "bookmakers": books})
            db.commit()
            self.assertEqual(latest_odds(db, self.match_id)["quote_count"], 720)
        self.bot.handle_update(cb(42, f"t:{self.team_id}"))
        before = len(self.api.calls)
        # Existing pagination buttons remain valid but now render all stored quotes.
        with patch("telegram_bot.time.sleep") as sleep:
            self.bot.handle_update(cb(42, f"p:{self.match_id}:0"))
        messages = [payload for method, payload in self.api.calls[before:]
                    if method == "sendMessage"]
        self.assertGreater(len(messages), 1)
        self.assertEqual(sleep.call_count, len(messages) - 1)
        self.assertTrue(all(len(message["text"]) < 4096 for message in messages))
        self.assertTrue(all("reply_markup" not in item for item in messages[:-1]))
        buttons = [button["callback_data"]
                   for row in messages[-1]["reply_markup"]["inline_keyboard"]
                   for button in row]
        self.assertTrue(all(not b.startswith("p:") for b in buttons))
        self.assertIn(f"n:{self.team_id}", buttons)
        full_text = "\n".join(message["text"] for message in messages)
        self.assertIn("Outcome-0-0-0", full_text)
        self.assertIn("Outcome-39-2-5", full_text)
        self.assertEqual(self.odds_calls, [], "old pagination callback must stay offline")

    def test_render_does_not_truncate_outcomes_or_unescape_provider_names(self):
        odds = {"provider": "source", "fetched_at": "now", "quote_count": 8,
                "group_count": 1, "bookmaker_count": 1, "groups": [{
                    "bookmaker": "B&C", "market": "market <x>", "outcomes": [
                        {"name": f"Choice-{i}", "line": None, "price": 1.2}
                        for i in range(8)]}]}
        chunks = render_odds_messages({"home": "A", "away": "B"}, odds)
        self.assertEqual(len(chunks), 1)
        self.assertIn("B&amp;C", chunks[0])
        self.assertIn("market &lt;x&gt;", chunks[0])
        self.assertIn("Choice-7", chunks[0])

    def test_unlisted_user_cannot_run_paid_api(self):
        self.bot.handle_update(msg(99, "/start"))
        self.bot.handle_update(cb(99, f"n:{self.team_id}"))
        self.bot.handle_update(cb(99, f"o:{self.match_id}"))
        self.assertEqual(self.news_calls, [])
        self.assertEqual(self.odds_calls, [])
        self.assertIn("99", self.api.last_message()["text"])

    def test_only_upcoming_matches(self):
        with closing(connect(self.path)) as db:
            rows = upcoming_matches(db, self.team_id, now=self.now)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["id"], self.match_id)

    def test_allowed_ids(self):
        self.assertEqual(allowed_users("42, 100; 101"), {42, 100, 101})
        with self.assertRaises(ValueError):
            allowed_users("Kirill")

    def test_format_utc_fallback(self):
        self.assertIn("UTC", format_kickoff("2026-12-05T10:00:00Z", "Bad/Timezone"))

    def test_groq_command_forces_fresh_request(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_fake"}):
            with patch("telegram_bot.subprocess.run",
                       return_value=SimpleNamespace(returncode=0, stderr="", stdout="")) as run:
                self.assertIsNone(run_news_screen(self.path, "Chelsea", 14, "openai/gpt-oss-20b"))
        cmd = run.call_args.args[0]
        self.assertIn("--force", cmd)
        self.assertEqual(cmd[cmd.index("--team") + 1], "Chelsea")
        self.assertEqual(cmd[cmd.index("--models") + 1], "openai/gpt-oss-20b")

    def test_real_odds_refresh_flow_with_mocked_http(self):
        calls = []

        class MockSportsAPI:
            def __init__(self, provider, key, max_requests, delay, timeout):
                self.used = 0
                self.max_requests = max_requests

            def get(self, sport, path, params):
                self.used += 1
                calls.append((sport, path, params))
                return {"response": [{
                    "fixture": {"id": 12345}, "bookmakers": [{"name": "Book", "bets": [{
                        "name": "Match Winner", "values": [
                            {"value": "Home", "odd": "1.8"},
                            {"value": "Away", "odd": "3.9"}]}]}]
                }], "paging": {"total": 1}}

        with patch.dict(os.environ, {"API_SPORTS_KEY": "mock_key",
                                          "THE_ODDS_API_KEY": ""}):
            with patch("telegram_bot.ApiClient", MockSportsAPI):
                note = refresh_match_odds(self.path, self.match_id)
        self.assertIn("2", note)
        self.assertEqual(calls, [("football", "/odds", {"fixture": "12345", "page": 1})])
        with closing(connect(self.path)) as db:
            self.assertEqual(latest_odds(db, self.match_id)["quote_count"], 2)

    def test_bulk_odds_only_verify_both_names_and_kickoff(self):
        with closing(connect(self.path)) as db:
            match = get_match(db, self.match_id)
            db.execute("""INSERT INTO odds_events
                (provider,sport,external_id,home_name,away_name,kickoff_utc,last_seen_at)
                VALUES('the-odds-api','football','wrong','Chelsea','Arsenal',?,?)""",
                (match["kickoff_utc"], self.now.isoformat()))
            db.execute("""INSERT INTO odds_events
                (provider,sport,external_id,home_name,away_name,kickoff_utc,last_seen_at)
                VALUES('the-odds-api','football','right','Chelsea','Liverpool',?,?)""",
                (match["kickoff_utc"], self.now.isoformat()))
            db.commit()
            self.assertEqual(_verified_odds_matches(db, match, "the-odds-api"), ["right"])


if __name__ == "__main__":
    unittest.main()
