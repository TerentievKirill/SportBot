#!/usr/bin/env python3
"""Inspect/backfill canonical sports catalog without spending API requests.

Commands:
  python scripts/catalog.py backfill
  python scripts/catalog.py stats
  python scripts/catalog.py teams --name Chelsea
  python scripts/catalog.py match --provider sportapi --sport football --id 18862626
  python scripts/catalog.py merge-teams --keep 1 --remove 12 --yes
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from catalog_db import (
    init_catalog, import_fixture, link_article_mentions, merge_teams,
    resolve_competition,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "sportbot.sqlite3"


def db_open(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError("SQLite does not exist: " + str(path))
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    init_catalog(db)
    return db


def has_table(db: sqlite3.Connection, table: str) -> bool:
    return bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone())


def backfill(db: sqlite3.Connection) -> dict:
    """Read previous collector data; never call a sports API."""
    totals = {"api_sports_matches": 0, "external_matches": 0,
              "external_tournaments": 0, "news_articles": 0}
    if has_table(db, "matches"):
        for row in db.execute("""
            SELECT sport,id,date_utc,status,league_id,league_name,season,
                   home_id,home_name,away_id,away_name FROM matches
        """):
            import_fixture(
                db, provider="api-sports", sport=row["sport"],
                fixture_id=row["id"], kickoff=row["date_utc"], status=row["status"],
                league_id=row["league_id"], league_name=row["league_name"],
                home_id=row["home_id"], home_name=row["home_name"],
                away_id=row["away_id"], away_name=row["away_name"],
                season=row["season"])
            totals["api_sports_matches"] += 1
    if has_table(db, "external_matches"):
        for row in db.execute("""
            SELECT source,sport,source_id,date_utc,status,league_source_id,
                   league_name,home_source_id,home_name,
                   away_source_id,away_name FROM external_matches
        """):
            import_fixture(
                db, provider=row["source"], sport=row["sport"],
                fixture_id=row["source_id"], kickoff=row["date_utc"],
                status=row["status"], league_id=row["league_source_id"],
                league_name=row["league_name"],
                home_id=row["home_source_id"], home_name=row["home_name"],
                away_id=row["away_source_id"], away_name=row["away_name"])
            totals["external_matches"] += 1
    if has_table(db, "external_tournaments"):
        for row in db.execute("""
            SELECT source,sport,source_id,name,country FROM external_tournaments
        """):
            resolve_competition(
                db,row["sport"],row["source"],row["source_id"],row["name"],
                country=row["country"])
            totals["external_tournaments"] += 1
    if has_table(db, "news_articles") and has_table(db, "news_article_sources"):
        for row in db.execute("""
            SELECT a.id,a.title,a.description,s.sport,s.team
            FROM news_articles a
            JOIN news_article_sources x ON x.article_id=a.id
            JOIN news_sources s ON s.id=x.source_id
        """):
            link_article_mentions(db,row["id"],row["title"],row["description"],
                                  row["sport"],row["team"])
            totals["news_articles"] += 1
    db.commit()
    return totals


def stats(db: sqlite3.Connection) -> dict:
    tables = [
        "sports","teams","players","competitions","seasons",
        "team_external_ids","player_external_ids","competition_external_ids",
        "canonical_matches","match_external_ids","match_participants",
        "news_article_teams",
    ]
    return {name: db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
            for name in tables}


def main() -> int:
    parser = argparse.ArgumentParser(description="SportBot canonical IDs and relationships")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("backfill", help="Import existing SQLite into canonical catalog offline")
    actions.add_parser("stats")
    teams = actions.add_parser("teams")
    teams.add_argument("--name", default="")
    teams.add_argument("--sport", default="")
    teams.add_argument("--limit", type=int, default=100)
    event = actions.add_parser("match")
    event.add_argument("--provider", required=True)
    event.add_argument("--sport", required=True)
    event.add_argument("--id", required=True)
    merge = actions.add_parser("merge-teams")
    merge.add_argument("--keep", type=int, required=True)
    merge.add_argument("--remove", type=int, required=True)
    merge.add_argument("--yes", action="store_true",
                       help="Confirm two catalog IDs really represent one team")
    args = parser.parse_args()
    try:
        db = db_open(Path(args.db))
        if args.action == "backfill":
            print(json.dumps(backfill(db),ensure_ascii=False,indent=2))
            print("Catalog:")
            print(json.dumps(stats(db),ensure_ascii=False,indent=2))
        elif args.action == "stats":
            print(json.dumps(stats(db),ensure_ascii=False,indent=2))
        elif args.action == "teams":
            clause = "WHERE 1=1"
            params: list = []
            if args.name:
                clause += " AND lower(t.name) LIKE lower(?)"
                params.append("%" + args.name + "%")
            if args.sport:
                clause += " AND t.sport=?"
                params.append(args.sport)
            params.append(max(1,args.limit))
            rows = db.execute("""
                SELECT t.id,t.name,t.sport,t.gender,t.country,
                    GROUP_CONCAT(x.provider || ':' || x.external_id, ', ') AS external_ids
                FROM teams t
                LEFT JOIN team_external_ids x ON x.team_id=t.id
                """ + clause + """
                GROUP BY t.id ORDER BY t.name,t.id LIMIT ?
            """,params).fetchall()
            print(json.dumps([dict(r) for r in rows],ensure_ascii=False,indent=2))
        elif args.action == "match":
            found = db.execute("""
                SELECT m.id,m.sport,m.kickoff_utc,m.status,
                       c.name AS competition,
                       MAX(CASE WHEN p.position=1 THEN t.name END) AS home,
                       MAX(CASE WHEN p.position=2 THEN t.name END) AS away,
                       MAX(CASE WHEN p.position=1 THEN t.id END) AS home_id,
                       MAX(CASE WHEN p.position=2 THEN t.id END) AS away_id
                FROM match_external_ids x
                JOIN canonical_matches m ON m.id=x.match_id
                LEFT JOIN competitions c ON c.id=m.competition_id
                LEFT JOIN match_participants p ON p.match_id=m.id
                LEFT JOIN teams t ON t.id=p.team_id
                WHERE x.provider=? AND x.sport=? AND x.external_id=?
                GROUP BY m.id
            """,(args.provider,args.sport,args.id)).fetchone()
            print(json.dumps(dict(found) if found else None,ensure_ascii=False,indent=2))
        elif args.action == "merge-teams":
            if not args.yes:
                raise ValueError("Pass --yes after verifying both team IDs with 'teams'")
            merge_teams(db,args.keep,args.remove)
            db.commit()
            print("Merged team " + str(args.remove) + " into " + str(args.keep))
        db.close()
        return 0
    except (ValueError,sqlite3.Error,OSError) as exc:
        print("ERROR: " + str(exc),file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
