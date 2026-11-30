#!/usr/bin/env python3
"""Offline cards from canonical SportBot v2 tables. No sports API calls."""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from catalog_db import related_news_for_fixture

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"
ALIASES={"челси":"Chelsea","ливерпуль":"Liverpool","арсенал":"Arsenal",
         "барселона":"Barcelona","реал":"Real Madrid"}


def open_db(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError("Database not found: "+str(path))
    db=sqlite3.connect("file:"+str(path.resolve()).replace("\\","/")+"?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    return db


def search(db: sqlite3.Connection, team: str, sport: str | None,
           limit: int) -> list[dict]:
    text=ALIASES.get(team.casefold(),team)
    sql="""SELECT m.id,m.sport,m.kickoff_utc,m.status,c.name AS competition,
            MAX(CASE WHEN p.position=1 THEN COALESCE(t.name,pl.name) END) AS home,
            MAX(CASE WHEN p.position=2 THEN COALESCE(t.name,pl.name) END) AS away,
            GROUP_CONCAT(DISTINCT x.provider || ':' || x.external_id) AS external_ids
            FROM canonical_matches m
            LEFT JOIN match_external_ids x ON x.match_id=m.id
            LEFT JOIN competitions c ON c.id=m.competition_id
            LEFT JOIN match_participants p ON p.match_id=m.id
            LEFT JOIN teams t ON t.id=p.team_id
            LEFT JOIN players pl ON pl.id=p.player_id
            WHERE 1=1"""
    params=[]
    if sport:
        sql+=" AND m.sport=?";params.append(sport)
    sql+=" GROUP BY m.id HAVING lower(home) LIKE lower(?) OR lower(away) LIKE lower(?)"
    params.extend(["%"+text+"%"]*2)
    sql+=" ORDER BY m.kickoff_utc DESC LIMIT ?"
    params.append(max(1,limit))
    return [dict(r) for r in db.execute(sql,params)]


def build_card(db: sqlite3.Connection, provider: str, sport: str,
               fixture_id: str) -> dict:
    if provider == "canonical":
        mapping=db.execute("""
            SELECT provider,external_id FROM match_external_ids
            WHERE match_id=? AND sport=? ORDER BY provider LIMIT 1
        """,(str(fixture_id),sport)).fetchone()
        if not mapping:
            raise ValueError("Canonical match not found: "+str(fixture_id))
        provider,fixture_id=mapping["provider"],mapping["external_id"]
    row=db.execute("""
        SELECT m.id,m.sport,m.kickoff_utc,m.status,c.name AS competition,
            MAX(CASE WHEN p.position=1 THEN COALESCE(t.name,pl.name) END) AS home,
            MAX(CASE WHEN p.position=2 THEN COALESCE(t.name,pl.name) END) AS away
        FROM match_external_ids x
        JOIN canonical_matches m ON m.id=x.match_id
        LEFT JOIN competitions c ON c.id=m.competition_id
        LEFT JOIN match_participants p ON p.match_id=m.id
        LEFT JOIN teams t ON t.id=p.team_id
        LEFT JOIN players pl ON pl.id=p.player_id
        WHERE x.provider=? AND x.sport=? AND x.external_id=? GROUP BY m.id
    """,(provider,sport,str(fixture_id))).fetchone()
    if not row:
        raise ValueError("No such fixture in the catalog; sync its schedule first")
    result=dict(row)
    result["external_ids"]=[dict(x) for x in db.execute(
        "SELECT provider,external_id FROM match_external_ids WHERE match_id=?",
        (row["id"],))]
    result["participants"]=[dict(x) for x in db.execute("""
        SELECT p.position,p.role,p.team_id,p.player_id,
            COALESCE(t.name,pl.name) AS name
        FROM match_participants p
        LEFT JOIN teams t ON t.id=p.team_id
        LEFT JOIN players pl ON pl.id=p.player_id
        WHERE p.match_id=? ORDER BY p.position
    """,(row["id"],))]
    result["data_snapshots"]=[dict(x) for x in db.execute("""
        SELECT provider,category,MAX(fetched_at) AS last_fetched_at,COUNT(*) AS snapshots
        FROM match_snapshots WHERE match_id=? GROUP BY provider,category
    """,(row["id"],))]
    result["news"]=related_news_for_fixture(db,provider,sport,fixture_id)
    result["quality_notes"]=[
        "Article links are mentions, not verified injury facts.",
        "Match statistics and odds are only present if fetched separately.",
        "Different providers' match IDs are kept distinct until verified.",
    ]
    return result


def main() -> int:
    p=argparse.ArgumentParser(description="Offline v2 match search and card")
    p.add_argument("--db",default=str(DB))
    sub=p.add_subparsers(dest="action",required=True)
    search_cmd=sub.add_parser("search")
    search_cmd.add_argument("--team",required=True)
    search_cmd.add_argument("--sport")
    search_cmd.add_argument("--limit",type=int,default=30)
    card_cmd=sub.add_parser("card")
    card_cmd.add_argument("--source",choices=["canonical","sportapi","sportsapi_app","api-sports","sportsevents24"],
                          default="sportapi")
    card_cmd.add_argument("--sport",required=True)
    card_cmd.add_argument("--id",required=True)
    card_cmd.add_argument("--output-dir",default=str(ROOT/"outputs"/"cards"))
    args=p.parse_args()
    try:
        db=open_db(Path(args.db))
        if args.action=="search":
            result=search(db,args.team,args.sport,args.limit)
        else:
            result=build_card(db,args.source,args.sport,args.id)
            out=Path(args.output_dir)/(
                args.source+"_"+args.sport+"_"+str(args.id)+".json")
            out.parent.mkdir(parents=True,exist_ok=True)
            out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
            print("Card saved: "+str(out))
        print(json.dumps(result,ensure_ascii=False,indent=2))
        db.close()
        return 0
    except (ValueError,sqlite3.Error,OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
