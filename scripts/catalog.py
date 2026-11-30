#!/usr/bin/env python3
"""Browse SportBot v2 catalog. No network and no legacy backfill."""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from catalog_db import init_catalog, merge_teams, merge_players, merge_matches, related_news_for_fixture

ROOT=Path(__file__).resolve().parent.parent
DEFAULT_DB=ROOT/"data"/"sportbot.sqlite3"


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    init_catalog(db)
    return db


def summary(db: sqlite3.Connection) -> dict:
    names=["sports","teams","players","competitions","seasons",
           "canonical_matches","match_external_ids","match_participants",
           "team_external_ids","player_external_ids","news_sources",
           "news_articles","news_article_teams","provider_payloads","match_snapshots"]
    return {x:db.execute("SELECT count(*) FROM "+x).fetchone()[0] for x in names}


def main() -> int:
    p=argparse.ArgumentParser(description="Inspect canonical SportBot SQLite")
    p.add_argument("--db",default=str(DEFAULT_DB))
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("init")
    sub.add_parser("stats")
    teams=sub.add_parser("teams")
    teams.add_argument("--name",default="")
    teams.add_argument("--sport",default="")
    teams.add_argument("--limit",type=int,default=50)
    players=sub.add_parser("players")
    players.add_argument("--name",default="")
    players.add_argument("--sport",default="tennis")
    players.add_argument("--limit",type=int,default=50)
    matches=sub.add_parser("matches")
    matches.add_argument("--team",default="")
    matches.add_argument("--sport",default="")
    matches.add_argument("--limit",type=int,default=30)
    mappings=sub.add_parser("mappings",help="Verified cross-provider entity ID mappings")
    mappings.add_argument("--sport",default="")
    mappings.add_argument("--provider",default="")
    mappings.add_argument("--limit",type=int,default=30)
    match=sub.add_parser("match")
    match.add_argument("--provider",required=True)
    match.add_argument("--sport",required=True)
    match.add_argument("--id",required=True)
    merge=sub.add_parser("merge-teams")
    merge.add_argument("--keep",type=int,required=True)
    merge.add_argument("--remove",type=int,required=True)
    merge.add_argument("--yes",action="store_true")
    mp=sub.add_parser("merge-players")
    mp.add_argument("--keep",type=int,required=True)
    mp.add_argument("--remove",type=int,required=True)
    mp.add_argument("--yes",action="store_true")
    mm=sub.add_parser("merge-matches")
    mm.add_argument("--keep",type=int,required=True)
    mm.add_argument("--remove",type=int,required=True)
    mm.add_argument("--yes",action="store_true")
    args=p.parse_args()
    try:
        db=connect(Path(args.db))
        if args.action=="init":
            print("Initialized schema: "+args.db)
        elif args.action=="stats":
            print(json.dumps(summary(db),ensure_ascii=False,indent=2))
        elif args.action=="teams":
            sql="""SELECT t.id,t.name,t.sport,t.gender,t.country,
                 GROUP_CONCAT(x.provider || ':' || x.external_id, ', ') AS external_ids
                 FROM teams t LEFT JOIN team_external_ids x ON x.team_id=t.id WHERE 1=1"""
            params=[]
            if args.sport:
                sql+=" AND t.sport=?";params.append(args.sport)
            if args.name:
                sql+=" AND lower(t.name) LIKE lower(?)";params.append("%"+args.name+"%")
            sql+=" GROUP BY t.id ORDER BY t.name,t.id LIMIT ?"
            params.append(max(1,args.limit))
            print(json.dumps([dict(r) for r in db.execute(sql,params)],
                             ensure_ascii=False,indent=2))
        elif args.action=="players":
            sql="""SELECT p.id,p.name,p.sport,p.gender,p.country,
                 GROUP_CONCAT(x.provider || ':' || x.external_id, ', ') AS external_ids
                 FROM players p LEFT JOIN player_external_ids x ON x.player_id=p.id
                 WHERE 1=1"""
            params=[]
            if args.sport:
                sql+=" AND p.sport=?";params.append(args.sport)
            if args.name:
                sql+=" AND lower(p.name) LIKE lower(?)";params.append("%"+args.name+"%")
            sql+=" GROUP BY p.id ORDER BY p.name,p.id LIMIT ?"
            params.append(max(1,args.limit))
            print(json.dumps([dict(r) for r in db.execute(sql,params)],
                             ensure_ascii=False,indent=2))
        elif args.action=="matches":
            sql="""SELECT m.id,m.sport,m.kickoff_utc,m.status,c.name AS competition,
                  MAX(CASE WHEN p.position=1 THEN COALESCE(t.name,pl.name) END) AS home,
                  MAX(CASE WHEN p.position=2 THEN COALESCE(t.name,pl.name) END) AS away
                  FROM canonical_matches m
                  LEFT JOIN competitions c ON c.id=m.competition_id
                  LEFT JOIN match_participants p ON p.match_id=m.id
                  LEFT JOIN teams t ON t.id=p.team_id
                  LEFT JOIN players pl ON pl.id=p.player_id WHERE 1=1"""
            params=[]
            if args.sport:
                sql+=" AND m.sport=?";params.append(args.sport)
            sql+=" GROUP BY m.id"
            if args.team:
                sql+=" HAVING lower(home) LIKE lower(?) OR lower(away) LIKE lower(?)"
                params.extend(["%"+args.team+"%"]*2)
            sql+=" ORDER BY m.kickoff_utc DESC LIMIT ?"
            params.append(max(1,args.limit))
            print(json.dumps([dict(r) for r in db.execute(sql,params)],
                             ensure_ascii=False,indent=2))
        elif args.action=="mappings":
            report={}
            kinds=(
                ("teams","teams","team_external_ids","team_id"),
                ("players","players","player_external_ids","player_id"),
                ("competitions","competitions","competition_external_ids","competition_id"),
                ("matches","canonical_matches","match_external_ids","match_id"),
            )
            for kind,table,external,foreign in kinds:
                sql=f"""SELECT e.id,e.sport,
                           {"e.name" if kind!='matches' else "e.kickoff_utc"} AS name,
                           GROUP_CONCAT(x.provider || ':' || x.external_id, ', ') AS external_ids
                           FROM {table} e JOIN {external} x ON x.{foreign}=e.id
                           WHERE 1=1"""
                params=[]
                if args.sport:
                    sql+=" AND e.sport=?";params.append(args.sport)
                sql+=" GROUP BY e.id HAVING COUNT(DISTINCT x.provider)>1"
                if args.provider:
                    sql+=" AND SUM(CASE WHEN x.provider=? THEN 1 ELSE 0 END)>0"
                    params.append(args.provider)
                sql+=" ORDER BY e.id LIMIT ?";params.append(max(1,args.limit))
                report[kind]=[dict(row) for row in db.execute(sql,params)]
            print(json.dumps(report,ensure_ascii=False,indent=2))
        elif args.action=="match":
            print(json.dumps(related_news_for_fixture(db,args.provider,args.sport,args.id),
                             ensure_ascii=False,indent=2))
        elif args.action=="merge-teams":
            if not args.yes:
                raise ValueError("Inspect both IDs before merging, then add --yes")
            merge_teams(db,args.keep,args.remove)
            db.commit()
            print("Merged "+str(args.remove)+" into "+str(args.keep))
        elif args.action=="merge-players":
            if not args.yes:
                raise ValueError("Inspect both player IDs before merging, then add --yes")
            merge_players(db,args.keep,args.remove)
            db.commit()
            print("Merged player "+str(args.remove)+" into "+str(args.keep))
        elif args.action=="merge-matches":
            if not args.yes:
                raise ValueError("Verify both fixtures, then add --yes")
            merge_matches(db,args.keep,args.remove)
            db.commit()
            print("Merged match "+str(args.remove)+" into "+str(args.keep))
        db.close()
        return 0
    except (ValueError,sqlite3.Error,OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
