#!/usr/bin/env python3
"""SportBot canonical SQLite catalog.

Provider IDs are external references. A guessed name match never silently
joins two providers' teams. Use explicit linking when equivalence is verified.
Fresh schema: no previous collector tables are needed.
"""
from __future__ import annotations
import json
import re
import sqlite3
from datetime import datetime, timezone


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name.casefold().replace("ё", "е")).strip()


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sports (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
INSERT OR IGNORE INTO sports VALUES
 ('football','Football'),('hockey','Hockey'),('basketball','Basketball'),
 ('volleyball','Volleyball'),('tennis','Tennis');

CREATE TABLE IF NOT EXISTS teams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL REFERENCES sports(id),
    name TEXT NOT NULL,
    country TEXT,
    gender TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_teams_lookup ON teams(sport,name,gender,country);

CREATE TABLE IF NOT EXISTS players (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL REFERENCES sports(id),
    name TEXT NOT NULL,
    country TEXT,
    gender TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS team_rosters (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    player_id INTEGER NOT NULL REFERENCES players(id),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    provider TEXT,
    PRIMARY KEY(team_id,player_id,valid_from)
);
CREATE TABLE IF NOT EXISTS competitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL REFERENCES sports(id),
    name TEXT NOT NULL,
    country TEXT,
    gender TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS target_scope_competitions (
    scope_key TEXT PRIMARY KEY,
    competition_id INTEGER NOT NULL UNIQUE REFERENCES competitions(id)
);
CREATE TABLE IF NOT EXISTS seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL REFERENCES competitions(id),
    label TEXT NOT NULL,
    UNIQUE(competition_id,label)
);
CREATE TABLE IF NOT EXISTS team_external_ids (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    provider TEXT NOT NULL,
    sport TEXT NOT NULL REFERENCES sports(id),
    external_id TEXT NOT NULL,
    UNIQUE(provider,sport,external_id)
);
CREATE INDEX IF NOT EXISTS idx_team_external_id_team ON team_external_ids(team_id);
CREATE TABLE IF NOT EXISTS player_external_ids (
    player_id INTEGER NOT NULL REFERENCES players(id),
    provider TEXT NOT NULL,
    sport TEXT NOT NULL REFERENCES sports(id),
    external_id TEXT NOT NULL,
    UNIQUE(provider,sport,external_id)
);
CREATE TABLE IF NOT EXISTS competition_external_ids (
    competition_id INTEGER NOT NULL REFERENCES competitions(id),
    provider TEXT NOT NULL,
    sport TEXT NOT NULL REFERENCES sports(id),
    external_id TEXT NOT NULL,
    UNIQUE(provider,sport,external_id)
);
CREATE TABLE IF NOT EXISTS canonical_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL REFERENCES sports(id),
    competition_id INTEGER REFERENCES competitions(id),
    season_id INTEGER REFERENCES seasons(id),
    kickoff_utc TEXT,
    status TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_canonical_matches_kickoff
  ON canonical_matches(sport,kickoff_utc);
CREATE TABLE IF NOT EXISTS match_external_ids (
    match_id INTEGER NOT NULL REFERENCES canonical_matches(id),
    provider TEXT NOT NULL,
    sport TEXT NOT NULL REFERENCES sports(id),
    external_id TEXT NOT NULL,
    UNIQUE(provider,sport,external_id)
);
CREATE TABLE IF NOT EXISTS match_participants (
    match_id INTEGER NOT NULL REFERENCES canonical_matches(id),
    position INTEGER NOT NULL CHECK(position IN (1,2)),
    role TEXT NOT NULL CHECK(role IN ('home','away','player1','player2')),
    team_id INTEGER REFERENCES teams(id),
    player_id INTEGER REFERENCES players(id),
    PRIMARY KEY(match_id,position),
    CHECK ((team_id IS NOT NULL AND player_id IS NULL)
        OR (team_id IS NULL AND player_id IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS provider_payloads (
    provider TEXT NOT NULL,
    sport TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT,
    payload TEXT NOT NULL,
    PRIMARY KEY(provider,sport,endpoint,cache_key)
);
CREATE TABLE IF NOT EXISTS match_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL REFERENCES canonical_matches(id),
    provider TEXT NOT NULL,
    category TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_match_snapshots ON match_snapshots(match_id,category,fetched_at);
CREATE TABLE IF NOT EXISTS news_sources(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    feed_url TEXT NOT NULL UNIQUE,
    sport TEXT NOT NULL,
    team TEXT,
    allowed_domains TEXT NOT NULL,
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS news_articles(
    id INTEGER PRIMARY KEY,
    canonical_url TEXT NOT NULL UNIQUE,
    original_url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    published_at TEXT,
    publication_date_source TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    downloaded_at TEXT,
    resolved_url TEXT,
    article_title TEXT,
    article_text TEXT,
    content_length INTEGER NOT NULL DEFAULT 0,
    download_status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS news_article_sources(
    article_id INTEGER NOT NULL REFERENCES news_articles(id),
    source_id INTEGER NOT NULL REFERENCES news_sources(id),
    PRIMARY KEY(article_id,source_id)
);
CREATE INDEX IF NOT EXISTS idx_news_articles_published ON news_articles(published_at);
CREATE INDEX IF NOT EXISTS idx_news_articles_status ON news_articles(download_status);
CREATE TABLE IF NOT EXISTS news_article_teams (
    article_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL REFERENCES teams(id),
    link_basis TEXT NOT NULL CHECK(link_basis IN ('source_feed','name_mention','verified')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(article_id,team_id,link_basis)
);
CREATE TABLE IF NOT EXISTS news_ai_screenings (
    article_id INTEGER NOT NULL REFERENCES news_articles(id),
    team TEXT NOT NULL,
    model TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('selected','uncertain','rejected')),
    category TEXT,
    reason_ru TEXT,
    title_ru TEXT,
    event_id INTEGER,
    prompt_version TEXT NOT NULL,
    screened_at TEXT NOT NULL,
    PRIMARY KEY(article_id,team,model)
);
CREATE INDEX IF NOT EXISTS idx_news_ai_screenings_lookup
    ON news_ai_screenings(team,decision,model);
"""


def init_catalog(db: sqlite3.Connection) -> None:
    # Avoid executescript (implicit commit) on every fixture import.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_payloads'").fetchone():
        return
    db.executescript(SCHEMA)


def ensure_news_ai_screenings(db: sqlite3.Connection) -> None:
    """Add the new news-screening table to an already populated v2 catalog."""
    db.execute("""CREATE TABLE IF NOT EXISTS news_ai_screenings (
        article_id INTEGER NOT NULL REFERENCES news_articles(id),
        team TEXT NOT NULL,
        model TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('selected','uncertain','rejected')),
        category TEXT,
        reason_ru TEXT,
        title_ru TEXT,
        event_id INTEGER,
        prompt_version TEXT NOT NULL,
        screened_at TEXT NOT NULL,
        PRIMARY KEY(article_id,team,model)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_news_ai_screenings_lookup
                  ON news_ai_screenings(team,decision,model)""")
    # Existing VPS catalogs already have this table: migrate in place, never reset it.
    columns = {row[1] for row in db.execute("PRAGMA table_info(news_ai_screenings)")}
    if "title_ru" not in columns:
        db.execute("ALTER TABLE news_ai_screenings ADD COLUMN title_ru TEXT")
    if "event_id" not in columns:
        db.execute("ALTER TABLE news_ai_screenings ADD COLUMN event_id INTEGER")


def _resolve(db: sqlite3.Connection, table: str, mapping: str, foreign_col: str,
             sport: str, provider: str, external_id: str | int | None,
             name: str | None, gender: str = "unknown",
             country: str | None = None) -> int | None:
    if external_id is None or not str(external_id).strip():
        return None
    external_id = str(external_id).strip()
    if not provider or not sport:
        raise ValueError("Provider and sport are required")
    found = db.execute(
        f"SELECT {foreign_col} FROM {mapping} "
        "WHERE provider=? AND sport=? AND external_id=?",
        (provider,sport,external_id)).fetchone()
    if found:
        entity_id = int(found[0])
        if name and name.strip():
            old = db.execute(f"SELECT name FROM {table} WHERE id=?", (entity_id,)).fetchone()
            if old and not old[0]:
                db.execute(f"UPDATE {table} SET name=? WHERE id=?", (name.strip(),entity_id))
        return entity_id
    safe_name = (name or "").strip() or f"Unknown {provider} {external_id}"
    # No implicit cross-provider merge. Identical names can denote reserve,
    # men's, women's or independent teams, and API coverage can be incorrect.
    result = db.execute(
        f"INSERT INTO {table}(sport,name,country,gender,created_at) VALUES(?,?,?,?,?)",
        (sport,safe_name,country,gender,utcnow()))
    entity_id = result.lastrowid
    db.execute(
        f"INSERT INTO {mapping}({foreign_col},provider,sport,external_id) VALUES(?,?,?,?)",
        (entity_id,provider,sport,external_id))
    return int(entity_id)


def resolve_team(db: sqlite3.Connection, sport: str, provider: str,
                 external_id: str | int | None, name: str | None,
                 gender: str = "unknown", country: str | None = None) -> int | None:
    return _resolve(db,"teams","team_external_ids","team_id",sport,provider,
                    external_id,name,gender,country)


def resolve_player(db: sqlite3.Connection, sport: str, provider: str,
                   external_id: str | int | None, name: str | None,
                   gender: str = "unknown", country: str | None = None) -> int | None:
    return _resolve(db,"players","player_external_ids","player_id",sport,provider,
                    external_id,name,gender,country)


def resolve_competition(db: sqlite3.Connection, sport: str, provider: str,
                        external_id: str | int | None, name: str | None,
                        gender: str = "unknown", country: str | None = None) -> int | None:
    return _resolve(db,"competitions","competition_external_ids","competition_id",
                    sport,provider,external_id,name,gender,country)


def upsert_match(db: sqlite3.Connection, *, provider: str, sport: str,
                 external_id: str | int, kickoff: str | None,
                 status: str | None, competition_id: int | None,
                 home_team_id: int | None, away_team_id: int | None,
                 season: str | None = None,
                 home_player_id: int | None = None,
                 away_player_id: int | None = None) -> int:
    external_id = str(external_id)
    row = db.execute(
        "SELECT match_id FROM match_external_ids "
        "WHERE provider=? AND sport=? AND external_id=?",
        (provider,sport,external_id)).fetchone()
    season_id = None
    if competition_id and season:
        db.execute(
            "INSERT OR IGNORE INTO seasons(competition_id,label) VALUES(?,?)",
            (competition_id,str(season)))
        season_id = db.execute(
            "SELECT id FROM seasons WHERE competition_id=? AND label=?",
            (competition_id,str(season))).fetchone()[0]
    if row:
        match_id = int(row[0])
        db.execute("""
            UPDATE canonical_matches
            SET kickoff_utc=?,status=?,competition_id=?,season_id=?,updated_at=?
            WHERE id=?
        """,(kickoff,status,competition_id,season_id,utcnow(),match_id))
    else:
        result = db.execute("""
            INSERT INTO canonical_matches(sport,competition_id,season_id,
                                          kickoff_utc,status,updated_at)
            VALUES(?,?,?,?,?,?)
        """,(sport,competition_id,season_id,kickoff,status,utcnow()))
        match_id = int(result.lastrowid)
        db.execute("""
            INSERT INTO match_external_ids(match_id,provider,sport,external_id)
            VALUES(?,?,?,?)
        """,(match_id,provider,sport,external_id))
    participants = (
        ((1,"player1",None,home_player_id),(2,"player2",None,away_player_id))
        if sport == "tennis" else
        ((1,"home",home_team_id,None),(2,"away",away_team_id,None))
    )
    for position,role,team_id,player_id in participants:
        if team_id is None and player_id is None:
            db.execute("DELETE FROM match_participants WHERE match_id=? AND position=?",
                       (match_id,position))
        else:
            db.execute("""
                INSERT INTO match_participants(match_id,position,role,team_id,player_id)
                VALUES(?,?,?,?,?)
                ON CONFLICT(match_id,position) DO UPDATE SET
                  role=excluded.role,team_id=excluded.team_id,player_id=excluded.player_id
            """,(match_id,position,role,team_id,player_id))
    return match_id


def import_fixture(db: sqlite3.Connection, *, provider: str, sport: str,
                   fixture_id: str | int, kickoff: str | None,
                   status: str | None, league_id: str | int | None,
                   league_name: str | None, home_id: str | int | None,
                   home_name: str | None, away_id: str | int | None,
                   away_name: str | None, season: str | None = None) -> int:
    """One transaction can call this repeatedly before committing."""
    init_catalog(db)
    comp_id = resolve_competition(db,sport,provider,league_id,league_name)
    if sport == "tennis":
        home_team = away_team = None
        player1 = resolve_player(db,sport,provider,home_id,home_name)
        player2 = resolve_player(db,sport,provider,away_id,away_name)
    else:
        home_team = resolve_team(db,sport,provider,home_id,home_name)
        away_team = resolve_team(db,sport,provider,away_id,away_name)
        player1 = player2 = None
    return upsert_match(db,provider=provider,sport=sport,external_id=fixture_id,
                        kickoff=kickoff,status=status,competition_id=comp_id,
                        home_team_id=home_team,away_team_id=away_team,season=season,
                        home_player_id=player1,away_player_id=player2)


def merge_teams(db: sqlite3.Connection, keep_id: int, remove_id: int) -> None:
    """Explicit merge only, after user verifies matching entities."""
    if keep_id == remove_id:
        return
    rows = db.execute("SELECT id,sport FROM teams WHERE id IN (?,?)",
                      (keep_id,remove_id)).fetchall()
    if len(rows) != 2 or rows[0][1] != rows[1][1]:
        raise ValueError("Both teams must exist and belong to the same sport")
    # Preserve external IDs and match/news references. A team can have multiple
    # providers and multiple aliases within one provider.
    db.execute("UPDATE team_external_ids SET team_id=? WHERE team_id=?",
               (keep_id,remove_id))
    db.execute("UPDATE match_participants SET team_id=? WHERE team_id=?",
               (keep_id,remove_id))
    db.execute("""
        INSERT OR IGNORE INTO news_article_teams(article_id,team_id,link_basis,created_at)
        SELECT article_id,?,link_basis,created_at
        FROM news_article_teams WHERE team_id=?
    """,(keep_id,remove_id))
    db.execute("DELETE FROM news_article_teams WHERE team_id=?",(remove_id,))
    db.execute("""
        INSERT OR IGNORE INTO team_rosters(team_id,player_id,valid_from,valid_to,provider)
        SELECT ?,player_id,valid_from,valid_to,provider
        FROM team_rosters WHERE team_id=?
    """,(keep_id,remove_id))
    db.execute("DELETE FROM team_rosters WHERE team_id=?",(remove_id,))
    db.execute("DELETE FROM teams WHERE id=?",(remove_id,))



def merge_players(db: sqlite3.Connection, keep_id: int, remove_id: int) -> None:
    """Explicitly merge two verified identities of the same tennis competitor."""
    if keep_id == remove_id:
        return
    rows=db.execute(
        "SELECT id,sport FROM players WHERE id IN (?,?)",(keep_id,remove_id)
    ).fetchall()
    if len(rows)!=2 or rows[0]["sport"]!=rows[1]["sport"]:
        raise ValueError("Both players must exist and belong to the same sport")
    db.execute("UPDATE player_external_ids SET player_id=? WHERE player_id=?",
               (keep_id,remove_id))
    db.execute("UPDATE match_participants SET player_id=? WHERE player_id=?",
               (keep_id,remove_id))
    db.execute("""
        INSERT OR IGNORE INTO team_rosters
            (team_id,player_id,valid_from,valid_to,provider)
        SELECT team_id,?,valid_from,valid_to,provider
        FROM team_rosters WHERE player_id=?
    """,(keep_id,remove_id))
    db.execute("DELETE FROM team_rosters WHERE player_id=?",(remove_id,))
    db.execute("DELETE FROM players WHERE id=?",(remove_id,))


def merge_competitions(db: sqlite3.Connection, keep_id: int, remove_id: int) -> None:
    """Link a competition after an actual fixture proves cross-provider identity."""
    if keep_id == remove_id:
        return
    rows=db.execute(
        "SELECT id,sport FROM competitions WHERE id IN (?,?)",(keep_id,remove_id)
    ).fetchall()
    if len(rows)!=2 or rows[0]["sport"]!=rows[1]["sport"]:
        raise ValueError("Both competitions must exist and belong to the same sport")
    # A single competition can have the same season in multiple provider feeds.
    # Keep the original season row and repoint matches if labels collide.
    for season in db.execute(
        "SELECT id,label FROM seasons WHERE competition_id=?",(remove_id,)
    ).fetchall():
        existing=db.execute(
            "SELECT id FROM seasons WHERE competition_id=? AND label=?",
            (keep_id,season["label"])
        ).fetchone()
        if existing:
            db.execute("UPDATE canonical_matches SET season_id=? WHERE season_id=?",
                       (existing["id"],season["id"]))
            db.execute("DELETE FROM seasons WHERE id=?",(season["id"],))
        else:
            db.execute("UPDATE seasons SET competition_id=? WHERE id=?",
                       (keep_id,season["id"]))
    db.execute("UPDATE competition_external_ids SET competition_id=? WHERE competition_id=?",
               (keep_id,remove_id))
    db.execute("UPDATE canonical_matches SET competition_id=? WHERE competition_id=?",
               (keep_id,remove_id))
    db.execute("DELETE FROM competitions WHERE id=?",(remove_id,))



def link_article_mentions(db: sqlite3.Connection, article_id: int,
                          title: str | None, description: str | None,
                          sport: str, source_team: str | None = None) -> int:
    """Store technical mentions, never assert that an article is relevant."""
    text = " ".join((title or "", description or ""))
    # The headline/summary is less prone to unrelated sidebar mentions than
    # full HTML page text. Entire RSS feed still gets archived.
    candidates = db.execute(
        "SELECT id,name FROM teams WHERE sport=? AND length(name)>=4",
        (sport,)).fetchall()
    inserted = 0
    for team_id, name in candidates:
        exact_feed = bool(source_team and normalize(source_team) == normalize(name))
        matched = bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)",
                                 text, flags=re.IGNORECASE))
        if not exact_feed and not matched:
            continue
        basis = "source_feed" if exact_feed else "name_mention"
        before = db.total_changes
        db.execute("""
            INSERT OR IGNORE INTO news_article_teams
                (article_id,team_id,link_basis,created_at)
            VALUES(?,?,?,?)
        """,(article_id,team_id,basis,utcnow()))
        inserted += db.total_changes-before
    return inserted


def related_news_for_fixture(db: sqlite3.Connection, provider: str, sport: str,
                             external_id: str | int, limit: int = 15) -> dict | None:
    """Read canonical IDs and article mentions for a fixture; no inference."""
    table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='match_external_ids'"
    ).fetchone()
    if not table:
        return None
    row = db.execute("""
        SELECT m.id AS canonical_match_id,m.kickoff_utc,
            MAX(CASE WHEN p.position=1 THEN p.team_id END) AS home_team_id,
            MAX(CASE WHEN p.position=2 THEN p.team_id END) AS away_team_id
        FROM match_external_ids x
        JOIN canonical_matches m ON m.id=x.match_id
        LEFT JOIN match_participants p ON p.match_id=m.id
        WHERE x.provider=? AND x.sport=? AND x.external_id=?
        GROUP BY m.id
    """,(provider,sport,str(external_id))).fetchone()
    if not row:
        return None
    result = dict(row)
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_articles'"
    ).fetchone():
        ids = [x for x in (row["home_team_id"],row["away_team_id"]) if x is not None]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            sql = """
                SELECT a.id,a.title,a.published_at,a.canonical_url,
                    a.download_status,
                    GROUP_CONCAT(DISTINCT n.link_basis) AS link_bases,
                    GROUP_CONCAT(DISTINCT n.team_id) AS team_ids
                FROM news_article_teams n
                JOIN news_articles a ON a.id=n.article_id
                WHERE n.team_id IN (""" + placeholders + """)
                GROUP BY a.id
                ORDER BY COALESCE(a.published_at,a.first_seen_at) DESC
                LIMIT ?
            """
            result["article_mentions"] = []
            for record in db.execute(sql,[*ids,limit]):
                entry=dict(record)
                entry["link_bases"]=(entry["link_bases"] or "").split(",")
                entry["team_ids"]=[int(x) for x in (entry["team_ids"] or "").split(",") if x]
                result["article_mentions"].append(entry)
        else:
            result["article_mentions"] = []
    result["note"] = "Article mentions are unverified references, not injury facts."
    return result


def merge_matches(db: sqlite3.Connection, keep_id: int, remove_id: int) -> None:
    """Verified fixture equivalence across providers; preserve all evidence."""
    if keep_id == remove_id:
        return
    matches = db.execute(
        "SELECT id,sport,kickoff_utc FROM canonical_matches WHERE id IN (?,?)",
        (keep_id,remove_id)).fetchall()
    if len(matches) != 2 or matches[0]["sport"] != matches[1]["sport"]:
        raise ValueError("Both matches must exist in the same sport")
    if all(item["kickoff_utc"] for item in matches):
        from datetime import datetime
        try:
            first = datetime.fromisoformat(matches[0]["kickoff_utc"].replace("Z","+00:00"))
            second = datetime.fromisoformat(matches[1]["kickoff_utc"].replace("Z","+00:00"))
            if abs((first-second).total_seconds()) > 86400:
                raise ValueError("Kickoffs differ by over 24 hours; refusing merge")
        except ValueError as exc:
            if "refusing merge" in str(exc):
                raise
            # Unparseable provider timestamps do not establish equivalence.
            raise ValueError("Cannot verify kickoffs automatically") from exc
    # Position collisions must be checked by the human before --yes.
    for row in db.execute("SELECT * FROM match_participants WHERE match_id=?",
                          (remove_id,)).fetchall():
        existing = db.execute(
            "SELECT * FROM match_participants WHERE match_id=? AND position=?",
            (keep_id,row["position"])).fetchone()
        if existing is None:
            db.execute("""
                INSERT INTO match_participants(match_id,position,role,team_id,player_id)
                VALUES(?,?,?,?,?)
            """,(keep_id,row["position"],row["role"],row["team_id"],row["player_id"]))
    db.execute("UPDATE match_external_ids SET match_id=? WHERE match_id=?",
               (keep_id,remove_id))
    db.execute("UPDATE match_snapshots SET match_id=? WHERE match_id=?",
               (keep_id,remove_id))
    db.execute("DELETE FROM match_participants WHERE match_id=?",(remove_id,))
    db.execute("DELETE FROM canonical_matches WHERE id=?",(remove_id,))
