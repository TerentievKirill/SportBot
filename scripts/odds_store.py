"""Append-only sportsbook odds snapshots for SportBot's canonical catalog.

Keep the entire source event, even for unsupported/unrecognized market shapes.
External odds IDs are *not* silently merged with canonical match IDs.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS odds_events (
    provider TEXT NOT NULL,
    sport TEXT NOT NULL,
    external_id TEXT NOT NULL,
    match_id INTEGER REFERENCES canonical_matches(id),
    league_name TEXT,
    kickoff_utc TEXT,
    home_name TEXT,
    away_name TEXT,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(provider,sport,external_id)
);
CREATE INDEX IF NOT EXISTS idx_odds_events_match ON odds_events(match_id);
CREATE TABLE IF NOT EXISTS odds_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    sport TEXT NOT NULL,
    external_id TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    raw_event TEXT NOT NULL,
    FOREIGN KEY(provider,sport,external_id)
      REFERENCES odds_events(provider,sport,external_id)
);
CREATE INDEX IF NOT EXISTS idx_odds_snapshots_lookup
  ON odds_snapshots(provider,sport,external_id,fetched_at);
CREATE TABLE IF NOT EXISTS odds_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES odds_snapshots(id),
    bookmaker_id TEXT,
    bookmaker_name TEXT NOT NULL,
    market_id TEXT,
    market_name TEXT NOT NULL,
    outcome_name TEXT NOT NULL,
    line TEXT,
    price REAL NOT NULL,
    source_updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_odds_quotes_snapshot ON odds_quotes(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_odds_quotes_market
  ON odds_quotes(market_name,bookmaker_name,outcome_name);
"""


def init_odds(db: sqlite3.Connection) -> None:
    # CREATE IF NOT EXISTS allows upgrading an existing populated v2 catalog.
    db.executescript(SCHEMA)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decimal(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    if number <= 1 or number == float("inf") or number != number:
        return None
    return number


def _details(provider: str, event: dict) -> tuple[str, str | None, str | None, str | None, str | None]:
    if provider == "api-sports":
        fixture = event.get("fixture") or event.get("game") or {}
        league = event.get("league") or {}
        teams = event.get("teams") or {}
        home = teams.get("home") or {}
        away = teams.get("away") or {}
        return (str(fixture.get("id") or ""), fixture.get("date"),
                league.get("name"), home.get("name"), away.get("name"))
    if provider == "the-odds-api":
        return (str(event.get("id") or ""), event.get("commence_time"),
                event.get("sport_title"), event.get("home_team"), event.get("away_team"))
    if provider == "odds-api-io":
        home = event.get("home") or event.get("homeTeam")
        away = event.get("away") or event.get("awayTeam")
        league = event.get("league")
        if isinstance(home, dict):
            home = home.get("name")
        if isinstance(away, dict):
            away = away.get("name")
        if isinstance(league,dict):
            league = league.get("name")
        event_id = event.get("id") if event.get("id") is not None else event.get("eventId")
        return (str(event_id) if event_id is not None else "",
                event.get("date") or event.get("startTime") or event.get("commenceTime"),
                league, home, away)
    raise ValueError("Unknown odds provider: " + provider)


def _quotes(provider: str, event: dict):
    """Yield (book ID, book, market ID, market, outcome, line, price, updated)."""
    if provider == "api-sports":
        for bookmaker in event.get("bookmakers") or []:
            for bet in bookmaker.get("bets") or []:
                for selection in bet.get("values") or []:
                    price = _decimal(selection.get("odd"))
                    if price is not None:
                        yield (str(bookmaker.get("id") or ""),bookmaker.get("name") or "Unknown",
                               str(bet.get("id") or ""),bet.get("name") or "Unknown",
                               str(selection.get("value") or ""),None,price,
                               event.get("update"))
    elif provider == "the-odds-api":
        for bookmaker in event.get("bookmakers") or []:
            for market in bookmaker.get("markets") or []:
                for selection in market.get("outcomes") or []:
                    price = _decimal(selection.get("price"))
                    if price is not None:
                        participant = selection.get("description")
                        outcome = str(selection.get("name") or "")
                        if participant:
                            outcome = str(participant)+": "+outcome
                        yield (str(bookmaker.get("key") or ""),bookmaker.get("title") or "Unknown",
                               str(market.get("key") or ""),str(market.get("key") or ""),
                               outcome,
                               str(selection["point"]) if selection.get("point") is not None else None,
                               price,market.get("last_update"))
    else:
        books = event.get("bookmakers") or {}
        if not isinstance(books, dict):
            return
        for book_name, markets in books.items():
            for market in markets or []:
                for row in market.get("odds") or []:
                    line = row.get("hdp")
                    updated = market.get("updatedAt")
                    # Moneylines and lines use sides as JSON keys; some markets
                    # use a labelled selection with a single 'odds' value.
                    for outcome in ("home","draw","away","over","under","yes","no","1X","12","X2"):
                        price = _decimal(row.get(outcome))
                        if price is not None:
                            label = row.get("label")
                            yield (book_name,book_name,"",market.get("name") or "Unknown",
                                   (str(label)+": " if label else "")+outcome,
                                   str(line) if line is not None else None,price,updated)
                    price = _decimal(row.get("odds"))
                    if price is not None:
                        yield (book_name,book_name,"",market.get("name") or "Unknown",
                               str(row.get("label") or "selection"),
                               str(line) if line is not None else None,price,updated)


def save_event(db: sqlite3.Connection, provider: str, sport: str, event: dict,
               fetched_at: str | None = None) -> tuple[str, int, int]:
    """Save the *full* event and every recognized quote, preserving other fields in JSON."""
    external_id, kickoff, league, home, away = _details(provider,event)
    if not external_id:
        raise ValueError("Odds event is missing an ID")
    fetched_at = fetched_at or iso_now()
    match = db.execute("""
        SELECT match_id FROM match_external_ids WHERE provider=? AND sport=? AND external_id=?
    """, (provider,sport,external_id)).fetchone()
    match_id = match[0] if match else None
    db.execute("""
        INSERT INTO odds_events(provider,sport,external_id,match_id,league_name,
                                kickoff_utc,home_name,away_name,last_seen_at)
        VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(provider,sport,external_id) DO UPDATE SET
          match_id=COALESCE(odds_events.match_id,excluded.match_id),
          league_name=COALESCE(excluded.league_name,odds_events.league_name),
          kickoff_utc=COALESCE(excluded.kickoff_utc,odds_events.kickoff_utc),
          home_name=COALESCE(excluded.home_name,odds_events.home_name),
          away_name=COALESCE(excluded.away_name,odds_events.away_name),
          last_seen_at=excluded.last_seen_at
    """, (provider,sport,external_id,match_id,str(league) if league is not None else None,
          kickoff,home,away,fetched_at))
    result = db.execute("""
        INSERT INTO odds_snapshots(provider,sport,external_id,fetched_at,raw_event)
        VALUES(?,?,?,?,?)
    """,(provider,sport,external_id,fetched_at,json.dumps(event,ensure_ascii=False)))
    quotes = list(_quotes(provider,event))
    db.executemany("""
        INSERT INTO odds_quotes(snapshot_id,bookmaker_id,bookmaker_name,
                                market_id,market_name,outcome_name,line,price,source_updated_at)
        VALUES(?,?,?,?,?,?,?,?,?)
    """,((result.lastrowid,*quote) for quote in quotes))
    return external_id,int(result.lastrowid),len(quotes)


def link_verified_event(db: sqlite3.Connection, provider: str, sport: str,
                        external_id: str, match_id: int) -> None:
    match = db.execute("SELECT sport FROM canonical_matches WHERE id=?",(match_id,)).fetchone()
    if not match or match[0] != sport:
        raise ValueError("Canonical match not found or wrong sport")
    event = db.execute("""
        SELECT match_id FROM odds_events WHERE provider=? AND sport=? AND external_id=?
    """,(provider,sport,external_id)).fetchone()
    if not event:
        raise ValueError("Odds event not in database")
    if event[0] is not None and int(event[0]) != match_id:
        raise ValueError("Odds event already linked to a different match")
    mapping = db.execute("""
        SELECT match_id FROM match_external_ids
        WHERE provider=? AND sport=? AND external_id=?
    """,(provider,sport,external_id)).fetchone()
    if mapping and mapping[0] != match_id:
        raise ValueError("Provider event ID already mapped to a different match")
    db.execute("""
        INSERT OR IGNORE INTO match_external_ids(match_id,provider,sport,external_id)
        VALUES(?,?,?,?)
    """,(match_id,provider,sport,external_id))
    db.execute("""
        UPDATE odds_events SET match_id=? WHERE provider=? AND sport=? AND external_id=?
    """,(match_id,provider,sport,external_id))
