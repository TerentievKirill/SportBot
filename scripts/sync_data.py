#!/usr/bin/env python3
"""SportBot v2: clean, provider-neutral sports ingestion.

No legacy tables. All commands share catalog_db.py and sportbot.sqlite3.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from catalog_db import init_catalog, utcnow
from scoped_ingest import import_target_fixture
from probe_api_sports import SPORTS, load_local_env

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "sportbot.sqlite3"
SPORTAPI_BASE = "https://sportapi.ai/api"
SPORTAPI_ENDPOINTS = {
    "football": "/fixtures/date/{date}",
    "hockey": "/hockey/games/date/{date}",
    "basketball": "/basketball/games/date/{date}",
}


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA journal_mode=WAL")
    init_catalog(db)
    return db


def flatten_name(item: object) -> str | None:
    if isinstance(item, dict):
        return str(item.get("name") or item.get("short") or "") or None
    return str(item) if item is not None else None


def flatten_id(item: object) -> str | None:
    if isinstance(item, dict):
        item = item.get("id")
    return str(item) if item is not None else None


def flatten_country(item: object) -> str | None:
    if isinstance(item,dict):
        return str(item.get("name") or item.get("code") or "") or None
    return str(item) if item is not None else None


def parse_api_sports(sport: str, item: dict) -> dict | None:
    fx = item.get("fixture") or item if sport == "football" else item
    league = item.get("league") or {}
    teams = item.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    status = item.get("fixture", {}).get("status") if sport == "football" else item.get("status")
    if isinstance(status, dict):
        status = status.get("short") or status.get("long")
    match_id = fx.get("id")
    if match_id is None:
        return None
    return {
        "provider": "api-sports", "sport": sport, "fixture_id": match_id,
        "kickoff": fx.get("date"), "status": str(status) if status else None,
        "league_id": league.get("id"), "league_name": flatten_name(league),
        "league_country": flatten_country(league.get("country") or
                                            item.get("country")),
        "home_id": flatten_id(home), "home_name": flatten_name(home),
        "away_id": flatten_id(away), "away_name": flatten_name(away),
        "season": str(league["season"]) if league.get("season") is not None else None,
    }


def parse_sportapi(sport: str, item: dict) -> dict | None:
    match_id = item.get("id")
    if match_id is None:
        return None
    if sport == "football":
        home, away = {"id": item.get("home_id"), "name": item.get("home_team")}, {
            "id": item.get("away_id"), "name": item.get("away_team")}
        league = {"id": item.get("league_id"), "name": item.get("league_name")}
    else:
        home, away = item.get("home") or {}, item.get("away") or {}
        league = item.get("league") or {}
    status = item.get("status")
    if isinstance(status, dict):
        status = status.get("short") or status.get("name")
    return {
        "provider": "sportapi", "sport": sport, "fixture_id": match_id,
        "kickoff": item.get("start") or item.get("kickoff_utc") or item.get("datetime") or item.get("date"),
        "status": str(status) if status is not None else None,
        "league_id": flatten_id(league), "league_name": flatten_name(league),
        "league_country": flatten_country(league.get("country") or
                                            item.get("league_country") or
                                            item.get("league_country_name") or
                                            item.get("country_name") or item.get("country")),
        "home_id": flatten_id(home), "home_name": flatten_name(home),
        "away_id": flatten_id(away), "away_name": flatten_name(away),
    }


class Api:
    def __init__(self, db: sqlite3.Connection, provider: str, budget: int,
                 delay: float, timeout: int, refresh: bool = False) -> None:
        self.db, self.provider, self.budget = db, provider, budget
        self.delay, self.timeout, self.refresh = delay, timeout, refresh
        self.used = 0
        self.last_call = 0.0
        self.blocked = False
        self.last_http_status = None

    def get(self, sport: str, endpoint: str, params: dict | None = None,
            ttl_hours: float = 20) -> dict | None:
        self.last_http_status = None
        params = params or {}
        key = json.dumps(params, sort_keys=True, separators=(",", ":"))
        row = self.db.execute("""
            SELECT payload,expires_at FROM provider_payloads
            WHERE provider=? AND sport=? AND endpoint=? AND cache_key=?
        """, (self.provider,sport,endpoint,key)).fetchone()
        if row and not self.refresh and (not row["expires_at"] or
            row["expires_at"] > utcnow()):
            print("  CACHE " + self.provider + " " + sport + " " + endpoint)
            return json.loads(row["payload"])
        if self.blocked or self.used >= self.budget:
            print("  SKIP request budget / provider temporarily blocked")
            return None
        since = time.monotonic()-self.last_call
        if since < self.delay:
            time.sleep(self.delay-since)
        self.last_call = time.monotonic()
        self.used += 1
        if self.provider == "api-sports":
            base, _ = SPORTS[sport]
            url = base+endpoint
            if params:
                url += "?" + urllib.parse.urlencode(params)
            headers = {"x-apisports-key":os.environ["API_SPORTS_KEY"],
                       "Accept":"application/json","User-Agent":"SportBot/1.0"}
        elif self.provider == "sportapi":
            url = SPORTAPI_BASE+endpoint
            headers = {"X-Api-Key":os.environ["SPORTAPI_KEY"],
                       "Accept":"application/json","User-Agent":"SportBot/1.0"}
        else:
            raise ValueError("Unsupported provider: " + self.provider)
        print("  API ["+str(self.used)+"/"+str(self.budget)+"] "+
              self.provider+" "+sport+" "+endpoint,flush=True)
        try:
            req = urllib.request.Request(url,headers=headers)
            with urllib.request.urlopen(req,timeout=self.timeout) as response:
                payload = json.load(response)
            if (self.provider == "api-sports" and payload.get("errors")) or (
                self.provider == "sportapi" and payload.get("success") is False):
                print("  PROVIDER ERROR: " +
                      str(payload.get("errors") or payload.get("error") or payload.get("message"))[:260])
                return None
            from datetime import timedelta
            expiration = (datetime.now(timezone.utc)+timedelta(
                hours=ttl_hours)).isoformat(timespec="seconds")
            self.db.execute("""
                INSERT INTO provider_payloads
                    (provider,sport,endpoint,cache_key,fetched_at,expires_at,payload)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(provider,sport,endpoint,cache_key)
                DO UPDATE SET fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at,payload=excluded.payload
            """,(self.provider,sport,endpoint,key,utcnow(),expiration,
                 json.dumps(payload,ensure_ascii=False)))
            self.db.commit()
            return payload
        except urllib.error.HTTPError as exc:
            self.last_http_status = exc.code
            if exc.code in (401,403,429):
                self.blocked = True
            print("  HTTP " + str(exc.code) + " " + str(exc.reason))
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            print("  NETWORK " + str(exc)[:250])
        return None


def ingest_schedule(db: sqlite3.Connection, provider: str, sport: str,
                    payload: dict) -> int:
    if provider == "api-sports":
        events = payload.get("response") or []
        parser = parse_api_sports
    else:
        events = payload.get("data") or []
        if isinstance(events, dict):
            events = events.get("fixtures") or events.get("games") or events.get("events") or []
        parser = parse_sportapi
    if not isinstance(events, list):
        raise ValueError("Unexpected schedule format")
    count = 0
    skipped = 0
    for item in events:
        if not isinstance(item,dict):
            continue
        parsed = parser(sport,item)
        if not parsed:
            continue
        outcome = import_target_fixture(db,**parsed)
        count += outcome.status in {"stored","linked"}
        skipped += outcome.status == "skipped"
    db.commit()
    print(f"  SCOPE {sport}: retained={count}, rejected={skipped} of {len(events)}",flush=True)
    return count


def get_sportapi_detail(db: sqlite3.Connection, api: Api, sport: str,
                        fixture_id: str, extended: bool) -> None:
    row = db.execute("""
        SELECT m.id,
          MAX(CASE WHEN p.position=1 THEN t2.external_id END) AS home_provider_id,
          MAX(CASE WHEN p.position=2 THEN t2.external_id END) AS away_provider_id,
          c2.external_id AS league_provider_id
        FROM match_external_ids x
        JOIN canonical_matches m ON m.id=x.match_id
        LEFT JOIN match_participants p ON p.match_id=m.id
        LEFT JOIN team_external_ids t2 ON t2.team_id=p.team_id AND t2.provider='sportapi'
        LEFT JOIN competition_external_ids c2 ON c2.competition_id=m.competition_id AND c2.provider='sportapi'
        WHERE x.provider='sportapi' AND x.sport=? AND x.external_id=?
        GROUP BY m.id
    """,(sport,str(fixture_id))).fetchone()
    if not row:
        raise ValueError("Unknown SportAPI fixture. Collect the date first.")
    match_id = row["id"]
    endpoints = [("fixture",f"/fixtures/{fixture_id}")]
    if sport == "football":
        for side in ("home","away"):
            team_id = row[side+"_provider_id"]
            if team_id:
                endpoints.append((side+"_team",f"/teams/{team_id}"))
                if extended:
                    endpoints.append((side+"_squad",f"/teams/{team_id}/squad"))
        if row["league_provider_id"]:
            endpoints.append(("standings",f"/standings/{row['league_provider_id']}"))
    for category,endpoint in endpoints:
        payload = api.get(sport,endpoint,ttl_hours=6)
        if payload is None:
            continue
        db.execute("""
            INSERT INTO match_snapshots(match_id,provider,category,fetched_at,payload)
            VALUES(?,?,?,?,?)
        """,(match_id,"sportapi",category,utcnow(),json.dumps(payload,ensure_ascii=False)))
    db.commit()



def get_sportapi_history(db: sqlite3.Connection, api: Api, sport: str,
                         fixture_id: str, last: int) -> None:
    if sport != "football":
        raise ValueError("Detailed historical stats currently available for football")
    row = db.execute("""
        SELECT m.kickoff_utc,
          MAX(CASE WHEN p.position=1 THEN t2.external_id END) AS home_provider_id,
          MAX(CASE WHEN p.position=2 THEN t2.external_id END) AS away_provider_id
        FROM match_external_ids x
        JOIN canonical_matches m ON m.id=x.match_id
        LEFT JOIN match_participants p ON p.match_id=m.id
        LEFT JOIN team_external_ids t2 ON t2.team_id=p.team_id AND t2.provider='sportapi'
        WHERE x.provider='sportapi' AND x.sport=? AND x.external_id=?
        GROUP BY m.id
    """,(sport,str(fixture_id))).fetchone()
    if not row:
        raise ValueError("Match not in the catalog; import calendar first")
    selected: dict[str,dict] = {}
    for side in ("home","away"):
        team_id=row[side+"_provider_id"]
        if not team_id:
            continue
        payload=api.get(sport,"/teams/"+str(team_id),ttl_hours=24)
        if not payload:
            continue
        matches=payload.get("matches") or []
        completed=[]
        for item in matches:
            if not isinstance(item,dict):
                continue
            status=item.get("status")
            if isinstance(status,dict):
                status=status.get("short")
            when=item.get("date") or item.get("kickoff_utc") or item.get("datetime")
            if status not in ("FT","AET","PEN") or not when:
                continue
            if str(when)[:10]>=str(row["kickoff_utc"])[:10]:
                continue
            completed.append(item)
        completed.sort(key=lambda x:str(x.get("date") or x.get("kickoff_utc") or ""),reverse=True)
        for item in completed[:last]:
            if item.get("id") is not None:
                selected[str(item["id"])]=item
    print("Historical fixtures selected: "+str(len(selected)))
    for previous_id,item in selected.items():
        previous=parse_sportapi(sport,item)
        if not previous:
            continue
        # Historical matches must obey the *same* admission policy. Otherwise
        # asking for a match history would silently recreate the junk catalog.
        outcome=import_target_fixture(db,**previous)
        if outcome.status=="skipped":
            print("  SKIP historical fixture "+previous_id+": "+outcome.reason)
            continue
        if api.used>=api.budget or api.blocked:
            print("  STOP: daily/per-run budget")
            break
        payload=api.get(sport,"/fixtures/"+previous_id+"/stats",ttl_hours=168)
        if payload is None:
            continue
        db.execute("""
            INSERT INTO match_snapshots(match_id,provider,category,fetched_at,payload)
            VALUES(?,?,?,?,?)
        """,(outcome.match_id,"sportapi","statistics",utcnow(),
             json.dumps(payload,ensure_ascii=False)))
        db.commit()
    print("Historical API requests used: "+str(api.used))

def main() -> int:
    p = argparse.ArgumentParser(description="Fresh SportBot data sync (one canonical DB)")
    p.add_argument("--db",default=str(DB))
    p.add_argument("--provider",choices=["api-sports","sportapi"],default="sportapi")
    p.add_argument("--max-requests",type=int,default=20)
    p.add_argument("--delay",type=float,default=2)
    p.add_argument("--timeout",type=int,default=20)
    sub = p.add_subparsers(dest="action",required=True)
    sub.add_parser("init")
    day = sub.add_parser("day")
    day.add_argument("--date",default=date.today().isoformat())
    day.add_argument("--sports",nargs="+")
    day.add_argument("--refresh",action="store_true")
    month = sub.add_parser("month")
    month.add_argument("--month",required=True)
    month.add_argument("--sports",nargs="+")
    month.add_argument("--refresh",action="store_true")
    window = sub.add_parser("range")
    window.add_argument("--from-date",default=date.today().isoformat())
    window.add_argument("--days",type=int,default=7)
    window.add_argument("--sports",nargs="+")
    window.add_argument("--refresh",action="store_true")
    detail = sub.add_parser("detail")
    detail.add_argument("--sport",required=True)
    detail.add_argument("--id",required=True)
    detail.add_argument("--extended",action="store_true")
    detail.add_argument("--refresh",action="store_true")
    history = sub.add_parser("history")
    history.add_argument("--sport",required=True)
    history.add_argument("--id",required=True)
    history.add_argument("--last",type=int,default=4)
    history.add_argument("--refresh",action="store_true")
    args = p.parse_args()
    try:
        db = open_db(Path(args.db))
        if args.action == "init":
            print("Initialized clean SportBot schema: " + args.db)
            return 0
        if args.max_requests < 0 or args.delay < 0:
            raise ValueError("Budget and delay must not be negative")
        if args.action == "month" and args.provider != "sportapi":
            raise ValueError("Monthly calendar is supported via SportAPI; use day for API-Sports")
        load_local_env()
        key = "API_SPORTS_KEY" if args.provider == "api-sports" else "SPORTAPI_KEY"
        if not os.environ.get(key):
            raise ValueError("Missing key in .env: " + key)
        api = Api(db,args.provider,args.max_requests,args.delay,args.timeout,
                  getattr(args,"refresh",False))
        if args.action in ("detail","history"):
            if args.provider != "sportapi":
                raise ValueError("Detail/history currently implemented for SportAPI.ai only")
            if args.action == "detail":
                get_sportapi_detail(db,api,args.sport,args.id,args.extended)
            else:
                get_sportapi_history(db,api,args.sport,args.id,args.last)
        else:
            if args.action == "day":
                dates = [date.fromisoformat(args.date)]
            elif args.action == "range":
                if not 1 <= args.days <= 31:
                    raise ValueError("--days must be 1..31")
                start = date.fromisoformat(args.from_date)
                dates = [start+timedelta(days=n) for n in range(args.days)]
            else:
                start = date.fromisoformat(args.month+"-01")
                following = date(start.year+1,1,1) if start.month == 12 else date(start.year,start.month+1,1)
                dates = [start+timedelta(days=n) for n in range((following-start).days)]
            supported = list(SPORTS) if args.provider == "api-sports" else list(SPORTAPI_ENDPOINTS)
            selected = args.sports or supported
            if not set(selected).issubset(supported):
                raise ValueError("Supported sports: "+", ".join(supported))
            for day_value in dates:
                for sport in selected:
                    if api.used >= api.budget or api.blocked:
                        break
                    if args.provider == "api-sports":
                        endpoint = "/fixtures" if sport == "football" else "/games"
                        params = {"date":day_value.isoformat()}
                    else:
                        endpoint = SPORTAPI_ENDPOINTS[sport].format(date=day_value.isoformat())
                        params = {}
                    response = api.get(sport,endpoint,params)
                    if response is not None:
                        count = ingest_schedule(db,args.provider,sport,response)
                        print("  STORED "+str(count)+" "+sport+" events")
                if api.used >= api.budget or api.blocked:
                    break
        print("API calls this run: " + str(api.used))
        print("Database: " + str(args.db))
        db.close()
        return 0
    except (ValueError,sqlite3.Error,OSError) as exc:
        print("ERROR: " + str(exc),file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
