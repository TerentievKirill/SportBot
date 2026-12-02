#!/usr/bin/env python3
"""Repair the entire catalog and import all already downloaded team schedules.

One run, no HTTP, no test mode, no team limit, no database reset.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from collect_sportsapi_app import parse_fixture
from scoped_ingest import (
    import_target_fixture, team_key, preferred_team, safe_merge_team,
    merge_fixture_records,
)
from sync_data import DB, open_db


def snapshot(db):
    return tuple(db.execute("SELECT COUNT(*) FROM "+t).fetchone()[0]
                 for t in ("teams","canonical_matches","team_external_ids","match_external_ids"))


def team_groups(db):
    groups=defaultdict(dict)
    for r in db.execute("""
        SELECT DISTINCT t.*,m.competition_id
        FROM teams t JOIN match_participants p ON p.team_id=t.id
        JOIN canonical_matches m ON m.id=p.match_id
        WHERE m.competition_id IS NOT NULL
    """):
        key=team_key(r["sport"],r["name"],r["gender"])
        if key is not None:
            groups[(r["sport"],r["gender"],r["competition_id"],key)][r["id"]]=r
    return [list(group.values()) for group in groups.values() if len(group)>1]


def repair_teams(db):
    merged=0
    conflicts=set()
    # A merge may expose another group through a different competition.
    while True:
        changed=0
        for group in team_groups(db):
            current=[db.execute("SELECT * FROM teams WHERE id=?",(r["id"],)).fetchone()
                     for r in group]
            current=[r for r in current if r]
            if len(current)<2:
                continue
            keep=preferred_team(db,current)
            for other in current:
                if other["id"]==keep["id"]:
                    continue
                db.execute("SAVEPOINT repair_team")
                try:
                    safe_merge_team(db,keep["id"],other["id"])
                    db.execute("RELEASE SAVEPOINT repair_team")
                    changed+=1
                    print(f'TEAM {other["id"]} {other["name"]} -> {keep["id"]} {keep["name"]}',flush=True)
                except (ValueError,sqlite3.IntegrityError) as exc:
                    db.execute("ROLLBACK TO SAVEPOINT repair_team")
                    db.execute("RELEASE SAVEPOINT repair_team")
                    conflicts.add((keep["id"],other["id"],str(exc)))
        merged+=changed
        if not changed:
            break
    for a,b,reason in sorted(conflicts):
        print(f"TEAM CONFLICT {a}/{b}: {reason}",flush=True)
    return merged


def repair_matches(db):
    groups=defaultdict(list)
    for r in db.execute("""
        SELECT m.id,m.sport,m.competition_id,m.kickoff_utc,
               a.team_id AS home,b.team_id AS away,
               EXISTS(SELECT 1 FROM match_external_ids x
                      WHERE x.match_id=m.id AND x.provider='api-sports') AS primary_source
        FROM canonical_matches m
        JOIN match_participants a ON a.match_id=m.id AND a.position=1
        JOIN match_participants b ON b.match_id=m.id AND b.position=2
        WHERE a.team_id IS NOT NULL AND b.team_id IS NOT NULL
          AND a.team_id<>b.team_id AND m.competition_id IS NOT NULL
    """):
        try:
            dt=datetime.fromisoformat(r["kickoff_utc"].replace("Z","+00:00"))
            if dt.tzinfo is None:
                continue
        except (ValueError,TypeError,AttributeError):
            continue
        groups[(r["sport"],r["competition_id"],r["home"],r["away"])].append((dt,r))
    merged=0
    for group in groups.values():
        group.sort(key=lambda x:x[0])
        clusters=[]
        for dt,r in group:
            if not clusters or (dt-clusters[-1][0][0]).total_seconds()>900:
                clusters.append([])
            clusters[-1].append((dt,r))
        for cluster in clusters:
            if len(cluster)<2:
                continue
            keep=min((r for _,r in cluster),key=lambda r:(not r["primary_source"],r["id"]))
            for _,other in cluster:
                if other["id"]==keep["id"]:
                    continue
                db.execute("SAVEPOINT repair_match")
                try:
                    merge_fixture_records(db,keep["id"],other["id"])
                    db.execute("RELEASE SAVEPOINT repair_match")
                    merged+=1
                except (ValueError,sqlite3.IntegrityError) as exc:
                    db.execute("ROLLBACK TO SAVEPOINT repair_match")
                    db.execute("RELEASE SAVEPOINT repair_match")
                    print(f'MATCH CONFLICT {keep["id"]}/{other["id"]}: {exc}',flush=True)
    return merged


def replay(db):
    pending={}
    now=datetime.now(timezone.utc)
    for row in db.execute("""
        SELECT sport,payload,cache_key FROM provider_payloads
        WHERE provider='sportsapi_app' AND endpoint LIKE '/teams/%/fixtures'
        ORDER BY fetched_at
    """):
        try:
            params=json.loads(row["cache_key"])
            if params.get("type")!="upcoming":
                continue
            payload=json.loads(row["payload"])
            rows=payload.get("data",[])
            if not isinstance(rows,list):
                continue
        except (ValueError,TypeError,AttributeError):
            continue
        for item in rows:
            if not isinstance(item,dict):
                continue
            f=parse_fixture(row["sport"],item)
            if not f:
                continue
            try:
                dt=datetime.fromisoformat(str(f["kickoff"]).replace("Z","+00:00"))
                if dt.tzinfo is None or dt<now:
                    continue
            except (ValueError,TypeError):
                continue
            pending[(f["sport"],str(f["fixture_id"]))]=f
    result=Counter()
    skipped=Counter()
    for (sport,external_id),fixture in pending.items():
        if db.execute("""SELECT 1 FROM match_external_ids
            WHERE provider='sportsapi_app' AND sport=? AND external_id=?""",
            (sport,external_id)).fetchone():
            result["existing"]+=1
            continue
        outcome=import_target_fixture(db,**fixture)
        result[outcome.status]+=1
        if outcome.status=="skipped":
            skipped[outcome.reason]+=1
    print("Cached upcoming fixtures:",len(pending),dict(result),flush=True)
    if skipped:
        print("Skipped:",dict(skipped),flush=True)
    return result


def main():
    if not DB.is_file():
        raise SystemExit("Database not found: "+str(DB))
    db=open_db(DB)
    db.execute("PRAGMA foreign_keys=ON")
    backup=DB.with_name(DB.stem+".before_identity_repair_"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")+".sqlite3")
    with sqlite3.connect(backup) as dest:
        db.backup(dest)
    print("Backup:",backup,flush=True)
    before=snapshot(db)
    try:
        db.execute("BEGIN IMMEDIATE")
        teams=repair_teams(db)
        matches=repair_matches(db)
        replay(db)
        teams+=repair_teams(db)
        matches+=repair_matches(db)
        errors=db.execute("PRAGMA foreign_key_check").fetchall()
        if errors:
            raise RuntimeError("Foreign key check failed: "+str([tuple(r) for r in errors[:10]]))
        after=snapshot(db)
        remaining=team_groups(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    print("\n=== RESULT ===")
    for label,a,b in zip(("Teams","Matches","Team external IDs","Match external IDs"),before,after):
        print(f"{label}: {a} -> {b}")
    print("Merged team rows:",teams)
    print("Merged match rows:",matches)
    print("Remaining scoped duplicate groups:",len(remaining))
    print("API requests: 0")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
