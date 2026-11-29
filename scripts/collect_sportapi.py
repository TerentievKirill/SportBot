#!/usr/bin/env python3
"""SportAPI.ai calendar importer: stores provider-specific match IDs separately.

Commands:
  python scripts/collect_sportapi.py day --date 2026-12-05
  python scripts/collect_sportapi.py month --month 2026-12
  python scripts/collect_sportapi.py month --month 2026-12 --sports football
  python scripts/collect_sportapi.py day --date 2026-12-05 --refresh

Uses SPORTAPI_KEY from project .env; never prints or stores the key.
Provider records are NOT treated as API-Sports IDs.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from probe_api_sports import load_local_env

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "sportbot.sqlite3"
ENDPOINTS = {
    "football": "/fixtures/date/{date}",
    "basketball": "/basketball/games/date/{date}",
    "hockey": "/hockey/games/date/{date}",
}
BASE = "https://sportapi.ai/api"
SPORTS = list(ENDPOINTS)


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS external_matches (
      source TEXT NOT NULL,
      sport TEXT NOT NULL,
      source_id TEXT NOT NULL,
      date_utc TEXT,
      league_name TEXT,
      league_source_id TEXT,
      home_name TEXT,
      away_name TEXT,
      home_source_id TEXT,
      away_source_id TEXT,
      status TEXT,
      home_score INTEGER,
      away_score INTEGER,
      raw_json TEXT NOT NULL,
      fetched_at INTEGER NOT NULL,
      PRIMARY KEY(source, sport, source_id)
    );
    CREATE INDEX IF NOT EXISTS idx_external_date
      ON external_matches(source,sport,date_utc);
    CREATE INDEX IF NOT EXISTS idx_external_teams
      ON external_matches(source,sport,home_name,away_name);
    CREATE TABLE IF NOT EXISTS external_calendar_cache (
      source TEXT NOT NULL, sport TEXT NOT NULL, date TEXT NOT NULL,
      fetched_at INTEGER NOT NULL, raw_json TEXT NOT NULL,
      PRIMARY KEY(source,sport,date)
    );
    """)
    return db


def pick_name(obj: object) -> str | None:
    if isinstance(obj, dict):
        return obj.get("name") or obj.get("short_name") or obj.get("short")
    return str(obj) if obj is not None else None


def pick_id(obj: object) -> str | None:
    if isinstance(obj, dict):
        value = obj.get("id")
        return str(value) if value is not None else None
    return None


def normalized(sport: str, game: dict) -> dict | None:
    event_id = game.get("id")
    if event_id is None:
        return None
    if sport == "football":
        home = {"id":game.get("home_id"),"name":game.get("home_team")}
        away = {"id":game.get("away_id"),"name":game.get("away_team")}
        league = {"id":game.get("league_id"),"name":game.get("league_name")}
        kickoff = game.get("kickoff_utc") or game.get("datetime")
        score_home, score_away = game.get("home_score"), game.get("away_score")
    else:
        home,away = game.get("home") or {},game.get("away") or {}
        league = game.get("league") or {}
        kickoff = game.get("kickoff_utc") or game.get("datetime") or game.get("date")
        score_home = home.get("score") if isinstance(home,dict) else None
        score_away = away.get("score") if isinstance(away,dict) else None
    if not kickoff:
        kickoff = game.get("date")
    return {
        "source":"sportapi","sport":sport,"source_id":str(event_id),
        "date_utc":kickoff,
        "league_name":pick_name(league),"league_source_id":pick_id(league),
        "home_name":pick_name(home),"away_name":pick_name(away),
        "home_source_id":pick_id(home),"away_source_id":pick_id(away),
        "status":game.get("status"),
        "home_score":score_home,"away_score":score_away,
        "raw_json":json.dumps(game,ensure_ascii=False,sort_keys=True),
        "fetched_at":int(time.time()),
    }


def import_response(db: sqlite3.Connection, sport: str, day: date, payload: dict) -> int:
    records = payload.get("data")
    if isinstance(records,dict):
        records = records.get("games") or records.get("fixtures") or records.get("events")
    if not isinstance(records,list):
        raise ValueError(f"Unexpected SportAPI response for {sport}: data is not an array")
    count=0
    for game in records:
        if not isinstance(game,dict):
            continue
        record=normalized(sport,game)
        if not record:
            continue
        db.execute("""INSERT INTO external_matches
          (source,sport,source_id,date_utc,league_name,league_source_id,
           home_name,away_name,home_source_id,away_source_id,status,
           home_score,away_score,raw_json,fetched_at)
          VALUES (:source,:sport,:source_id,:date_utc,:league_name,:league_source_id,
           :home_name,:away_name,:home_source_id,:away_source_id,:status,
           :home_score,:away_score,:raw_json,:fetched_at)
          ON CONFLICT(source,sport,source_id) DO UPDATE SET
           date_utc=excluded.date_utc,league_name=excluded.league_name,
           league_source_id=excluded.league_source_id,
           home_name=excluded.home_name,away_name=excluded.away_name,
           home_source_id=excluded.home_source_id,away_source_id=excluded.away_source_id,
           status=excluded.status,home_score=excluded.home_score,
           away_score=excluded.away_score,raw_json=excluded.raw_json,
           fetched_at=excluded.fetched_at""",record)
        count+=1
    db.execute("""INSERT INTO external_calendar_cache(source,sport,date,fetched_at,raw_json)
       VALUES(?,?,?,?,?) ON CONFLICT(source,sport,date) DO UPDATE SET
       fetched_at=excluded.fetched_at,raw_json=excluded.raw_json""",
       ("sportapi",sport,day.isoformat(),int(time.time()),json.dumps(payload,ensure_ascii=False)))
    db.commit()
    return count


def main() -> int:
    p=argparse.ArgumentParser(description="SportAPI.ai future calendar collection")
    p.add_argument("--db",default=str(DB))
    p.add_argument("--max-requests",type=int,default=150)
    p.add_argument("--delay",type=float,default=0.5)
    p.add_argument("--timeout",type=int,default=20)
    commands=p.add_subparsers(dest="action",required=True)
    day=commands.add_parser("day")
    day.add_argument("--date",default=date.today().isoformat())
    month=commands.add_parser("month")
    month.add_argument("--month",required=True,help="YYYY-MM")
    for command in (day,month):
        command.add_argument("--sports",nargs="+",choices=SPORTS,default=SPORTS)
        command.add_argument("--refresh",action="store_true",help="Ignore cached date")
    args=p.parse_args()
    if args.max_requests<0 or args.delay<0:
        p.error("--max-requests and --delay must not be negative")
    if args.action=="day":
        dates=[date.fromisoformat(args.date)]
    else:
        try:
            first=date.fromisoformat(args.month+"-01")
        except ValueError:
            p.error("--month must be YYYY-MM")
        following=date(first.year+1,1,1) if first.month==12 else date(first.year,first.month+1,1)
        dates=[first+timedelta(days=d) for d in range((following-first).days)]
    load_local_env()
    key=os.getenv("SPORTAPI_KEY")
    if not key:
        print("SPORTAPI_KEY missing from .env (see .env.example)",file=sys.stderr)
        return 2
    db=open_database(Path(args.db))
    used=0
    failed=False
    stop=False
    for day_value in dates:
        for sport in args.sports:
            row=db.execute("""SELECT fetched_at FROM external_calendar_cache
                WHERE source='sportapi' AND sport=? AND date=?""",
                (sport,day_value.isoformat())).fetchone()
            if row and not args.refresh:
                print(f"  CACHE {sport} {day_value}")
                continue
            if used>=args.max_requests or stop:
                break
            endpoint=ENDPOINTS[sport].format(date=day_value.isoformat())
            req=Request(BASE+endpoint,headers={
                "X-Api-Key":key,"Accept":"application/json",
                "User-Agent":"SportBotResearch/0.3",
            })
            used+=1
            print(f"  API [{used}/{args.max_requests}] SportAPI {sport} {day_value}",flush=True)
            try:
                with urlopen(req,timeout=args.timeout) as response:
                    payload=json.load(response)
                if payload.get("success") is False:
                    failed=True
                    print("  PROVIDER ERROR:",str(payload.get("error") or payload.get("message"))[:300])
                    continue
                count=import_response(db,sport,day_value,payload)
                print(f"  Saved {count} events")
            except HTTPError as exc:
                failed=True
                print(f"  HTTP {exc.code}: {exc.reason}")
                if exc.code in (401,403,429):
                    stop=True
            except (URLError,OSError,ValueError) as exc:
                failed=True
                print(f"  ERROR: {exc}")
            if args.delay:
                time.sleep(args.delay)
        if used>=args.max_requests or stop:
            break
    print(f"API requests this run: {used}/{args.max_requests}")
    print(f"SQLite: {args.db}")
    db.close()
    return 1 if failed else 0


if __name__=="__main__":
    raise SystemExit(main())
