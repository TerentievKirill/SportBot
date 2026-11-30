#!/usr/bin/env python3
"""Replay cached SportAPI date schedules into canonical tables, without HTTP.

Useful after fixing a parser bug: existing provider payloads are source evidence
and can repair canonical matches without spending API limits.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sync_data import open_db, ingest_schedule

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"
SPORTS=("football","hockey","basketball")
ENDPOINT_PREFIX={
    "football":"/fixtures/date/",
    "hockey":"/hockey/games/date/",
    "basketball":"/basketball/games/date/",
}


def missing_kickoffs(db: sqlite3.Connection, sport: str) -> int:
    return int(db.execute("""
        SELECT COUNT(*) FROM canonical_matches m
        JOIN match_external_ids x ON x.match_id=m.id
        WHERE x.provider='sportapi' AND m.sport=? AND m.kickoff_utc IS NULL
    """,(sport,)).fetchone()[0])


def main() -> int:
    if not DB.exists():
        print("No local database found: "+str(DB))
        return 1
    db=open_db(DB)
    counters={}
    for sport in SPORTS:
        before=missing_kickoffs(db,sport)
        rows=db.execute("""
            SELECT endpoint,payload FROM provider_payloads
            WHERE provider='sportapi' AND sport=?
            ORDER BY endpoint
        """,(sport,)).fetchall()
        pages=events=0
        for row in rows:
            if not row["endpoint"].startswith(ENDPOINT_PREFIX[sport]):
                continue
            events+=ingest_schedule(db,"sportapi",sport,json.loads(row["payload"]))
            pages+=1
        after=missing_kickoffs(db,sport)
        counters[sport]={"cached_days":pages,"reimported_events":events,
                         "missing_kickoffs_before":before,
                         "missing_kickoffs_after":after}
        print(sport+": "+str(pages)+" cached days, "+str(events)+
              " reimported; restored "+str(before-after)+" start times; "+
              str(after)+" still missing")
    print("Only local SQLite cache was used. HTTP requests: 0.")
    db.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
