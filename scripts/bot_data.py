"""Small SQLite view model for the four-sport Telegram demo.

The bot never transliterates or substitutes names: search uses canonical `teams.name`.
No sports/API requests are made by any function in this module.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from catalog_db import ensure_news_ai_screenings, init_catalog
from odds_store import init_odds


SPORTS = ("football", "hockey", "basketball", "volleyball")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA journal_mode=WAL")
    init_catalog(db)
    ensure_news_ai_screenings(db)
    init_odds(db)
    db.execute("""CREATE TABLE IF NOT EXISTS bot_sessions (
        user_id INTEGER PRIMARY KEY,
        sport TEXT,
        team_id INTEGER REFERENCES teams(id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS bot_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""")
    db.commit()
    return db


def session(db: sqlite3.Connection, user_id: int) -> dict:
    row = db.execute("SELECT sport,team_id FROM bot_sessions WHERE user_id=?",
                     (user_id,)).fetchone()
    return dict(row) if row else {"sport": None, "team_id": None}


def set_sport(db: sqlite3.Connection, user_id: int, sport: str) -> None:
    if sport not in SPORTS:
        raise ValueError("Unsupported sport")
    db.execute("""INSERT INTO bot_sessions(user_id,sport,team_id)
        VALUES(?,?,NULL) ON CONFLICT(user_id) DO UPDATE SET
        sport=excluded.sport,team_id=NULL""", (user_id, sport))
    db.commit()


def set_team(db: sqlite3.Connection, user_id: int, team_id: int) -> None:
    team = get_team(db, team_id)
    if not team:
        raise ValueError("Team not found")
    db.execute("""INSERT INTO bot_sessions(user_id,sport,team_id)
        VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET
        sport=excluded.sport,team_id=excluded.team_id""",
               (user_id, team["sport"], team_id))
    db.commit()


def find_teams(db: sqlite3.Connection, sport: str, query: str, limit: int = 12) -> list[dict]:
    """Case-insensitive literal substring, no automatic aliases/translation."""
    needle = query.strip().casefold()
    if not needle or sport not in SPORTS:
        return []
    rows = db.execute("""SELECT t.id,t.sport,t.name,t.gender,t.country,
        (SELECT GROUP_CONCAT(DISTINCT provider) FROM team_external_ids
         WHERE team_id=t.id) AS providers
        FROM teams t WHERE t.sport=?""", (sport,)).fetchall()
    matches = [dict(row) for row in rows if needle in row["name"].casefold()]
    matches.sort(key=lambda row: (
        0 if row["name"].casefold() == needle else
        1 if row["name"].casefold().startswith(needle) else 2,
        len(row["name"]), row["name"].casefold(), row["id"]
    ))
    return matches[:limit]


def get_team(db: sqlite3.Connection, team_id: int) -> dict | None:
    row = db.execute("SELECT id,sport,name,gender,country FROM teams WHERE id=?",
                     (team_id,)).fetchone()
    return dict(row) if row else None


MATCH_SELECT = """SELECT m.id,m.sport,m.kickoff_utc,m.status,
    c.name AS competition,
    MAX(CASE WHEN p.position=1 THEN COALESCE(t.name,pl.name) END) AS home,
    MAX(CASE WHEN p.position=2 THEN COALESCE(t.name,pl.name) END) AS away,
    MAX(CASE WHEN p.position=1 THEN p.team_id END) AS home_team_id,
    MAX(CASE WHEN p.position=2 THEN p.team_id END) AS away_team_id
    FROM canonical_matches m
    LEFT JOIN competitions c ON c.id=m.competition_id
    LEFT JOIN match_participants p ON p.match_id=m.id
    LEFT JOIN teams t ON t.id=p.team_id
    LEFT JOIN players pl ON pl.id=p.player_id"""


def get_match(db: sqlite3.Connection, match_id: int) -> dict | None:
    row = db.execute(MATCH_SELECT + " WHERE m.id=? GROUP BY m.id",
                     (match_id,)).fetchone()
    return dict(row) if row else None


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def upcoming_matches(db: sqlite3.Connection, team_id: int, *, days: int = 45,
                     limit: int = 10, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    rows = db.execute(MATCH_SELECT + """
        JOIN match_participants chosen ON chosen.match_id=m.id
        WHERE chosen.team_id=? AND m.kickoff_utc IS NOT NULL
        GROUP BY m.id ORDER BY m.kickoff_utc ASC LIMIT 500
    """, (team_id,)).fetchall()
    until = now + timedelta(days=days)
    result = []
    for row in rows:
        kickoff = parse_utc(row["kickoff_utc"])
        if kickoff and now <= kickoff <= until and (row["status"] or "").casefold() not in (
            "ft", "finished", "ended", "cancelled", "canceled", "postponed"
        ):
            result.append(dict(row))
    result.sort(key=lambda row: parse_utc(row["kickoff_utc"]))
    return result[:limit]


def screened_news(db: sqlite3.Connection, team: str, model: str, *, days: int = 14,
                  limit: int = 15, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.execute("""
        SELECT a.id,a.title,a.canonical_url,a.published_at,
            n.category,n.reason_ru,n.title_ru,n.event_id,n.screened_at
        FROM news_ai_screenings n JOIN news_articles a ON a.id=n.article_id
        WHERE n.team=? COLLATE NOCASE AND n.model=? AND n.decision='selected'
          AND (a.published_at>=? OR a.first_seen_at>=?)
        ORDER BY COALESCE(a.published_at,a.first_seen_at) DESC LIMIT ?
    """, (team, model, since, since, limit)).fetchall()
    return [dict(row) for row in rows]


def api_sports_match_id(db: sqlite3.Connection, match_id: int) -> str | None:
    row = db.execute("""SELECT external_id FROM match_external_ids
        WHERE match_id=? AND provider='api-sports' LIMIT 1""", (match_id,)).fetchone()
    return str(row[0]) if row else None


def latest_odds(db: sqlite3.Connection, match_id: int) -> dict | None:
    row = db.execute("""SELECT o.provider,o.external_id,s.id AS snapshot_id,s.fetched_at
        FROM odds_events o JOIN odds_snapshots s
          ON s.provider=o.provider AND s.sport=o.sport AND s.external_id=o.external_id
        WHERE o.match_id=? ORDER BY s.fetched_at DESC,s.id DESC LIMIT 1
    """, (match_id,)).fetchone()
    if not row:
        return None
    quotes = db.execute("""SELECT bookmaker_name,market_name,outcome_name,line,price
        FROM odds_quotes WHERE snapshot_id=?
        ORDER BY bookmaker_name COLLATE NOCASE,market_name COLLATE NOCASE,id
    """, (row["snapshot_id"],)).fetchall()
    groups = []
    for q in quotes:
        key = (q["bookmaker_name"], q["market_name"])
        if not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "bookmaker": key[0], "market": key[1], "outcomes": []})
        groups[-1]["outcomes"].append({"name": q["outcome_name"],
                                        "line": q["line"], "price": q["price"]})
    return {**dict(row), "quote_count": len(quotes), "group_count": len(groups),
            "bookmaker_count": len({q["bookmaker_name"] for q in quotes}),
            "groups": groups}


def get_offset(db: sqlite3.Connection) -> int:
    row = db.execute("SELECT value FROM bot_metadata WHERE key='telegram_offset'").fetchone()
    return int(row[0]) if row else 0


def set_offset(db: sqlite3.Connection, offset: int) -> None:
    db.execute("""INSERT INTO bot_metadata(key,value) VALUES('telegram_offset',?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(offset),))
    db.commit()
