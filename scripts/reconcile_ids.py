#!/usr/bin/env python3
"""Provider ID registry + cautious, reviewable match suggestions.

Sources: api-sports, sportapi, sportsevents24.
Entity types: match, team, league. Never equate raw IDs across providers.
Synthetic stable canonical IDs are assigned to isolated provider records.
Only a human-confirmed link merges canonical IDs.

  python scripts/reconcile_ids.py sync
  python scripts/reconcile_ids.py list --type match --sport football --limit 30
  python scripts/reconcile_ids.py suggest --sport football
  python scripts/reconcile_ids.py export
  python scripts/reconcile_ids.py link --type match --sport football --left-source api-sports --left-id 1649502 --right-source sportapi --right-id 123456
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"
OUT=ROOT/"outputs"/"id_mapping.csv"
SOURCES=("api-sports","sportapi","sportsevents24")
KINDS=("match","team","league")


def normalized(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+"," ",(name or "").casefold()).strip()


def canonical_id(source: str,sport: str,kind: str,external_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
        f"https://sportbot.local/entity/{source}/{sport}/{kind}/{external_id}"))


def initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS id_registry (
      source TEXT NOT NULL,
      sport TEXT NOT NULL,
      entity_type TEXT NOT NULL,
      external_id TEXT NOT NULL,
      canonical_id TEXT NOT NULL,
      display_name TEXT,
      identity_status TEXT NOT NULL DEFAULT 'isolated',
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (source,sport,entity_type,external_id)
    );
    CREATE INDEX IF NOT EXISTS idx_id_registry_canonical ON id_registry(canonical_id);
    CREATE TABLE IF NOT EXISTS id_match_candidates (
      sport TEXT NOT NULL, entity_type TEXT NOT NULL,
      left_source TEXT NOT NULL, left_id TEXT NOT NULL,
      right_source TEXT NOT NULL, right_id TEXT NOT NULL,
      confidence REAL NOT NULL, reason TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(sport,entity_type,left_source,left_id,right_source,right_id)
    );
    """)


def register(db: sqlite3.Connection,source: str,sport: str,
             kind: str,external_id: object,name: str | None) -> None:
    if external_id is None or external_id=="":
        return
    key=str(external_id)
    db.execute("""INSERT INTO id_registry
      (source,sport,entity_type,external_id,canonical_id,display_name)
      VALUES (?,?,?,?,?,?)
      ON CONFLICT(source,sport,entity_type,external_id) DO UPDATE SET
        display_name=excluded.display_name,
        updated_at=CURRENT_TIMESTAMP""",
        (source,sport,kind,key,canonical_id(source,sport,kind,key),name))


def sync(db: sqlite3.Connection) -> None:
    for row in db.execute("""SELECT * FROM matches"""):
        sport=row["sport"]
        register(db,"api-sports",sport,"match",row["id"],
                 f"{row['home_name']} - {row['away_name']}")
        register(db,"api-sports",sport,"team",row["home_id"],row["home_name"])
        register(db,"api-sports",sport,"team",row["away_id"],row["away_name"])
        register(db,"api-sports",sport,"league",row["league_id"],row["league_name"])
    exists=db.execute("""SELECT name FROM sqlite_master
        WHERE type='table' AND name='external_matches'""").fetchone()
    if exists:
        for row in db.execute("SELECT * FROM external_matches"):
            source,sport=row["source"],row["sport"]
            register(db,source,sport,"match",row["source_id"],
                     f"{row['home_name']} - {row['away_name']}")
            register(db,source,sport,"team",row["home_source_id"],row["home_name"])
            register(db,source,sport,"team",row["away_source_id"],row["away_name"])
            register(db,source,sport,"league",row["league_source_id"],row["league_name"])
    exists=db.execute("""SELECT name FROM sqlite_master
        WHERE type='table' AND name='external_tournaments'""").fetchone()
    if exists:
        for row in db.execute("SELECT * FROM external_tournaments"):
            register(db,row["source"],row["sport"],"league",
                     row["source_id"],row["name"])
    db.commit()


def parsed_time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z","+00:00")) if value else None
    except ValueError:
        return None


def suggest(db: sqlite3.Connection,sport: str) -> int:
    # Only propose fixture links when both teams match and times are close.
    # Do not automatically link even a high-confidence candidate.
    if not db.execute("""SELECT name FROM sqlite_master WHERE type='table'
        AND name='external_matches'""").fetchone():
        return 0
    originals=db.execute("""SELECT id,date_utc,home_name,away_name FROM matches
        WHERE sport=?""",(sport,)).fetchall()
    external=db.execute("""SELECT source,source_id,date_utc,home_name,away_name
        FROM external_matches WHERE sport=?""",(sport,)).fetchall()
    proposals=0
    for one in originals:
        home=normalized(one["home_name"])
        away=normalized(one["away_name"])
        when=parsed_time(one["date_utc"])
        if not home or not away or not when:
            continue
        for other in external:
            other_when=parsed_time(other["date_utc"])
            if not other_when or when.tzinfo is None or other_when.tzinfo is None:
                continue
            drift=abs((when-other_when).total_seconds())/60
            if drift>120:
                continue
            home_score=difflib.SequenceMatcher(None,home,normalized(other["home_name"])).ratio()
            away_score=difflib.SequenceMatcher(None,away,normalized(other["away_name"])).ratio()
            if min(home_score,away_score)<0.82:
                continue
            confidence=round((home_score+away_score)/2*0.85+
                             max(0,1-drift/120)*0.15,3)
            reason=f"home={home_score:.2f}, away={away_score:.2f}, time_delta={drift:.0f}m"
            db.execute("""INSERT INTO id_match_candidates
              (sport,entity_type,left_source,left_id,right_source,right_id,confidence,reason)
              VALUES(?,?,?,?,?,?,?,?)
              ON CONFLICT DO UPDATE SET confidence=excluded.confidence,
              reason=excluded.reason""",
              (sport,"match","api-sports",str(one["id"]),
               other["source"],other["source_id"],confidence,reason))
            proposals+=1
    db.commit()
    return proposals


def confirm(db: sqlite3.Connection,args: argparse.Namespace) -> None:
    left=db.execute("""SELECT canonical_id FROM id_registry
        WHERE sport=? AND entity_type=? AND source=? AND external_id=?""",
        (args.sport,args.type,args.left_source,args.left_id)).fetchone()
    right=db.execute("""SELECT canonical_id FROM id_registry
        WHERE sport=? AND entity_type=? AND source=? AND external_id=?""",
        (args.sport,args.type,args.right_source,args.right_id)).fetchone()
    if not left or not right:
        raise ValueError("Both provider IDs must exist in id_registry (run sync first)")
    db.execute("""UPDATE id_registry SET canonical_id=?,identity_status='verified',
        updated_at=CURRENT_TIMESTAMP
        WHERE sport=? AND entity_type=? AND canonical_id=?""",
        (left["canonical_id"],args.sport,args.type,right["canonical_id"]))
    db.execute("""UPDATE id_registry SET identity_status='verified'
        WHERE sport=? AND entity_type=? AND canonical_id=?""",
        (args.sport,args.type,left["canonical_id"]))
    db.execute("""UPDATE id_match_candidates SET status='confirmed'
        WHERE sport=? AND entity_type=? AND left_source=? AND left_id=?
        AND right_source=? AND right_id=?""",
        (args.sport,args.type,args.left_source,args.left_id,
         args.right_source,args.right_id))
    db.commit()


def main() -> int:
    p=argparse.ArgumentParser(description="Cross-provider entity ID reconciliation")
    p.add_argument("--db",default=str(DB))
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("sync")
    l=sub.add_parser("list")
    l.add_argument("--sport")
    l.add_argument("--type",choices=KINDS)
    l.add_argument("--limit",type=int,default=30)
    s=sub.add_parser("suggest")
    s.add_argument("--sport",required=True)
    s.add_argument("--limit",type=int,default=20)
    e=sub.add_parser("export")
    e.add_argument("--output",default=str(OUT))
    link=sub.add_parser("link",help="Manually confirm two IDs refer to the same entity")
    link.add_argument("--sport",required=True)
    link.add_argument("--type",required=True,choices=KINDS)
    for prefix in ("left","right"):
        link.add_argument(f"--{prefix}-source",required=True,choices=SOURCES)
        link.add_argument(f"--{prefix}-id",required=True)
    args=p.parse_args()
    path=Path(args.db)
    if not path.is_file():
        p.error(f"SQLite missing: {path}")
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    initialize(db)
    if args.action=="sync":
        sync(db)
        count=db.execute("SELECT COUNT(*) FROM id_registry").fetchone()[0]
        print(f"ID registry synchronized: {count} source IDs")
    elif args.action=="list":
        where=[];params=[]
        if args.sport:
            where.append("sport=?");params.append(args.sport)
        if args.type:
            where.append("entity_type=?");params.append(args.type)
        sql="SELECT * FROM id_registry"
        if where:
            sql+=" WHERE "+" AND ".join(where)
        sql+=" ORDER BY sport,entity_type,source LIMIT ?"
        params.append(args.limit)
        print(json.dumps([dict(r) for r in db.execute(sql,params)],
                         ensure_ascii=False,indent=2))
    elif args.action=="suggest":
        count=suggest(db,args.sport)
        rows=db.execute("""SELECT * FROM id_match_candidates WHERE sport=?
            AND status='pending' ORDER BY confidence DESC LIMIT ?""",
            (args.sport,args.limit)).fetchall()
        print(f"Suggested {count} candidates. No provider IDs were merged.")
        print(json.dumps([dict(r) for r in rows],ensure_ascii=False,indent=2))
    elif args.action=="export":
        output=Path(args.output)
        output.parent.mkdir(parents=True,exist_ok=True)
        rows=db.execute("""SELECT * FROM id_registry
            ORDER BY sport,entity_type,canonical_id,source""").fetchall()
        with output.open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(["sport","entity_type","canonical_id",
                             "provider","provider_id","name","status"])
            writer.writerows((r["sport"],r["entity_type"],r["canonical_id"],
                              r["source"],r["external_id"],r["display_name"],
                              r["identity_status"]) for r in rows)
        print(f"Exported {len(rows)} mappings to {output}")
    else:
        try:
            confirm(db,args)
            print("Confirmed ID link. Both records now share the canonical ID.")
        except ValueError as exc:
            p.error(str(exc))
    db.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
