#!/usr/bin/env python3
"""SportBot Telegram demo: four sports, canonical teams, on-demand AI/odds.

Pure Bot API long polling: no extra Telegram Python SDK or webhook required.
AI screening and odds requests happen ONLY when the corresponding button is pressed.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bot_data import (SPORTS, api_sports_match_id, connect, find_teams, get_match,
                      get_offset, get_team, latest_odds, parse_utc, screened_news,
                      session, set_offset, set_sport, set_team, upcoming_matches)
from collect_odds import (ApiClient, collect_api_sports, collect_the_odds_api)
from competition_scope import api_sports_leagues, country_key, league_key
from odds_store import link_verified_event
from probe_api_sports import load_local_env
from sync_data import Api as ScheduleApi, parse_api_sports


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "sportbot.sqlite3"
SPORT_NAMES = {"football": "⚽ Футбол", "hockey": "🏒 Хоккей",
               "basketball": "🏀 Баскетбол", "volleyball": "🏐 Волейбол"}
# Featured-market fallback when API-Sports has no VERIFIED match ID.
# No fuzzy league guessing: unknown leagues are not queried by this method.
THE_ODDS_LEAGUES = {
    ("football", "premier league"): "soccer_epl",
    ("hockey", "nhl"): "icehockey_nhl",
    ("basketball", "nba"): "basketball_nba",
}

NEWS_CATEGORIES_RU = {
    "injury": "🏥 Травмы", "suspension": "🚫 Дисквалификации",
    "return": "✅ Возвращение", "transfer": "🔄 Трансферы",
    "conflict": "⚡ Конфликты", "coach_change": "👔 Тренерский штаб",
    "management_change": "🏢 Руководство", "contract": "📝 Контракты",
    "availability": "👥 Состав", "fatigue": "✈️ Усталость и нагрузка",
    "motivation": "🔥 Мотивация", "other": "📌 Другие события",
}


def safe_html(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def button(label: str, callback: str) -> dict:
    return {"text": label[:55], "callback_data": callback}


def keyboard(*rows: list[dict]) -> dict:
    return {"inline_keyboard": list(rows)}


def format_kickoff(value: str | None, tz_name: str) -> str:
    dt = parse_utc(value)
    if dt is None:
        return "дата неизвестна"
    try:
        local = dt.astimezone(ZoneInfo(tz_name))
        return f"{local:%d.%m %H:%M} ({tz_name})"
    except ZoneInfoNotFoundError:
        return f"{dt:%d.%m %H:%M} UTC"


def news_source_label(url: str) -> str:
    """Human-friendly source name, without implying the article was verified."""
    host = (urlsplit(url).hostname or "").removeprefix("www.").lower()
    known = {
        "bbc.co.uk": "BBC", "bbc.com": "BBC", "espn.com": "ESPN",
        "theguardian.com": "The Guardian", "skysports.com": "Sky Sports",
    }
    if host == "nytimes.com" and "/athletic/" in url:
        return "The Athletic"
    return known.get(host, host or "Источник")


def render_news_messages(team: str, days: int, news: list[dict],
                         *, max_events: int = 8) -> list[str]:
    """Group Groq-selected headlines by event ID, preserving every source link."""
    grouped: dict[int, dict] = {}
    for row in news:
        group_id = row.get("event_id") or row["id"]
        if group_id not in grouped:
            grouped[group_id] = {"headline": row.get("title_ru") or row["title"],
                                 "has_ru": bool(row.get("title_ru")),
                                 "category": row.get("category"), "articles": []}
        elif not grouped[group_id]["has_ru"] and row.get("title_ru"):
            grouped[group_id]["headline"] = row["title_ru"]
            grouped[group_id]["has_ru"] = True
        grouped[group_id]["articles"].append(row)
    events = list(grouped.values())[:max_events]
    header = (f"📰 <b>{safe_html(team)}: новости за {days} дней</b>\n"
              f"Показано событий: {len(events)}, публикаций: {sum(len(e['articles']) for e in events)}.\n"
              "<i>Отбор только по заголовкам; подробности требуют проверки.</i>")
    if not events:
        return [header + "\n\nПодходящих заголовков не найдено (или архив пуст)."]
    blocks = []
    for event in events:
        category = NEWS_CATEGORIES_RU.get(event["category"], "📌 События")
        event_header = (f"\n\n<b>{safe_html(category)}</b>\n"
                        f"{safe_html((event['headline'] or 'Без названия')[:180])}")
        links = []
        seen_urls = set()
        labels: dict[str, int] = {}
        for article in event["articles"]:
            url = str(article.get("canonical_url") or "")
            if urlsplit(url).scheme != "https" or url in seen_urls:
                continue
            seen_urls.add(url)
            source = news_source_label(url)
            labels[source] = labels.get(source, 0) + 1
            caption = source if labels[source] == 1 else f"{source} ({labels[source]})"
            links.append(f'<a href="{safe_html(url)}">{safe_html(caption)}</a>')
        if not links:
            blocks.append(event_header)
            continue
        block = event_header + "\nИсточники: "
        for link in links:
            addition = (", " if not block.endswith("Источники: ") else "") + link
            if len(block) + len(addition) > 2600 and not block.endswith("Источники: "):
                blocks.append(block)
                block = event_header + " (продолжение)\nИсточники: " + link
            else:
                block += addition
        blocks.append(block)

    messages = []
    current = header
    continuation = f"📰 <b>{safe_html(team)}: продолжение новостей</b>"
    for block in blocks:
        if len(current) + len(block) > 3600 and current != header:
            messages.append(current)
            current = continuation
        current += block
    messages.append(current)
    if len(messages) > 1:
        messages = [f"<i>Часть {i}/{len(messages)}</i>\n" + part
                    for i, part in enumerate(messages, 1)]
    return messages


def render_odds_messages(match: dict, odds: dict, note: str = "") -> list[str]:
    """Render *every* stored quote as consecutive Telegram-sized messages.

    Split only between complete HTML-safe lines. A single market can span
    several lines when it has unusually many outcomes.
    """
    title = (f"💰 <b>{safe_html(match['home'])} — "
             f"{safe_html(match['away'])}</b>")
    first_header = (title + "\n" + (safe_html(note) + "\n" if note else "")
                    + f"Источник: {safe_html(odds['provider'])}; "
                      f"получено: {safe_html(odds['fetched_at'])} UTC\n"
                    + f"Котировок: {odds['quote_count']}; "
                      f"рынков/букмекеров: {odds['group_count']} / "
                      f"{odds['bookmaker_count']}\n"
                    + "<i>Цены букмекеров, не вероятности нашей модели.</i>")
    continuation_header = title + " (продолжение)"
    group_lines = []
    for group in odds["groups"]:
        prefix = (f"<b>{safe_html(group['bookmaker'])} — "
                  f"{safe_html(group['market'])}</b>: ")
        line = prefix
        for outcome in group["outcomes"]:
            selection = str(outcome["name"])
            if outcome["line"] is not None:
                selection += " " + str(outcome["line"])
            piece = f"{safe_html(selection)} <b>{outcome['price']:g}</b>"
            joined = line + ("; " if line != prefix else "") + piece
            if len(joined) > 2200 and line != prefix:
                group_lines.append(line)
                line = prefix + piece
            else:
                line = joined
        group_lines.append(line)

    chunks = []
    current = first_header
    for line in group_lines:
        if len(current) + len(line) + 1 > 3600 and current != first_header:
            chunks.append(current)
            current = continuation_header
        current += "\n" + line
    chunks.append(current)
    if len(chunks) > 1:
        chunks = [f"<i>Часть {i}/{len(chunks)}</i>\n" + chunk
                  for i, chunk in enumerate(chunks, 1)]
    return chunks


class TelegramAPI:
    """Small JSON-only wrapper; never logs the Telegram token or URL."""

    def __init__(self, token: str) -> None:
        self._base = "https://api.telegram.org/bot" + token + "/"

    def call(self, method: str, payload: dict, *, timeout: int = 40):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self._base + method, data=body, method="POST",
            headers={"Content-Type": "application/json; charset=utf-8",
                     "User-Agent": "SportBotDemo/1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                answer = json.load(response)
        except urllib.error.HTTPError as exc:
            # Do not interpolate HTTPError: it contains the URL with our token.
            raise RuntimeError(f"Telegram API HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError("Telegram network unavailable") from None
        if not isinstance(answer, dict) or not answer.get("ok"):
            reason = answer.get("description", "unknown response") if isinstance(answer, dict) else "invalid JSON"
            raise RuntimeError("Telegram API: " + str(reason)[:180])
        return answer.get("result")


def run_news_screen(db_path: Path, team: str, days: int, model: str,
                    sport: str | None = None) -> str | None:
    """Re-screen RSS titles if the input changed; reuse identical Groq results."""
    if not os.environ.get("GROQ_API_KEY", "").strip().startswith("gsk_"):
        return "GROQ_API_KEY не настроен."
    cmd = [sys.executable, str(ROOT / "scripts" / "screen_news_titles_groq.py"),
           "--db", str(db_path), "--team", team, "--days", str(days),
           "--models", model]
    if sport:
        cmd.extend(("--sport", sport))
    try:
        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=180,
                                check=False)
    except subprocess.TimeoutExpired:
        return "Groq не ответил за 3 минуты."
    except OSError as exc:
        return "Не удалось запустить анализ новостей: " + str(exc)[:150]
    if result.returncode != 0:
        print("Groq screening error: " + (result.stderr or result.stdout)[-700:], flush=True)
        return "Groq вернул ошибку. Проверь ключ, лимиты и логи контейнера."
    print("Groq title screening completed for " + team, flush=True)
    return None


def _same_odds_team(a: str, b: str, sport: str) -> bool:
    """Handle NBA/NHL city abbreviations without mapping provider team IDs."""
    left = re.findall(r"[\w]+", a.casefold())
    right = re.findall(r"[\w]+", b.casefold())
    if left == right:
        return True
    # Examples: New York Rangers / NY Rangers, Los Angeles Lakers / LA Lakers.
    # Require BOTH opponents and kickoff to match before accepting the event.
    return (sport in {"hockey", "basketball"} and bool(left and right)
            and len(left[-1]) >= 4 and left[-1] == right[-1])


def _verified_odds_matches(db: sqlite3.Connection, match: dict, provider: str) -> list[str]:
    """Verify both opponents and kickoff; no shared external IDs required."""
    rows = db.execute("""SELECT external_id,home_name,away_name,kickoff_utc
        FROM odds_events WHERE provider=? AND sport=?""", (provider, match["sport"])).fetchall()
    target_time = parse_utc(match["kickoff_utc"])
    if not target_time or not match["home"] or not match["away"]:
        return []
    matches = []
    for row in rows:
        event_time = parse_utc(row["kickoff_utc"])
        if (event_time and abs((target_time - event_time).total_seconds()) <= 900
                and _same_odds_team(row["home_name"] or "", match["home"], match["sport"])
                and _same_odds_team(row["away_name"] or "", match["away"], match["sport"])):
            matches.append(row["external_id"])
    return matches


def _api_sports_league_and_season(db: sqlite3.Connection, match: dict) -> tuple[str | None, str | None]:
    """Find this competition's own API-Sports ID; never copy other providers' IDs."""
    row = db.execute("""
        SELECT c.id,c.name,c.country,s.label
        FROM canonical_matches m
        LEFT JOIN competitions c ON c.id=m.competition_id
        LEFT JOIN seasons s ON s.id=m.season_id
        WHERE m.id=?
    """, (match["id"],)).fetchone()
    if not row or row["id"] is None:
        return None, None
    mappings = db.execute("""
        SELECT external_id FROM competition_external_ids
        WHERE competition_id=? AND provider='api-sports' AND sport=?
    """, (row["id"], match["sport"])).fetchall()
    league_ids = [str(item[0]) for item in mappings]
    if not league_ids:
        expected = (country_key(row["country"]), league_key(match["sport"], row["name"]))
        league_ids = [external_id for (sport, external_id), scope in api_sports_leagues().items()
                      if sport == match["sport"] and scope == expected]
    kickoff = parse_utc(match["kickoff_utc"])
    label = str(row["label"] or "")
    if label[:4].isdigit():
        season = label[:4]
    elif kickoff:
        # Most competitions named in this catalog use the start year of the season.
        season = str(kickoff.year if kickoff.month >= 7 else kickoff.year - 1)
    else:
        season = None
    return (league_ids[0], season) if len(league_ids) == 1 else (None, season)


def _store_verified_api_sports_fixture(db: sqlite3.Connection, match: dict,
                                        event: dict) -> str | None:
    """Persist fixture and both team IDs only after a unique match is verified."""
    sport = match["sport"]
    parsed = parse_api_sports(sport, event)
    if parsed is None or parsed["fixture_id"] is None:
        return None
    external_id = str(parsed["fixture_id"])
    collision = db.execute("""
        SELECT match_id FROM match_external_ids
        WHERE provider='api-sports' AND sport=? AND external_id=?
    """, (sport, external_id)).fetchone()
    if collision and collision[0] != match["id"]:
        return None
    members = db.execute("""
        SELECT team_id FROM match_participants WHERE match_id=? ORDER BY position
    """, (match["id"],)).fetchall()
    if len(members) != 2 or any(row["team_id"] is None for row in members):
        return None
    for member, remote_id in zip(members, (parsed["home_id"], parsed["away_id"])):
        if remote_id is None:
            continue
        other = db.execute("""
            SELECT team_id FROM team_external_ids
            WHERE provider='api-sports' AND sport=? AND external_id=?
        """, (sport, str(remote_id))).fetchone()
        if other and other[0] != member["team_id"]:
            return None
    with db:
        db.execute("""INSERT OR IGNORE INTO match_external_ids
            (match_id,provider,sport,external_id) VALUES(?,'api-sports',?,?)
        """, (match["id"], sport, external_id))
        for member, remote_id in zip(members, (parsed["home_id"], parsed["away_id"])):
            if remote_id is not None:
                db.execute("""INSERT OR IGNORE INTO team_external_ids
                    (team_id,provider,sport,external_id) VALUES(?,'api-sports',?,?)
                """, (member["team_id"], sport, str(remote_id)))
    return external_id


def _discover_api_sports_id(db: sqlite3.Connection, match: dict) -> tuple[str | None, str]:
    """Search one cached API-Sports calendar day across all four supported sports."""
    kickoff = parse_utc(match["kickoff_utc"])
    if kickoff is None or match["sport"] not in SPORTS:
        return None, "Нет даты или этот вид спорта не поддерживается API-Sports."
    sport = match["sport"]
    endpoint = "/fixtures" if sport == "football" else "/games"
    api = ScheduleApi(db, "api-sports", budget=1, delay=0, timeout=25)
    payload = api.get(sport, endpoint, {"date": kickoff.date().isoformat()}, ttl_hours=6)
    if payload is None:
        return None, "API-Sports не дал расписание на эту дату (возможно, лимит бесплатного тарифа)."
    candidates = []
    for event in payload.get("response") or []:
        if not isinstance(event, dict):
            continue
        parsed = parse_api_sports(sport, event)
        if parsed is None:
            continue
        event_time = parse_utc(parsed["kickoff"])
        if (event_time and abs((kickoff - event_time).total_seconds()) <= 900
                and _same_odds_team(parsed["home_name"] or "", match["home"] or "", sport)
                and _same_odds_team(parsed["away_name"] or "", match["away"] or "", sport)):
            candidates.append(event)
    if len(candidates) != 1:
        return None, ("API-Sports: матч не найден в расписании на эту дату." if not candidates
                      else "API-Sports: несколько совпадений, ID не сохранён.")
    found = _store_verified_api_sports_fixture(db, match, candidates[0])
    return (found, "API-Sports: ID матча найден и сохранён." if found else
            "API-Sports: конфликт существующих ID, автоматическая привязка отменена.")


def refresh_match_odds(db_path: Path, match_id: int) -> str:
    """Resolve missing provider IDs from actual fixtures, then fetch match odds."""
    load_local_env()
    with closing(connect(db_path)) as db:
        match = get_match(db, match_id)
        if not match:
            return "Матч отсутствует в базе."
        api_id = api_sports_match_id(db, match_id)
        api_key = os.environ.get("API_SPORTS_KEY", "").strip()
        alt_key = os.environ.get("THE_ODDS_API_KEY", "").strip()
        cached = latest_odds(db, match_id)
        if cached and cached["quote_count"]:
            fetched = parse_utc(cached["fetched_at"])
            if fetched and datetime.now(timezone.utc) - fetched < timedelta(minutes=30):
                return "Показаны сохранённые коэффициенты (получены менее 30 минут назад)."
        problem = ""
        if not api_id and api_key and not api_key.startswith("your_"):
            api_id, problem = _discover_api_sports_id(db, match)
            print(f"  MATCH ID LOOKUP {match['sport']} #{match_id}: {problem}", flush=True)
        if api_id and api_key and not api_key.startswith("your_"):
            try:
                api = ApiClient("api-sports", api_key, max_requests=1, delay=0, timeout=25)
                events, quotes = collect_api_sports(db, api, match["sport"],
                                                    api_id, None, None, None)
                if quotes:
                    return f"API-Sports: получено событий {events}, коэффициентов {quotes}."
                problem = "API-Sports: котировок для матча пока нет. "
            except (RuntimeError, ValueError, urllib.error.URLError) as exc:
                problem = "API-Sports: " + str(exc)[:160] + ". "

        if not api_id and api_key and not api_key.startswith("your_"):
            league_id, season = _api_sports_league_and_season(db, match)
            if league_id and season and match["sport"] != "football":
                # Odds by league are supported for hockey/basketball/volleyball.
                # They may be available before fixture-by-date on a free plan.
                cache_key = f"api_sports_odds:{match['sport']}:{league_id}:{season}"
                row = db.execute("SELECT value FROM bot_metadata WHERE key=?",
                                 (cache_key,)).fetchone()
                fetched = parse_utc(row[0]) if row else None
                recent = (fetched is not None and
                          datetime.now(timezone.utc) - fetched < timedelta(minutes=30))
                try:
                    if not recent:
                        api = ApiClient("api-sports", api_key, max_requests=1, delay=0, timeout=25)
                        events, quotes = collect_api_sports(db, api, match["sport"],
                                                            None, league_id, season, None)
                        db.execute("""INSERT INTO bot_metadata(key,value) VALUES(?,?)
                            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                                   (cache_key, datetime.now(timezone.utc).isoformat()))
                        db.commit()
                        print(f"  API-SPORTS LEAGUE ODDS {match['sport']} {league_id}/{season}: "
                              f"events={events} quotes={quotes}", flush=True)
                    found = _verified_odds_matches(db, match, "api-sports")
                    if len(found) == 1:
                        link_verified_event(db, "api-sports", match["sport"], found[0], match_id)
                        db.commit()
                        return "API-Sports: коэффициенты найдены по лиге и привязаны к матчу."
                    if len(found) > 1:
                        problem = "API-Sports: неоднозначное совпадение коэффициентов. "
                except (RuntimeError, ValueError, urllib.error.URLError) as exc:
                    problem = "API-Sports: " + str(exc)[:160] + ". "

        league_key = THE_ODDS_LEAGUES.get((match["sport"],
                                            (match["competition"] or "").casefold().strip()))
        if league_key and alt_key and not alt_key.startswith("your_"):
            try:
                cache_key = "odds_league_last_fetch:" + league_key
                cache_row = db.execute("SELECT value FROM bot_metadata WHERE key=?",
                                       (cache_key,)).fetchone()
                cached_at = parse_utc(cache_row[0]) if cache_row else None
                recently_loaded = (cached_at is not None and
                                   datetime.now(timezone.utc) - cached_at < timedelta(minutes=30))
                if not recently_loaded:
                    api = ApiClient("the-odds-api", alt_key, max_requests=1, delay=0,
                                    timeout=25)
                    events, quotes = collect_the_odds_api(db, api, match["sport"],
                                                          league_key, None,
                                                          "h2h,spreads,totals", "eu")
                    db.execute("""INSERT INTO bot_metadata(key,value) VALUES(?,?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                               (cache_key, datetime.now(timezone.utc).isoformat()))
                    db.commit()
                matches = _verified_odds_matches(db, match, "the-odds-api")
                if len(matches) == 1:
                    link_verified_event(db, "the-odds-api", match["sport"],
                                        matches[0], match_id)
                    db.commit()
                    return ("The Odds API: совпадение по двум командам и времени; "
                            + ("использован кеш лиги." if recently_loaded else "коэффициенты обновлены."))
                if not matches:
                    return ((problem + " ").strip() + " The Odds API: в доступных котировках лиги пока нет этого матча "
                            "(или отличается время начала). "
                            + ("Использован кеш лиги." if recently_loaded else "Данные лиги сохранены."))
                return "The Odds API: неоднозначное совпадение; коэффициенты не привязаны."
            except (RuntimeError, ValueError, urllib.error.URLError) as exc:
                problem += "The Odds API: " + str(exc)[:160] + ". "
        if problem:
            return problem.strip()
        if not api_id and not league_key:
            return "Нет подтверждённого API-Sports ID этого матча и подходящего массового рынка The Odds API."
        if not api_id and league_key:
            return "Нет API-Sports ID; для резервного поиска нужен THE_ODDS_API_KEY."
        return "Нужен API_SPORTS_KEY (или доступный The Odds API)."


class Bot:
    def __init__(self, api: TelegramAPI, db_path: Path, allowed_ids: set[int],
                 *, news_days: int = 14, news_model: str = "openai/gpt-oss-20b",
                 tz_name: str = "Asia/Almaty", news_runner=run_news_screen,
                 odds_runner=refresh_match_odds) -> None:
        self.api, self.db_path = api, db_path
        self.allowed_ids = allowed_ids
        self.news_days, self.news_model, self.tz_name = news_days, news_model, tz_name
        self.news_runner, self.odds_runner = news_runner, odds_runner

    def send(self, chat_id: int, text: str, buttons: dict | None = None) -> None:
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = buttons
        self.api.call("sendMessage", payload)

    def sport_menu(self, chat_id: int) -> None:
        self.send(chat_id, "🏟 <b>SportBot — исследовательский прототип</b>\n"
                  "Выбери вид спорта:", keyboard(
                      [button("⚽ Футбол", "s:football"), button("🏒 Хоккей", "s:hockey")],
                      [button("🏀 Баскетбол", "s:basketball"),
                       button("🏐 Волейбол", "s:volleyball")]))

    def search_prompt(self, chat_id: int, sport: str) -> None:
        self.send(chat_id, f"{SPORT_NAMES[sport]}\n\nНапиши название команды <b>как в базе</b>. "
                  "Без перевода и транслитерации. Например: <code>Chelsea</code>.",
                  keyboard([button("↩️ Другой спорт", "sports")]))

    def show_team(self, chat_id: int, user_id: int, team_id: int) -> None:
        with closing(connect(self.db_path)) as db:
            team = get_team(db, team_id)
            if not team or team["sport"] not in SPORTS:
                self.send(chat_id, "Команда не найдена. Выбери спорт заново.")
                return
            set_team(db, user_id, team_id)
            matches = upcoming_matches(db, team_id)
        gender_label = " · ♀ женская команда" if team["gender"] == "women" else ""
        title = (f"<b>{safe_html(team['name'])}</b> — {SPORT_NAMES[team['sport']]}"
                 f"{gender_label}")
        text = title + "\n\n<b>Ближайшие матчи (45 дней)</b>"
        # Keep news immediately visible, even when the team has many fixtures.
        rows = [[button("📰 Получить новости (Groq)", f"n:{team_id}")]]
        if not matches:
            text += "\nПока нет матчей в нашем расписании. Это может быть пробел источника."
        for item in matches:
            opponent = item["away"] if item["home_team_id"] == team_id else item["home"]
            label = f"{format_kickoff(item['kickoff_utc'], self.tz_name).split(' (')[0]} · {opponent or '?'}"
            rows.append([button("🏟 " + label, f"m:{item['id']}")])
        rows.extend([[button("🔎 Искать другую команду", "search"),
                      button("↩️ Виды спорта", "sports")]])
        self.send(chat_id, text, {"inline_keyboard": rows})

    def show_match(self, chat_id: int, match_id: int, selected_team_id: int) -> None:
        with closing(connect(self.db_path)) as db:
            match = get_match(db, match_id)
            if not match or match["sport"] not in SPORTS:
                self.send(chat_id, "Матч не найден.")
                return
            providers = [row[0] for row in db.execute(
                "SELECT provider FROM match_external_ids WHERE match_id=? ORDER BY provider",
                (match_id,))]
        msg = (f"🏟 <b>{safe_html(match['home'])} — {safe_html(match['away'])}</b>\n"
               f"🏆 {safe_html(match['competition'] or 'Турнир не указан')}\n"
               f"⏰ {safe_html(format_kickoff(match['kickoff_utc'], self.tz_name))}\n"
               f"Статус: {safe_html(match['status'] or 'неизвестен')}\n"
               f"Источники расписания: {safe_html(', '.join(providers) or 'нет')}\n\n"
               "Коэффициенты и их актуальность проверяем отдельным запросом.")
        self.send(chat_id, msg, keyboard(
            [button("💰 Загрузить коэффициенты", f"o:{match_id}")],
            [button("📰 Новости команды (Groq)", f"n:{selected_team_id}")],
            [button("↩️ К команде", "back"), button("🏟 Виды спорта", "sports")]))

    def show_news(self, chat_id: int, team_id: int) -> None:
        with closing(connect(self.db_path)) as db:
            team = get_team(db, team_id)
        if not team:
            self.send(chat_id, "Команда не найдена.")
            return
        self.send(chat_id, f"📰 Запрашиваю Groq: отбираю заголовки за {self.news_days} дней "
                  f"для {safe_html(team['name'])}. Это может занять минуту…")
        error = self.news_runner(self.db_path, team["name"], self.news_days,
                                 self.news_model, team["sport"])
        if error:
            self.send(chat_id, "⚠️ " + safe_html(error), keyboard(
                [button("↩️ К команде", f"t:{team_id}")]))
            return
        with closing(connect(self.db_path)) as db:
            news = screened_news(db, team["name"], self.news_model,
                                 days=self.news_days, limit=100)
        messages = render_news_messages(team["name"], self.news_days, news)
        buttons = keyboard(
            [button("🔄 Ещё раз запросить Groq", f"n:{team_id}")],
            [button("↩️ К команде", f"t:{team_id}")])
        for index, message in enumerate(messages):
            if index:
                time.sleep(1.1)
            self.send(chat_id, message, buttons if index == len(messages) - 1 else None)

    def show_odds(self, chat_id: int, match_id: int, selected_team_id: int,
                  *, refresh: bool = False) -> None:
        note = ""
        if refresh:
            self.send(chat_id, "💰 Запрашиваю свежие коэффициенты у провайдера…")
            note = self.odds_runner(self.db_path, match_id)
        with closing(connect(self.db_path)) as db:
            match, odds = get_match(db, match_id), latest_odds(db, match_id)
        if not match:
            self.send(chat_id, "Матч не найден.")
            return
        text = (f"💰 <b>{safe_html(match['home'])} — {safe_html(match['away'])}</b>\n"
                + (safe_html(note) + "\n" if note else ""))
        if not odds or not odds["quote_count"]:
            text += "\nНет сохранённых коэффициентов для этого матча."
            self.send(chat_id, text, keyboard(
                [button("🔄 Повторить запрос", f"o:{match_id}")],
                [button("📰 Новости команды (Groq)", f"n:{selected_team_id}")],
                [button("↩️ К матчу", f"m:{match_id}")]))
            return
        rows = keyboard(
            [button("🔄 Загрузить свежие", f"o:{match_id}")],
            [button("📰 Новости команды (Groq)", f"n:{selected_team_id}")],
            [button("↩️ К матчу", f"m:{match_id}")])
        chunks = render_odds_messages(match, odds, note)
        for index, chunk in enumerate(chunks):
            if index:
                time.sleep(1.1)  # Avoid Telegram per-chat flood limits.
            self.send(chat_id, chunk, rows if index == len(chunks) - 1 else None)

    def handle_update(self, update: dict) -> None:
        callback = update.get("callback_query")
        message = (callback or {}).get("message") if callback else update.get("message")
        if not message or message.get("chat", {}).get("type") != "private":
            return
        chat_id = int(message["chat"]["id"])
        sender = (callback or update.get("message") or {}).get("from") or {}
        user_id = int(sender.get("id") or 0)
        if callback:
            # Telegram clients keep the spinner until we acknowledge the callback.
            self.api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
        if user_id not in self.allowed_ids:
            self.send(chat_id, f"🔒 Этот прототип закрыт. Твой Telegram ID: <code>{user_id}</code>.\n"
                      "Добавь его в TELEGRAM_ALLOWED_USER_IDS в .env и перезапусти бота.")
            return
        if callback:
            data = str(callback.get("data") or "")
            if data == "sports":
                return self.sport_menu(chat_id)
            if data == "search":
                with closing(connect(self.db_path)) as db:
                    sport = session(db, user_id)["sport"]
                return self.search_prompt(chat_id, sport) if sport in SPORTS else self.sport_menu(chat_id)
            if data == "back":
                with closing(connect(self.db_path)) as db:
                    team_id = session(db, user_id)["team_id"]
                return self.show_team(chat_id, user_id, team_id) if team_id else self.sport_menu(chat_id)
            if data.startswith("s:"):
                sport = data[2:]
                if sport not in SPORTS:
                    return self.sport_menu(chat_id)
                with closing(connect(self.db_path)) as db:
                    set_sport(db, user_id, sport)
                return self.search_prompt(chat_id, sport)
            action, sep, argument = data.partition(":")
            if not sep:
                return self.sport_menu(chat_id)
            parts = argument.split(":")
            if not parts[0].isdigit() or (len(parts) > 1 and not parts[1].isdigit()):
                return self.send(chat_id, "Кнопка устарела. /start")
            entity_id = int(parts[0])
            if action == "t":
                return self.show_team(chat_id, user_id, entity_id)
            with closing(connect(self.db_path)) as db:
                selected = session(db, user_id)["team_id"]
                match = get_match(db, entity_id) if action in ("m", "o", "p") else None
            if action == "n" and selected == entity_id:
                return self.show_news(chat_id, entity_id)
            if action in ("m", "o", "p") and match and selected in (
                    match["home_team_id"], match["away_team_id"]):
                if action == "m":
                    return self.show_match(chat_id, entity_id, selected)
                if action == "o":
                    return self.show_odds(chat_id, entity_id, selected, refresh=True)
                # Legacy pagination buttons display all stored odds without a new API call.
                return self.show_odds(chat_id, entity_id, selected)
            return self.send(chat_id, "Выбери команду заново: /start")

        content = (message.get("text") or "").strip()
        if content.startswith("/start") or content.startswith("/menu") or content.startswith("/help"):
            return self.sport_menu(chat_id)
        with closing(connect(self.db_path)) as db:
            sport = session(db, user_id)["sport"]
            matches = find_teams(db, sport, content) if sport else []
        if not sport:
            return self.sport_menu(chat_id)
        if not content or content.startswith("/"):
            return self.search_prompt(chat_id, sport)
        if not matches:
            return self.send(chat_id, f"Не нашёл <code>{safe_html(content[:80])}</code> "
                             f"в разделе {SPORT_NAMES[sport]}.\n"
                             "Проверь название по нашей БД; перевода и исправления ввода нет.",
                             keyboard([button("↩️ Виды спорта", "sports")]))
        rows = [[button(f"{team['name']}{' ♀ жен.' if team['gender'] == 'women' else ''} · #{team['id']} "
                        f"({team['providers'] or 'без ID источника'})",
                        f"t:{team['id']}")] for team in matches]
        rows.append([button("↩️ Виды спорта", "sports")])
        self.send(chat_id, f"Найдено команд: {len(matches)}. Выбери нужную:",
                  {"inline_keyboard": rows})


def allowed_users(value: str) -> set[int]:
    try:
        return {int(piece.strip()) for piece in value.replace(";", ",").split(",")
                if piece.strip()}
    except ValueError as exc:
        raise ValueError("TELEGRAM_ALLOWED_USER_IDS must contain numeric IDs") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description="SportBot four-sport Telegram demo")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--poll-timeout", type=int, default=25)
    parser.add_argument("--news-days", type=int, default=14)
    parser.add_argument("--news-model", choices=["openai/gpt-oss-20b", "openai/gpt-oss-120b"],
                        default="openai/gpt-oss-20b")
    parser.add_argument("--timezone", default="Asia/Almaty")
    parser.add_argument("--check", action="store_true", help="Check local DB/config without Telegram calls")
    args = parser.parse_args()
    if not 1 <= args.poll_timeout <= 50 or not 1 <= args.news_days <= 90:
        parser.error("Invalid timeout or news lookback")
    load_local_env()
    try:
        allowed = allowed_users(os.environ.get("TELEGRAM_ALLOWED_USER_IDS", ""))
    except ValueError as exc:
        parser.error(str(exc))
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    with closing(connect(Path(args.db))) as db:
        team_count = db.execute("SELECT COUNT(*) FROM teams WHERE sport IN (?,?,?,?)", SPORTS).fetchone()[0]
        match_count = db.execute("SELECT COUNT(*) FROM canonical_matches WHERE sport IN (?,?,?,?)", SPORTS).fetchone()[0]
        offset = get_offset(db)
    print(f"Catalog: {team_count} teams, {match_count} matches across four sports; "
          f"allowed Telegram IDs: {len(allowed)}; token configured: {bool(token and not token.startswith('your_'))}",
          flush=True)
    if args.check:
        return 0
    if not token or token.startswith("your_"):
        parser.error("Set TELEGRAM_BOT_TOKEN in .env (get it from @BotFather)")
    if not allowed:
        print("No TELEGRAM_ALLOWED_USER_IDS configured: /start will show your ID, "
              "but will not execute any paid provider calls.", flush=True)
    api = TelegramAPI(token)
    bot = Bot(api, Path(args.db), allowed, news_days=args.news_days,
              news_model=args.news_model, tz_name=args.timezone)
    print("Telegram long polling started (no webhook).", flush=True)
    while True:
        try:
            updates = api.call("getUpdates", {"offset": offset, "timeout": args.poll_timeout,
                                             "allowed_updates": ["message", "callback_query"]},
                               timeout=args.poll_timeout + 15)
            for update in updates:
                update_id = int(update["update_id"])
                if update_id < offset:
                    continue
                try:
                    bot.handle_update(update)
                except (ValueError, RuntimeError, sqlite3.Error, OSError) as exc:
                    print(f"Telegram update {update_id} failed: {type(exc).__name__}: {str(exc)[:250]}",
                          flush=True)
                # Store offset to avoid charging a provider twice after a restart.
                offset = update_id + 1
                with closing(connect(Path(args.db))) as db:
                    set_offset(db, offset)
        except KeyboardInterrupt:
            print("Telegram bot stopped.")
            return 0
        except (RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
            print("Polling failed: " + str(exc)[:250], flush=True)
            time.sleep(3)


if __name__ == "__main__":
    raise SystemExit(main())
