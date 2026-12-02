import sqlite3

from config import BOOKMAKER, COMPETITION, COUNTRY, SPORT

SCHEMA = """
CREATE TABLE IF NOT EXISTS competitions (
    id INTEGER PRIMARY KEY, sport TEXT NOT NULL, country TEXT NOT NULL,
    name TEXT NOT NULL, UNIQUE(sport, country, name)
);
CREATE TABLE IF NOT EXISTS teams (
    id INTEGER PRIMARY KEY, sport TEXT NOT NULL, name TEXT NOT NULL, UNIQUE(sport, name)
);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY, competition_id INTEGER NOT NULL REFERENCES competitions,
    home_id INTEGER NOT NULL REFERENCES teams, away_id INTEGER NOT NULL REFERENCES teams,
    kickoff TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    UNIQUE(competition_id, home_id, away_id, kickoff)
);
CREATE TABLE IF NOT EXISTS bookmakers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS bookmaker_events (
    id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL REFERENCES matches,
    bookmaker_id INTEGER NOT NULL REFERENCES bookmakers, external_id TEXT, url TEXT,
    home TEXT NOT NULL, away TEXT NOT NULL, kickoff_raw TEXT NOT NULL, timezone TEXT,
    last_seen TEXT NOT NULL, UNIQUE(bookmaker_id, external_id), UNIQUE(bookmaker_id, url)
);
CREATE TABLE IF NOT EXISTS kickoff_changes (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES bookmaker_events,
    old_kickoff TEXT, new_kickoff TEXT, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS odds_snapshots (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES bookmaker_events,
    observed_at TEXT NOT NULL, source_url TEXT, market_count INTEGER NOT NULL,
    odds_count INTEGER NOT NULL, run_id TEXT NOT NULL, UNIQUE(run_id, event_id)
);
CREATE TABLE IF NOT EXISTS odds (
    id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES odds_snapshots,
    market_group TEXT, market TEXT NOT NULL, outcome TEXT NOT NULL,
    price TEXT, line TEXT, period TEXT
);
"""


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def save(db, record, run_id):
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO bookmakers(name) VALUES (?)", (BOOKMAKER,))
        bookmaker, = db.execute("SELECT id FROM bookmakers WHERE name=?", (BOOKMAKER,)).fetchone()
        external_id, url = record.get("external_id"), record.get("url")
        matches = db.execute(
            """SELECT e.*, m.kickoff FROM bookmaker_events e JOIN matches m ON e.match_id=m.id
               WHERE bookmaker_id=? AND (external_id=? OR url=?)""",
            (bookmaker, external_id, url),
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("Идентификатор и URL указывают на разные события")
        event = matches[0] if matches else None
        kickoff, observed = record.get("kickoff"), record["observed_at"]
        home, away = record["home"], record["away"]
        if event:
            if (event["home"], event["away"]) != (home, away):
                raise ValueError("У известного события изменились участники")
            if external_id and event["external_id"] and external_id != event["external_id"]:
                raise ValueError("URL связан с другим внешним идентификатором")
            event_id, match_id = event["id"], event["match_id"]
            if observed >= event["last_seen"]:
                kickoff = kickoff if kickoff is not None else event["kickoff"]
                if kickoff != event["kickoff"]:
                    db.execute(
                        """INSERT INTO kickoff_changes(event_id,old_kickoff,new_kickoff,observed_at)
                           VALUES (?,?,?,?)""", (event_id, event["kickoff"], kickoff, observed),
                    )
                db.execute(
                    "UPDATE matches SET kickoff=?, last_seen=max(last_seen,?) WHERE id=?",
                    (kickoff, observed, match_id),
                )
                db.execute(
                    """UPDATE bookmaker_events SET external_id=coalesce(?,external_id),
                       url=coalesce(?,url), kickoff_raw=?, timezone=?, last_seen=? WHERE id=?""",
                    (external_id, url, record["kickoff_raw"], record.get("timezone"), observed, event_id),
                )
            db.execute("UPDATE matches SET first_seen=min(first_seen,?) WHERE id=?", (observed, match_id))
        else:
            db.execute("INSERT OR IGNORE INTO competitions(sport,country,name) VALUES (?,?,?)",
                       (SPORT, COUNTRY, COMPETITION))
            competition, = db.execute(
                "SELECT id FROM competitions WHERE sport=? AND country=? AND name=?",
                (SPORT, COUNTRY, COMPETITION),
            ).fetchone()
            teams = []
            for name in (home, away):
                db.execute("INSERT OR IGNORE INTO teams(sport,name) VALUES (?,?)", (SPORT, name))
                team, = db.execute("SELECT id FROM teams WHERE sport=? AND name=?", (SPORT, name)).fetchone()
                teams.append(team)
            match_key = (competition, *teams, kickoff)
            existing = db.execute(
                """SELECT id FROM matches WHERE competition_id=? AND home_id=? AND away_id=?
                   AND kickoff IS ?""", match_key,
            ).fetchall() if kickoff is not None else []
            if existing:
                match_id = existing[0]["id"]
                linked = db.execute(
                    "SELECT 1 FROM bookmaker_events WHERE match_id=? AND bookmaker_id=?",
                    (match_id, bookmaker),
                ).fetchone()
                if linked:
                    raise ValueError("Дата и команды совпадают с событием с другим URL или ID")
                raise ValueError("Для связывания событий разных букмекеров нужна ручная проверка")
            match_id = db.execute(
                """INSERT INTO matches(competition_id,home_id,away_id,kickoff,first_seen,last_seen)
                   VALUES (?,?,?,?,?,?)""", (*match_key, observed, observed),
            ).lastrowid
            event_id = db.execute(
                """INSERT INTO bookmaker_events(match_id,bookmaker_id,external_id,url,home,away,
                   kickoff_raw,timezone,last_seen) VALUES (?,?,?,?,?,?,?,?,?)""",
                (match_id, bookmaker, external_id, url, home, away, record["kickoff_raw"],
                 record.get("timezone"), observed),
            ).lastrowid
        if "odds" in record:
            rows = record["odds"]
            markets = {(row.get("market_group"), row["market"], row.get("period")) for row in rows}
            snapshot = db.execute(
                """INSERT INTO odds_snapshots(event_id,observed_at,source_url,market_count,odds_count,run_id)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(run_id,event_id) DO NOTHING""",
                (event_id, observed, url or (event["url"] if event else None),
                 len(markets), sum(row.get("price") is not None for row in rows), run_id),
            )
            if snapshot.rowcount:
                db.executemany(
                    """INSERT INTO odds(snapshot_id,market_group,market,outcome,price,line,period)
                       VALUES (?,?,?,?,?,?,?)""",
                    ((snapshot.lastrowid, row.get("market_group"), row["market"], row["outcome"],
                      row.get("price"), row.get("line"), row.get("period")) for row in rows),
                )
        return event_id
