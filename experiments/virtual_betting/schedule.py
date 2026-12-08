"""Independent one-shot football schedule loader and result refresher.

Uses API-Sports directly and stores only the experiment's fixtures in the
virtual-betting SQLite database. It never reads or writes SportBot's main DB.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("VIRTUAL_BETTING_DB", "/app/data/virtual_betting.sqlite3"))
API_URL = "https://v3.football.api-sports.io/fixtures"
ALMATY = ZoneInfo("Asia/Almaty")

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiment_matches (
    fixture_id TEXT PRIMARY KEY,
    match_key TEXT NOT NULL UNIQUE,
    league_id INTEGER,
    league_name TEXT,
    country TEXT,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    kickoff_utc TEXT NOT NULL,
    kickoff_local TEXT NOT NULL,
    status TEXT,
    home_score INTEGER,
    away_score INTEGER,
    odds_checked_at TEXT,
    odds_status TEXT NOT NULL DEFAULT 'waiting',
    next_result_check_utc TEXT NOT NULL,
    result_checked_at TEXT,
    result_status TEXT NOT NULL DEFAULT 'waiting',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS experiment_matches_kickoff_idx
    ON experiment_matches(kickoff_utc);
CREATE INDEX IF NOT EXISTS experiment_matches_result_idx
    ON experiment_matches(result_status,next_result_check_utc);
"""


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=20000")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def api_get(params: dict, timeout: int = 25) -> dict:
    key = os.getenv("API_SPORTS_KEY", "").strip()
    if not key or key == "your_api_sports_key_here":
        raise RuntimeError("API_SPORTS_KEY is not configured")
    url = API_URL + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={
        "x-apisports-key": key, "accept": "application/json",
        "user-agent": "SportBotVirtualExperiment/1.0",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise RuntimeError("API-Sports error: " + str(payload["errors"])[:300])
    return payload


def target_league_ids() -> set[int]:
    path = ROOT / "config" / "target_competitions.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        int(item["api_sports_id"])
        for item in data["sports"]["football"]
        if item.get("status") == "candidate" and item.get("api_sports_id") is not None
    }


def parse_fixture(item: dict) -> dict | None:
    fixture = item.get("fixture") or {}
    teams = item.get("teams") or {}
    league = item.get("league") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    fixture_id = fixture.get("id")
    kickoff = fixture.get("date")
    if fixture_id is None or not kickoff or not home.get("name") or not away.get("name"):
        return None
    when = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    if when.tzinfo is None:
        return None
    utc = when.astimezone(timezone.utc)
    status = (fixture.get("status") or {}).get("short")
    goals = item.get("goals") or {}
    return {
        "fixture_id": str(fixture_id),
        "match_key": "api-sports:" + str(fixture_id),
        "league_id": league.get("id"),
        "league_name": league.get("name"),
        "country": league.get("country"),
        "home": str(home["name"]),
        "away": str(away["name"]),
        "kickoff_utc": utc.isoformat(timespec="seconds"),
        "kickoff_local": utc.astimezone(ALMATY).isoformat(timespec="minutes"),
        "status": status,
        "home_score": goals.get("home"),
        "away_score": goals.get("away"),
    }


def load_week(db: sqlite3.Connection, start: date, days: int = 7) -> int:
    allowed = target_league_ids()
    now = datetime.now(timezone.utc)
    inserted = 0
    for offset in range(days):
        day = start + timedelta(days=offset)
        payload = api_get({"date": day.isoformat(), "timezone": "UTC"})
        if offset:
            time.sleep(2)
        for item in payload.get("response") or []:
            row = parse_fixture(item)
            if not row or row["league_id"] not in allowed:
                continue
            kickoff = datetime.fromisoformat(row["kickoff_utc"])
            next_check = (kickoff + timedelta(hours=4)).isoformat(timespec="seconds")
            with db:
                cur = db.execute("""
                    INSERT INTO experiment_matches(
                      fixture_id,match_key,league_id,league_name,country,home,away,
                      kickoff_utc,kickoff_local,status,home_score,away_score,
                      next_result_check_utc,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(fixture_id) DO UPDATE SET
                      league_id=excluded.league_id,league_name=excluded.league_name,
                      country=excluded.country,home=excluded.home,away=excluded.away,
                      kickoff_utc=excluded.kickoff_utc,kickoff_local=excluded.kickoff_local,
                      status=excluded.status,home_score=excluded.home_score,
                      away_score=excluded.away_score
                """, (
                    row["fixture_id"],row["match_key"],row["league_id"],row["league_name"],
                    row["country"],row["home"],row["away"],row["kickoff_utc"],
                    row["kickoff_local"],row["status"],row["home_score"],row["away_score"],
                    next_check,now.isoformat(timespec="seconds"),
                ))
                inserted += cur.rowcount > 0
    return inserted


def refresh_result_date(db: sqlite3.Connection, day: str) -> int:
    payload = api_get({"date": day, "timezone": "UTC"})
    by_id = {}
    for item in payload.get("response") or []:
        row = parse_fixture(item)
        if row:
            by_id[row["fixture_id"]] = row
    rows = db.execute("""
        SELECT fixture_id FROM experiment_matches
        WHERE substr(kickoff_utc,1,10)=? AND result_status='waiting'
    """, (day,)).fetchall()
    updated = 0
    now = datetime.now(timezone.utc)
    for item in rows:
        row = by_id.get(item["fixture_id"])
        if not row:
            with db:
                db.execute("UPDATE experiment_matches SET result_checked_at=?,next_result_check_utc=? WHERE fixture_id=?", (now.isoformat(timespec="seconds"), (now + timedelta(hours=4)).isoformat(timespec="seconds"), item["fixture_id"]))
            continue
        finished = row["status"] in {"FT", "AET", "PEN"}
        # Column is NOT NULL; finished rows are excluded by result_status anyway.
        next_check = (now + timedelta(hours=4)).isoformat(timespec="seconds")
        with db:
            db.execute("""
                UPDATE experiment_matches SET status=?,home_score=?,away_score=?,
                  result_checked_at=?,result_status=?,next_result_check_utc=?
                WHERE fixture_id=?
            """, (
                row["status"],row["home_score"],row["away_score"],
                now.isoformat(timespec="seconds"),"finished" if finished else "waiting",
                next_check,item["fixture_id"],
            ))
        updated += 1
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("load",))
    parser.add_argument("--from-date", default=date.today().isoformat())
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.days <= 7:
        parser.error("--days must be between 1 and 7")
    start = date.fromisoformat(args.from_date)
    with connect() as db:
        count = load_week(db, start, args.days)
        total = db.execute("SELECT COUNT(*) FROM experiment_matches").fetchone()[0]
    print(f"Loaded/updated {count} fixtures; {total} total in experiment schedule")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
