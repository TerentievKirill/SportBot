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
    CREATE TABLE IF NOT EXISTS sportapi_detail_cache (
      endpoint TEXT PRIMARY KEY,
      fetched_at INTEGER NOT NULL,
      payload TEXT NOT NULL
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


from catalog_db import import_fixture, init_catalog

def import_response(db: sqlite3.Connection, sport: str, day: date, payload: dict) -> int:
    records = payload.get("data")
    if isinstance(records,dict):
        records = records.get("games") or records.get("fixtures") or records.get("events")
    if not isinstance(records,list):
        raise ValueError(f"Unexpected SportAPI response for {sport}: data is not an array")
    init_catalog(db)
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
        import_fixture(db, provider="sportapi", sport=sport,
                       fixture_id=record["source_id"], kickoff=record["date_utc"],
                       status=str(record["status"]) if record["status"] is not None else None,
                       league_id=record["league_source_id"],
                       league_name=record["league_name"],
                       home_id=record["home_source_id"],home_name=record["home_name"],
                       away_id=record["away_source_id"],away_name=record["away_name"])
        count+=1
    db.execute("""INSERT INTO external_calendar_cache(source,sport,date,fetched_at,raw_json)
       VALUES(?,?,?,?,?) ON CONFLICT(source,sport,date) DO UPDATE SET
       fetched_at=excluded.fetched_at,raw_json=excluded.raw_json""",
       ("sportapi",sport,day.isoformat(),int(time.time()),json.dumps(payload,ensure_ascii=False)))
    db.commit()
    return count



def fetch_detail(db: sqlite3.Connection, key: str, endpoint: str,
                 timeout: int, refresh: bool) -> tuple[dict | None, bool]:
    row=db.execute("""SELECT payload FROM sportapi_detail_cache WHERE endpoint=?""",
                   (endpoint,)).fetchone()
    if row and not refresh:
        print(f"  CACHE {endpoint}")
        return json.loads(row["payload"]),False
    req=Request(BASE+endpoint,headers={
        "X-Api-Key":key,"Accept":"application/json",
        "User-Agent":"SportBotResearch/0.3",
    })
    print(f"  API {endpoint}",flush=True)
    try:
        with urlopen(req,timeout=timeout) as response:
            payload=json.load(response)
        if payload.get("success") is False:
            print(f"  API ERROR: {str(payload.get('error') or payload.get('message'))[:250]}")
            return payload,True
        db.execute("""INSERT INTO sportapi_detail_cache(endpoint,fetched_at,payload)
            VALUES(?,?,?) ON CONFLICT(endpoint) DO UPDATE SET
            fetched_at=excluded.fetched_at,payload=excluded.payload""",
            (endpoint,int(time.time()),json.dumps(payload,ensure_ascii=False)))
        db.commit()
        return payload,True
    except HTTPError as exc:
        print(f"  HTTP ERROR {exc.code}: {exc.reason}")
        return None,True
    except (URLError,OSError,ValueError) as exc:
        print(f"  ERROR: {exc}")
        return None,True


def inspect_match(db: sqlite3.Connection, key: str, args: argparse.Namespace) -> int:
    # A specific provider fixture ID must already exist in the local calendar.
    row=db.execute("""SELECT * FROM external_matches WHERE source='sportapi'
        AND sport=? AND source_id=?""",(args.sport,str(args.id))).fetchone()
    if not row:
        print("Match ID absent from local SportAPI calendar; import its date first.")
        return 1
    if args.sport!="football":
        print("Deep inspection currently implemented for football. Other sports: calendar only.")
        return 1
    home_id,away_id=row["home_source_id"],row["away_source_id"]
    league_id=row["league_source_id"]
    endpoints=[("fixture",f"/fixtures/{args.id}")]
    if home_id:
        endpoints.append(("home_team",f"/teams/{home_id}"))
    if away_id:
        endpoints.append(("away_team",f"/teams/{away_id}"))
    if league_id:
        endpoints.append(("standings",f"/standings/{league_id}"))
    if args.extended:
        if home_id:
            endpoints.append(("home_squad",f"/teams/{home_id}/squad"))
        if away_id:
            endpoints.append(("away_squad",f"/teams/{away_id}/squad"))
    output=ROOT/"outputs"/"matches"/f"sportapi_football_{args.id}"
    output.mkdir(parents=True,exist_ok=True)
    datasets={}
    calls=0
    for name,endpoint in endpoints:
        data,used=fetch_detail(db,key,endpoint,args.timeout,args.refresh)
        calls+=int(used)
        if data is None:
            datasets[name]={"status":"failed"}
            continue
        (output/f"{name}.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),
                                            encoding="utf-8")
        datasets[name]={"status":"ok" if data.get("success",True) else "api_error",
                        "keys":list(data)}
    result={
        "source":"sportapi","sport":"football","id":args.id,
        "match":f"{row['home_name']} - {row['away_name']}",
        "kickoff_utc":row["date_utc"],"requests_used":calls,
        "datasets":datasets,
        "note":"Team matches and table must be validated for completeness and freshness; "
               "squad membership does not prove match availability or injuries.",
    }
    (output/"summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),
                                       encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))
    print(f"Exported to: {output}")
    return 0


def collect_history(db: sqlite3.Connection, key: str, args: argparse.Namespace) -> int:
    """Fetch stats for the latest finished fixtures of both teams, with deduplication."""
    row=db.execute("""SELECT * FROM external_matches
        WHERE source='sportapi' AND sport=? AND source_id=?""",
        (args.sport,str(args.id))).fetchone()
    if not row:
        print("Fixture is not in local SportAPI calendar; import its date first.")
        return 1
    if args.sport!="football":
        print("Historical match statistics are currently supported for football only.")
        return 1

    selected=[]
    provenance={}
    for side,team_id in (("home",row["home_source_id"]),
                         ("away",row["away_source_id"])):
        if not team_id:
            print(f"  {side}: no team ID in calendar")
            continue
        endpoint=f"/teams/{team_id}"
        cached=db.execute("SELECT payload FROM sportapi_detail_cache WHERE endpoint=?",
                          (endpoint,)).fetchone()
        if not cached:
            print(f"  {side}: no cached team matches; run 'detail' first")
            return 1
        data=json.loads(cached["payload"])
        matches=data.get("matches") or []
        if not isinstance(matches,list):
            print(f"  {side}: unexpected matches data")
            return 1
        finished=[]
        for match in matches:
            if not isinstance(match,dict) or match.get("status") not in ("FT","AET","PEN"):
                continue
            match_id=match.get("id")
            match_date=match.get("date") or match.get("kickoff_utc") or match.get("datetime")
            if match_id is None or not match_date:
                continue
            # Date-only values are comparable to the ISO calendar date prefix.
            if str(match_date)[:10]>=str(row["date_utc"])[:10]:
                continue
            finished.append(match)
        finished.sort(key=lambda m:str(m.get("date") or m.get("kickoff_utc")
                                       or m.get("datetime") or ""),reverse=True)
        selected_for_team=finished[:args.last]
        print(f"  {side} ({row['home_name'] if side=='home' else row['away_name']}): "
              f"{len(selected_for_team)}/{args.last} completed matches")
        for match in selected_for_team:
            match_id=str(match["id"])
            if match_id not in provenance:
                selected.append(match_id)
            provenance.setdefault(match_id,[]).append(side)

    if args.one:
        selected=selected[:1]
    if not selected:
        print("No qualifying finished matches found in cached team lists.")
        return 1
    output=ROOT/"outputs"/"matches"/f"sportapi_football_{args.id}"/"history"
    output.mkdir(parents=True,exist_ok=True)
    summary={"source":"sportapi","target_fixture_id":args.id,
             "latest_per_team":args.last,"candidate_match_ids":selected,
             "matches":[],"api_requests":0}
    for fixture_id in selected:
        endpoint=f"/fixtures/{fixture_id}/stats"
        existing=db.execute("SELECT 1 FROM sportapi_detail_cache WHERE endpoint=?",
                            (endpoint,)).fetchone()
        if summary["api_requests"]>=args.max_requests and (args.refresh or not existing):
            print(f"  SKIP {endpoint}: request budget exhausted")
            summary["matches"].append({"id":fixture_id,"status":"budget_exceeded"})
            continue
        data,used=fetch_detail(db,key,endpoint,args.timeout,args.refresh)
        summary["api_requests"]+=int(used)
        status="unavailable"
        if data is not None:
            (output/f"{fixture_id}_stats.json").write_text(
                json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
            status="ok" if data.get("success",True) else "api_error"
        summary["matches"].append({"id":fixture_id,"team_sides":provenance[fixture_id],
                                   "status":status,"keys":list(data) if data else []})
        if args.delay and used:
            time.sleep(args.delay)
    (output/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),
                                       encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    print(f"Exported to: {output}")
    return 0 if all(item["status"]=="ok" for item in summary["matches"]) else 1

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
    detailed=commands.add_parser("detail",help="Deep inspect a cached football fixture")
    detailed.add_argument("--sport",choices=SPORTS,required=True)
    detailed.add_argument("--id",type=int,required=True)
    detailed.add_argument("--extended",action="store_true",help="Also fetch team squads")
    detailed.add_argument("--refresh",action="store_true",help="Ignore detailed cache")
    history=commands.add_parser("history",help="Fetch finished-match statistics for both teams")
    history.add_argument("--sport",choices=SPORTS,required=True)
    history.add_argument("--id",type=int,required=True)
    history.add_argument("--last",type=int,default=4,help="Completed matches per team")
    history.add_argument("--one",action="store_true",help="Probe only first match")
    history.add_argument("--refresh",action="store_true",help="Ignore cached stats")

    args=p.parse_args()
    if args.max_requests<0 or args.delay<0:
        p.error("--max-requests and --delay must not be negative")
    if args.action=="history" and args.last<1:
        p.error("--last must be positive")
    if args.action=="day":
        dates=[date.fromisoformat(args.date)]
    elif args.action in ("detail","history"):
        dates=[]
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
    if args.action in ("detail","history"):
        try:
            if args.action=="detail":
                return inspect_match(db,key,args)
            return collect_history(db,key,args)
        finally:
            db.close()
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
