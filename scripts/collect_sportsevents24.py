#!/usr/bin/env python3
"""Import SportsEvents24 fixtures/tournaments into the shared SQLite calendar.

Anonymous free beta. 100 requests/day/IP and 5000 returned rows/month/IP.
Country+sports (or tournament ID) scope is required. Paginates conservatively.

Examples:
  python scripts/collect_sportsevents24.py events --country GB --sport football --from-date 2026-11-29 --to-date 2026-12-20
  python scripts/collect_sportsevents24.py events --country PL --sport volleyball --max-pages 2
  python scripts/collect_sportsevents24.py tournaments --country GB --sport football
  python scripts/collect_sportsevents24.py account
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"
BASE="https://sportsevents24.com/api/v1"
SPORT_IDS={"football":1,"basketball":2,"hockey":3,"volleyball":4}


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS external_matches (
      source TEXT NOT NULL, sport TEXT NOT NULL, source_id TEXT NOT NULL,
      date_utc TEXT, league_name TEXT, league_source_id TEXT,
      home_name TEXT, away_name TEXT, home_source_id TEXT, away_source_id TEXT,
      status TEXT, home_score INTEGER, away_score INTEGER,
      raw_json TEXT NOT NULL, fetched_at INTEGER NOT NULL,
      PRIMARY KEY(source,sport,source_id)
    );
    CREATE INDEX IF NOT EXISTS idx_external_date ON external_matches(source,sport,date_utc);
    CREATE TABLE IF NOT EXISTS external_tournaments (
      source TEXT NOT NULL, sport TEXT NOT NULL, source_id TEXT NOT NULL,
      name TEXT, country TEXT, raw_json TEXT NOT NULL, fetched_at INTEGER NOT NULL,
      PRIMARY KEY(source,sport,source_id)
    );
    CREATE TABLE IF NOT EXISTS external_fetch_cache (
      source TEXT NOT NULL, endpoint TEXT NOT NULL, params TEXT NOT NULL,
      fetched_at INTEGER NOT NULL, payload TEXT NOT NULL,
      PRIMARY KEY(source,endpoint,params)
    );
    """)
    return db


def fetch(path: str, params: dict, timeout: int) -> dict:
    url=BASE+path+("?" + urlencode(params) if params else "")
    req=Request(url,headers={
        "Accept":"application/json",
        "User-Agent":"SportBotResearch/0.3",
    })
    with urlopen(req,timeout=timeout) as r:
        result=json.load(r)
    if not isinstance(result,dict):
        raise ValueError("Unexpected non-object API response")
    if result.get("error"):
        raise ValueError(f"Provider error: {result['error']}")
    return result


from catalog_db import import_fixture, init_catalog

def store(db: sqlite3.Connection, action: str, sport: str, payload: dict) -> int:
    now=int(time.time())
    init_catalog(db)
    count=0
    for item in payload.get("data") or []:
        if not isinstance(item,dict) or item.get("id") is None:
            continue
        source_id=str(item["id"])
        sport_name=sport
        if action=="tournaments":
            db.execute("""INSERT INTO external_tournaments
              (source,sport,source_id,name,country,raw_json,fetched_at)
              VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(source,sport,source_id) DO UPDATE SET
              name=excluded.name,country=excluded.country,
              raw_json=excluded.raw_json,fetched_at=excluded.fetched_at""",
              ("sportsevents24",sport_name,source_id,item.get("name"),item.get("country"),
               json.dumps(item,ensure_ascii=False),now))
        else:
            db.execute("""INSERT INTO external_matches
              (source,sport,source_id,date_utc,league_name,league_source_id,
               home_name,away_name,home_source_id,away_source_id,status,
               home_score,away_score,raw_json,fetched_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(source,sport,source_id) DO UPDATE SET
              date_utc=excluded.date_utc,league_name=excluded.league_name,
              league_source_id=excluded.league_source_id,
              home_name=excluded.home_name,away_name=excluded.away_name,
              status=excluded.status,raw_json=excluded.raw_json,
              fetched_at=excluded.fetched_at""",
              ("sportsevents24",sport_name,source_id,item.get("startsAt"),
               item.get("tournament"),
               str(item["tournamentId"]) if item.get("tournamentId") is not None else None,
               item.get("teamHome"),item.get("teamAway"),None,None,
               item.get("category"),None,None,json.dumps(item,ensure_ascii=False),now))
        if action == "tournaments":
            from catalog_db import resolve_competition
            resolve_competition(db,sport_name,"sportsevents24",source_id,item.get("name"),
                                country=item.get("country"))
        else:
            import_fixture(db,provider="sportsevents24",sport=sport_name,
                           fixture_id=source_id,kickoff=item.get("startsAt"),
                           status=item.get("category"),
                           league_id=item.get("tournamentId"),
                           league_name=item.get("tournament"),
                           home_id=None,home_name=item.get("teamHome"),
                           away_id=None,away_name=item.get("teamAway"))
        count+=1
    db.commit()
    return count


def main() -> int:
    parser=argparse.ArgumentParser(description="SportsEvents24 beta API importer")
    parser.add_argument("--db",default=str(DB))
    parser.add_argument("--timeout",type=int,default=20)
    sub=parser.add_subparsers(dest="action",required=True)
    sub.add_parser("account")
    for action in ("events","tournaments"):
        s=sub.add_parser(action)
        scope=s.add_mutually_exclusive_group(required=True)
        scope.add_argument("--country",help="ISO-2 country code, e.g. GB")
        scope.add_argument("--tournament-id",type=int)
        s.add_argument("--sport",choices=list(SPORT_IDS),help="Required with --country")
        s.add_argument("--max-pages",type=int,default=1,help="Default one page; up to 100 rows")
        s.add_argument("--limit",type=int,default=100)
        s.add_argument("--refresh",action="store_true")
        if action=="events":
            s.add_argument("--from-date",default=date.today().isoformat())
            s.add_argument("--to-date",default=(date.today()+timedelta(days=7)).isoformat(),
                           help="Exclusive UTC end; API allows up to 30 days ahead")
    args=parser.parse_args()
    if args.action=="account":
        try:
            data=fetch("/account",{},args.timeout)
            print(json.dumps(data,ensure_ascii=False,indent=2))
            return 0
        except (HTTPError,URLError,ValueError,OSError) as exc:
            print(f"ERROR: {exc}",file=sys.stderr)
            return 1
    if args.country and not args.sport:
        parser.error("--sport required with --country")
    if args.max_pages<1 or args.max_pages>20 or not 1<=args.limit<=100:
        parser.error("--max-pages must be 1..20 and --limit 1..100")
    if args.action=="events":
        start,end=date.fromisoformat(args.from_date),date.fromisoformat(args.to_date)
        if start>=end:
            parser.error("--from-date must be before --to-date")
    params={"limit":args.limit}
    if args.tournament_id:
        params["tournament_id"]=args.tournament_id
    else:
        if len(args.country)!=2:
            parser.error("--country must be two letters")
        params.update({"country":args.country.upper(),"sport_id":SPORT_IDS[args.sport]})
    if args.action=="events":
        params.update({"from":args.from_date,"to":args.to_date})
    db=connect(Path(args.db))
    total=0
    requests=0
    for page in range(args.max_pages):
        cache_key=json.dumps(params,sort_keys=True,separators=(",",":"))
        row=db.execute("""SELECT payload FROM external_fetch_cache
          WHERE source=? AND endpoint=? AND params=?""",
          ("sportsevents24",args.action,cache_key)).fetchone()
        if row and not args.refresh:
            print(f"CACHE page {page+1}")
            payload=json.loads(row["payload"])
        else:
            try:
                requests+=1
                print(f"API request {requests}: {args.action} page {page+1}",flush=True)
                payload=fetch("/"+args.action,params,args.timeout)
                db.execute("""INSERT INTO external_fetch_cache
                    (source,endpoint,params,fetched_at,payload) VALUES(?,?,?,?,?)
                    ON CONFLICT(source,endpoint,params) DO UPDATE SET
                    fetched_at=excluded.fetched_at,payload=excluded.payload""",
                    ("sportsevents24",args.action,cache_key,int(time.time()),
                     json.dumps(payload,ensure_ascii=False)))
                db.commit()
            except HTTPError as exc:
                print(f"HTTP {exc.code}: {exc.reason}; Retry-After={exc.headers.get('Retry-After')}")
                return 1
            except (URLError,ValueError,OSError) as exc:
                print(f"ERROR: {exc}")
                return 1
        sport_name=args.sport or next(
            (name for name,number in SPORT_IDS.items()
             if (payload.get("data") or [{}])[0].get("sportId")==number),"unknown")
        count=store(db,args.action,sport_name,payload)
        total+=count
        print(f"Saved {count} records, usage={payload.get('usage')}")
        next_cursor=payload.get("nextCursor")
        if not next_cursor:
            break
        params["cursor"]=next_cursor
        if page+1<args.max_pages:
            time.sleep(7)
    print(f"Total stored: {total}; actual API requests: {requests}")
    print("Note: team IDs are absent from this provider's public schema; names are retained.")
    db.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
