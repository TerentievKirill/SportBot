#!/usr/bin/env python3
"""Persistent, quota-aware API-Sports collector (standard library only).

Collect daily schedules, cache raw API responses in SQLite, and inspect a chosen game.

PowerShell:
  python scripts/collect_sports.py day --date 2026-11-29
  python scripts/collect_sports.py day --date 2026-11-30 --sports football hockey
  python scripts/collect_sports.py detail --sport football --id 1649502
  python scripts/collect_sports.py detail --sport football --id 1649502 --extended
  python scripts/collect_sports.py history --sport football --id 1649502
  python scripts/collect_sports.py backfill --sport football --from-date 2026-11-20 --to-date 2026-11-29

All API calls use the configured account, are GET-only, and obey a per-run hard
budget plus a per-sport throttle. Backfill is intentionally capped by that budget.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from probe_api_sports import SPORTS, load_local_env

ROOT = Path(__file__).resolve().parent.parent
DB_DEFAULT = ROOT / "data" / "sportbot.sqlite3"
FINISHED = {"FT", "AET", "PEN"}
SPORTS_LIST = list(SPORTS)


def dump(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def now_ts() -> int:
    return int(time.time())


def init_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS api_cache (
        sport TEXT NOT NULL,
        endpoint TEXT NOT NULL,
        params TEXT NOT NULL,
        fetched_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(sport, endpoint, params)
    );
    CREATE TABLE IF NOT EXISTS matches (
        sport TEXT NOT NULL,
        id INTEGER NOT NULL,
        date_utc TEXT,
        league_id INTEGER,
        league_name TEXT,
        season TEXT,
        home_id INTEGER,
        away_id INTEGER,
        home_name TEXT,
        away_name TEXT,
        status TEXT,
        target INTEGER NOT NULL DEFAULT 0,
        raw_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY(sport,id)
    );
    CREATE INDEX IF NOT EXISTS idx_matches_sport_date ON matches(sport,date_utc);
    CREATE INDEX IF NOT EXISTS idx_matches_home ON matches(sport,home_id,date_utc);
    CREATE INDEX IF NOT EXISTS idx_matches_away ON matches(sport,away_id,date_utc);
    CREATE TABLE IF NOT EXISTS match_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sport TEXT NOT NULL,
        match_id INTEGER NOT NULL,
        observed_at INTEGER NOT NULL,
        field TEXT NOT NULL,
        old_value TEXT,
        new_value TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_match_changes ON match_changes(sport,match_id,observed_at);
    CREATE TABLE IF NOT EXISTS odds_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sport TEXT NOT NULL,
        match_id INTEGER NOT NULL,
        captured_at INTEGER NOT NULL,
        content_hash TEXT NOT NULL,
        payload TEXT NOT NULL
    );
    """)
    return db


def target_ids() -> dict[str, set[int]]:
    config = ROOT / "config" / "target_competitions.json"
    result: dict[str, set[int]] = {}
    if config.exists():
        obj = json.loads(config.read_text(encoding="utf-8"))
        for sport, leagues in obj.get("sports", {}).items():
            result[sport] = {
                x["api_sports_id"] for x in leagues
                if isinstance(x, dict) and isinstance(x.get("api_sports_id"), int)
            }
    return result


def match_info(sport: str, item: dict, targets: set[int]) -> dict | None:
    if sport == "football":
        fixture = item.get("fixture") or {}
        event_id, event_date = fixture.get("id"), fixture.get("date")
        status = (fixture.get("status") or {}).get("short")
    else:
        event_id, event_date = item.get("id"), item.get("date")
        status = (item.get("status") or {}).get("short")
    if not event_id:
        return None
    league = item.get("league") or {}
    teams = item.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    season = league.get("season")
    return {
        "sport": sport, "id": event_id, "date_utc": event_date,
        "league_id": league.get("id"), "league_name": league.get("name"),
        "season": str(season) if season is not None else None,
        "home_id": home.get("id"), "away_id": away.get("id"),
        "home_name": home.get("name"), "away_name": away.get("name"),
        "status": status, "target": int(league.get("id") in targets),
    }


from catalog_db import import_fixture, init_catalog

def save_matches(db: sqlite3.Connection, sport: str, items: list, targets: set[int]) -> tuple[int,int]:
    init_catalog(db)
    count = selected = 0
    for item in items:
        info = match_info(sport, item, targets)
        if not info:
            continue
        previous = db.execute(
            "SELECT raw_json FROM matches WHERE sport=? AND id=?",
            (sport,info["id"])).fetchone()
        if previous:
            old_item = json.loads(previous["raw_json"])
            old_info = match_info(sport,old_item,targets) or {}
            compare = ("date_utc","status","home_id","away_id","home_name","away_name",
                       "league_id","season")
            for field in compare:
                if old_info.get(field) != info.get(field):
                    db.execute("""INSERT INTO match_changes
                        (sport,match_id,observed_at,field,old_value,new_value)
                        VALUES(?,?,?,?,?,?)""",
                        (sport,info["id"],now_ts(),field,
                         json.dumps(old_info.get(field),ensure_ascii=False),
                         json.dumps(info.get(field),ensure_ascii=False)))
            score_key = "goals" if sport=="football" else "scores"
            old_score = old_item.get(score_key)
            new_score = item.get(score_key)
            if old_score != new_score:
                db.execute("""INSERT INTO match_changes
                    (sport,match_id,observed_at,field,old_value,new_value)
                    VALUES(?,?,?,?,?,?)""",
                    (sport,info["id"],now_ts(),score_key,
                     json.dumps(old_score,ensure_ascii=False,sort_keys=True),
                     json.dumps(new_score,ensure_ascii=False,sort_keys=True)))
        db.execute("""
        INSERT INTO matches
        (sport,id,date_utc,league_id,league_name,season,home_id,away_id,
         home_name,away_name,status,target,raw_json,updated_at)
        VALUES (:sport,:id,:date_utc,:league_id,:league_name,:season,:home_id,:away_id,
                :home_name,:away_name,:status,:target,:raw_json,:updated_at)
        ON CONFLICT(sport,id) DO UPDATE SET
          date_utc=excluded.date_utc,league_id=excluded.league_id,
          league_name=excluded.league_name,season=excluded.season,
          home_id=excluded.home_id,away_id=excluded.away_id,
          home_name=excluded.home_name,away_name=excluded.away_name,
          status=excluded.status,target=excluded.target,
          raw_json=excluded.raw_json,updated_at=excluded.updated_at
        """, {**info,"raw_json":json.dumps(item,ensure_ascii=False),"updated_at":now_ts()})
        import_fixture(db, provider="api-sports", sport=sport,
                       fixture_id=info["id"], kickoff=info["date_utc"],
                       status=info["status"], league_id=info["league_id"],
                       league_name=info["league_name"],
                       home_id=info["home_id"], home_name=info["home_name"],
                       away_id=info["away_id"], away_name=info["away_name"],
                       season=info["season"])
        count += 1
        selected += info["target"]
    db.commit()
    return count,selected


class Client:
    def __init__(self, db: sqlite3.Connection, key: str, budget: int, delay: float,
                 timeout: int, force: bool) -> None:
        self.db, self.key, self.budget = db, key, budget
        self.delay, self.timeout, self.force = delay, timeout, force
        self.used = 0
        self.last: dict[str,float] = {}
        self.blocked: set[str] = set()
        self.date_access_denied = False
        self.limits: dict[str,dict] = {}

    def get(self, sport: str, endpoint: str, params: dict,
            ttl: int = 3600) -> dict | None:
        serialized = json.dumps(params,sort_keys=True,separators=(",",":"))
        cached = self.db.execute(
            "SELECT payload,expires_at FROM api_cache WHERE sport=? AND endpoint=? AND params=?",
            (sport,endpoint,serialized)).fetchone()
        if cached and not self.force and cached["expires_at"] > now_ts():
            print(f"  CACHE {sport} {endpoint} {params}")
            return json.loads(cached["payload"])
        if sport in self.blocked:
            print(f"  SKIP {sport}: previous 429")
            return None
        if self.used >= self.budget:
            print(f"  SKIP: request budget {self.budget} reached")
            return None
        interval = time.monotonic() - self.last.get(sport,-1e10)
        if interval < self.delay:
            time.sleep(self.delay-interval)
        self.last[sport] = time.monotonic()
        self.used += 1
        print(f"  API [{self.used}/{self.budget}] {sport} {endpoint} {params}",flush=True)
        base,_ = SPORTS[sport]
        req = Request(base+endpoint+"?"+urlencode(params),headers={
            "x-apisports-key":self.key,"accept":"application/json",
            "user-agent":"SportBotResearch/0.2"})
        try:
            with urlopen(req,timeout=self.timeout) as response:
                payload = json.load(response)
                headers = response.headers
                self.limits[sport] = {
                    "day_remaining": headers.get("x-ratelimit-requests-remaining"),
                    "minute_remaining": headers.get("x-ratelimit-remaining"),
                    "minute_limit": headers.get("x-ratelimit-limit"),
                }
            if payload.get("errors"):
                print(f"  API ERROR: {payload['errors']}")
                plan_error=str((payload.get("errors") or {}).get("plan",""))
                if "do not have access to this date" in plan_error.lower():
                    self.date_access_denied=True
                    print("  STOP: Free-plan calendar date window exceeded; no further dates will be queried.")
                return payload
            self.db.execute("""INSERT INTO api_cache(sport,endpoint,params,fetched_at,expires_at,payload)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(sport,endpoint,params) DO UPDATE SET
                fetched_at=excluded.fetched_at,expires_at=excluded.expires_at,payload=excluded.payload""",
                (sport,endpoint,serialized,now_ts(),now_ts()+ttl,json.dumps(payload,ensure_ascii=False)))
            self.db.commit()
            return payload
        except HTTPError as exc:
            if exc.code==429:
                self.blocked.add(sport)
            print(f"  HTTP ERROR: {exc.code} {exc.reason}")
            return None
        except (URLError,TimeoutError,ValueError,OSError) as exc:
            print(f"  NETWORK ERROR: {exc}")
            return None


def schedule_ttl(day: date) -> int:
    today = datetime.now(timezone.utc).date()
    if day < today:
        return 86400*30
    if day == today:
        return 900
    return 172800 if (day-today).days>2 else 3600


def collect_day(client: Client, db: sqlite3.Connection, sport: str, day: date,
                targets: dict[str,set[int]]) -> None:
    endpoint = SPORTS[sport][1]
    response = client.get(sport,endpoint,{"date":day.isoformat()},schedule_ttl(day))
    if response is None or response.get("errors"):
        return
    events = response.get("response") or []
    all_count,target_count = save_matches(db,sport,events,targets.get(sport,set()))
    print(f"  {sport} {day}: stored {all_count} fixtures; target leagues: {target_count}")


def get_match(db: sqlite3.Connection, sport: str, event_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM matches WHERE sport=? AND id=?",(sport,event_id)).fetchone()


def detail(client: Client, db: sqlite3.Connection, sport: str, event_id: int,
           extended: bool, output_dir: Path, targets: dict[str,set[int]]) -> None:
    folder = output_dir / "matches" / f"{sport}_{event_id}"
    game = client.get(sport,SPORTS[sport][1],{"id":event_id},ttl=900)
    if not game or game.get("errors") or not game.get("response"):
        print("No details returned")
        return
    dump(folder/"game.json",game)
    item = game["response"][0]
    save_matches(db,sport,[item],targets.get(sport,set()))
    info = match_info(sport,item,targets.get(sport,set())) or {}
    league = item.get("league") or {}
    teams = item.get("teams") or {}
    home_id = (teams.get("home") or {}).get("id")
    away_id = (teams.get("away") or {}).get("id")
    fixture_season = league.get("season")
    plan: list[tuple[str,str,dict,int]] = []
    if sport=="football":
        plan = [
            ("injuries","/injuries",{"fixture":event_id},14400),
            ("predictions","/predictions",{"fixture":event_id},3600),
            ("odds","/odds",{"fixture":event_id},10800),
        ]
        if home_id and away_id:
            plan.append(("h2h","/fixtures/headtohead",{"h2h":f"{home_id}-{away_id}"},86400))
        if extended:
            if home_id:
                plan.append(("home_squad","/players/squads",{"team":home_id},86400))
            if away_id:
                plan.append(("away_squad","/players/squads",{"team":away_id},86400))
            if league.get("id") and fixture_season is not None:
                plan.append(("standings","/standings",
                             {"league":league["id"],"season":fixture_season},3600))
    elif sport=="basketball":
        plan = [
            ("team_statistics","/games/statistics/teams",{"id":event_id},86400),
            ("player_statistics","/games/statistics/players",{"id":event_id},86400),
            ("odds","/odds",{"game":event_id},10800),
        ]
    else:
        plan=[("odds","/odds",{"game":event_id},10800)]
    collected = ["game"]
    for name,path,params,ttl in plan:
        payload = client.get(sport,path,params,ttl=ttl)
        if payload is not None:
            dump(folder/f"{name}.json",payload)
            collected.append(name)
            if name=="odds" and not payload.get("errors") and payload.get("response"):
                # Save distinct odds states, not duplicate polls. Historical sequence
                # is observation-time, not necessarily bookmaker change-time.
                body=json.dumps(payload.get("response"),ensure_ascii=False,sort_keys=True)
                digest=hashlib.sha256(body.encode("utf-8")).hexdigest()
                last=db.execute("""SELECT content_hash FROM odds_snapshots
                    WHERE sport=? AND match_id=? ORDER BY id DESC LIMIT 1""",
                    (sport,event_id)).fetchone()
                if not last or last["content_hash"]!=digest:
                    db.execute("""INSERT INTO odds_snapshots
                        (sport,match_id,captured_at,content_hash,payload)
                        VALUES(?,?,?,?,?)""",(sport,event_id,now_ts(),digest,body))
                    db.commit()
    history = local_history(db,sport,home_id,away_id,info.get("date_utc"),event_id)
    dump(folder/"previous_matches.json",history)
    summary = {**info,"datasets":collected,
               "previous_home":len(history["home_last4"]),
               "previous_away":len(history["away_last4"]),
               "head_to_head_cached":len(history["head_to_head"])}
    dump(folder/"summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    print(f"Export: {folder}")


def local_history(db: sqlite3.Connection, sport: str, home_id: int | None,
                  away_id: int | None, cutoff: str | None,
                  event_id: int) -> dict:
    result: dict = {}
    for name,team_id in (("home_last4",home_id),("away_last4",away_id)):
        if not team_id:
            result[name] = []
            continue
        rows = db.execute("""SELECT id,date_utc,league_name,home_name,away_name,status,raw_json
            FROM matches WHERE sport=? AND id<>? AND date_utc<?
            AND (home_id=? OR away_id=?) ORDER BY date_utc DESC LIMIT 250""",
            (sport,event_id,cutoff or "9999",team_id,team_id)).fetchall()
        result[name] = [dict(r) for r in rows if r["status"] in FINISHED][:4]
        for row in result[name]:
            row.pop("raw_json",None)
    if home_id and away_id:
        rows = db.execute("""SELECT id,date_utc,league_name,home_name,away_name,status
            FROM matches WHERE sport=? AND id<>? AND date_utc<?
            AND ((home_id=? AND away_id=?) OR (home_id=? AND away_id=?))
            ORDER BY date_utc DESC LIMIT 20""",
            (sport,event_id,cutoff or "9999",home_id,away_id,away_id,home_id)).fetchall()
        result["head_to_head"]=[dict(r) for r in rows]
    else:
        result["head_to_head"]=[]
    result["note"]="Only matches already cached in SQLite; absent history does not imply no prior games."
    return result


def main() -> int:
    p=argparse.ArgumentParser(description="API-Sports SQLite collector and match details")
    p.add_argument("--db",default=str(DB_DEFAULT))
    p.add_argument("--max-requests",type=int,default=150)
    p.add_argument("--delay",type=float,default=7)
    p.add_argument("--timeout",type=int,default=20)
    p.add_argument("--refresh",action="store_true",help="Bypass unexpired cache")
    p.add_argument("--output-dir",default=str(ROOT/"outputs"))
    sub=p.add_subparsers(dest="command",required=True)
    day_cmd=sub.add_parser("day",help="Cache all fixtures of a date, mark client leagues")
    day_cmd.add_argument("--date",default=date.today().isoformat())
    day_cmd.add_argument("--sports",nargs="+",choices=SPORTS_LIST,default=SPORTS_LIST)
    sync_cmd=sub.add_parser("sync",help="Economical daily update: today and tomorrow, all sports")
    sync_cmd.add_argument("--date",default=date.today().isoformat())
    sync_cmd.add_argument("--days",type=int,default=2,help="Days ahead including start date; 2 uses ~8 calls")
    sync_cmd.add_argument("--sports",nargs="+",choices=SPORTS_LIST,default=SPORTS_LIST)
    month_cmd=sub.add_parser("month",help="One-time monthly calendar preload for every sport")
    month_cmd.add_argument("--month",required=True,help="YYYY-MM")
    month_cmd.add_argument("--sports",nargs="+",choices=SPORTS_LIST,default=SPORTS_LIST)
    changes_cmd=sub.add_parser("changes",help="Show observed schedule/result changes")
    changes_cmd.add_argument("--sport",choices=SPORTS_LIST)
    changes_cmd.add_argument("--limit",type=int,default=30)
    detail_cmd=sub.add_parser("detail",help="Download details and export a match")
    detail_cmd.add_argument("--sport",required=True,choices=SPORTS_LIST)
    detail_cmd.add_argument("--id",type=int,required=True)
    detail_cmd.add_argument("--extended",action="store_true")
    hist_cmd=sub.add_parser("history",help="Print last four matches from local database")
    hist_cmd.add_argument("--sport",required=True,choices=SPORTS_LIST)
    hist_cmd.add_argument("--id",type=int,required=True)
    bf=sub.add_parser("backfill",help="Collect older daily schedules for local history")
    bf.add_argument("--sport",required=True,choices=SPORTS_LIST)
    bf.add_argument("--from-date",required=True)
    bf.add_argument("--to-date",required=True)
    args=p.parse_args()
    if not 0<=args.max_requests<=500 or args.delay<0:
        p.error("Use --max-requests 0..500 and --delay >= 0")
    load_local_env()
    key=os.environ.get("API_SPORTS_KEY")
    if not key and args.command!="history":
        print("Missing API_SPORTS_KEY in .env",file=sys.stderr)
        return 2
    db=init_db(Path(args.db))
    targets=target_ids()
    client=Client(db,key or "",args.max_requests,args.delay,args.timeout,args.refresh)
    try:
        if args.command=="day":
            day=date.fromisoformat(args.date)
            for sport in args.sports:
                collect_day(client,db,sport,day,targets)
        elif args.command=="sync":
            start=date.fromisoformat(args.date)
            if not 1<=args.days<=7:
                p.error("--days must be 1..7")
            for offset in range(args.days):
                if client.date_access_denied:
                    break
                day=start+timedelta(days=offset)
                for sport in args.sports:
                    if client.date_access_denied:
                        break
                    endpoint=SPORTS[sport][1]
                    params=json.dumps({"date":day.isoformat()},sort_keys=True,separators=(",",":"))
                    cached=db.execute("""SELECT fetched_at FROM api_cache
                        WHERE sport=? AND endpoint=? AND params=?""",
                        (sport,endpoint,params)).fetchone()
                    if cached and not args.refresh and datetime.fromtimestamp(cached["fetched_at"]).date()==date.today():
                        print(f"  DAILY CACHE {sport} {day}: already refreshed today")
                        continue
                    collect_day(client,db,sport,day,targets)
        elif args.command=="month":
            try:
                year,month=(int(x) for x in args.month.split("-"))
                start=date(year,month,1)
                end=(date(year+1,1,1) if month==12 else date(year,month+1,1))-timedelta(days=1)
            except (ValueError,TypeError):
                p.error("--month must be YYYY-MM")
            for day_num in range(1,end.day+1):
                if client.date_access_denied:
                    break
                day=start+timedelta(days=day_num-1)
                for sport in args.sports:
                    if client.date_access_denied:
                        break
                    collect_day(client,db,sport,day,targets)
        elif args.command=="changes":
            if args.sport:
                rows=db.execute("""SELECT * FROM match_changes WHERE sport=?
                    ORDER BY observed_at DESC,id DESC LIMIT ?""",(args.sport,args.limit)).fetchall()
            else:
                rows=db.execute("""SELECT * FROM match_changes
                    ORDER BY observed_at DESC,id DESC LIMIT ?""",(args.limit,)).fetchall()
            print(json.dumps([dict(r) for r in rows],ensure_ascii=False,indent=2))
        elif args.command=="backfill":
            start=date.fromisoformat(args.from_date)
            end=date.fromisoformat(args.to_date)
            if start>end or (end-start).days>366:
                p.error("Invalid backfill date range (max 367 days)")
            current=start
            while current<=end and not client.date_access_denied:
                collect_day(client,db,args.sport,current,targets)
                current+=timedelta(days=1)
        elif args.command=="detail":
            detail(client,db,args.sport,args.id,args.extended,Path(args.output_dir),targets)
        else:
            event=get_match(db,args.sport,args.id)
            if not event:
                print("Match not found locally; run day or detail first")
                return 1
            print(json.dumps(local_history(db,args.sport,event["home_id"],event["away_id"],
                                           event["date_utc"],args.id),ensure_ascii=False,indent=2))
    except ValueError as exc:
        p.error(str(exc))
    finally:
        db.close()
    print(f"API requests this run: {client.used}/{client.budget}")
    if client.limits:
        print("Rate limits:",json.dumps(client.limits,ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
