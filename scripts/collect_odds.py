#!/usr/bin/env python3
"""Collect entire pre-match betting lines, in bulk where the vendor supports it.

Examples (Windows PowerShell):
  python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01
  python scripts/collect_odds.py --provider api-sports --sport hockey --league 57 --season 2026
  python scripts/collect_odds.py --provider the-odds-api --league soccer_epl
  python scripts/collect_odds.py --provider odds-api-io --sport football --league england-premier-league --bookmakers Bet365,Unibet
  python scripts/collect_odds.py --provider odds-api-io --sport football --event-ids 123,456 --bookmakers Bet365,Unibet
  python scripts/collect_odds.py list --sport football

The API-Sports and Odds-API.io modes request ALL bookmaker markets by default.
The Odds API can bulk-fetch featured markets only; other markets are per event.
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
from pathlib import Path

from catalog_db import init_catalog
from odds_store import init_odds, link_verified_event, save_event
from probe_api_sports import SPORTS, load_local_env

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "sportbot.sqlite3"
BASE = {
    "the-odds-api": "https://api.the-odds-api.com/v4",
    "odds-api-io": "https://api.odds-api.io/v3",
}


def sport_for_the_odds_api(league: str) -> str:
    if league.startswith("soccer_"):
        return "football"
    if league.startswith("icehockey_"):
        return "hockey"
    if league.startswith("basketball_"):
        return "basketball"
    if league.startswith("tennis_"):
        return "tennis"
    if league.startswith("volleyball_"):
        return "volleyball"
    raise ValueError("Cannot derive sport from The Odds API league: specify --sport")


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True,exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    init_catalog(db)
    init_odds(db)
    return db


class ApiClient:
    def __init__(self, provider: str, key: str, max_requests: int,
                 delay: float, timeout: int) -> None:
        self.provider = provider
        self.key = key
        self.max_requests = max_requests
        self.delay = delay
        self.timeout = timeout
        self.used = 0
        self.last = 0.0

    def get(self, sport: str, path: str, params: dict) -> object:
        if self.used >= self.max_requests:
            raise RuntimeError("Request budget reached; run again to continue")
        since = time.monotonic()-self.last
        if since < self.delay:
            time.sleep(self.delay-since)
        if self.provider == "api-sports":
            base = SPORTS[sport][0]
            headers = {"x-apisports-key":self.key}
        elif self.provider == "the-odds-api":
            base = BASE[self.provider]
            headers = {"x-api-key":self.key}
        else:
            base = BASE[self.provider]
            headers = {}
            params = {**params,"apiKey":self.key}
        url = base + path + "?" + urllib.parse.urlencode(params)
        headers.update({"Accept":"application/json", "Accept-Encoding":"gzip",
                        "User-Agent":"SportBot/1.0"})
        self.last = time.monotonic()
        self.used += 1
        # Never log the URL, which contains the Odds-API.io key.
        print(f"  API [{self.used}/{self.max_requests}] {self.provider} {sport} {path}",flush=True)
        request = urllib.request.Request(url,headers=headers)
        try:
            with urllib.request.urlopen(request,timeout=self.timeout) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    body = gzip.decompress(body)
                result = json.loads(body)
                if self.provider == "the-odds-api":
                    print("    credits remaining: "+str(response.headers.get("x-requests-remaining","?")))
                elif self.provider == "api-sports":
                    print("    daily remaining: "+str(response.headers.get("x-ratelimit-requests-remaining","?")))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{self.provider}: HTTP {exc.code} {exc.reason}") from None
        if self.provider == "api-sports" and isinstance(result,dict) and result.get("errors"):
            raise RuntimeError("API-Sports error: "+str(result["errors"])[:240])
        if isinstance(result,dict) and result.get("error"):
            raise RuntimeError(self.provider+" error: "+str(result["error"])[:240])
        return result


def ingest(db: sqlite3.Connection, provider: str, sport: str, events: list[dict]) -> tuple[int,int]:
    stored = quotes = 0
    for event in events:
        if not isinstance(event,dict):
            continue
        external_id, _, count = save_event(db,provider,sport,event)
        stored += 1
        quotes += count
        print(f"    SAVED event={external_id} prices={count}",flush=True)
    db.commit()
    return stored,quotes


def _events(payload: object, provider: str) -> list[dict]:
    if isinstance(payload,list):
        return [x for x in payload if isinstance(x,dict)]
    if isinstance(payload,dict):
        if provider == "api-sports":
            result = payload.get("response") or []
        else:
            if payload.get("id") is not None:
                return [payload]
            result = payload.get("data") or payload.get("events") or payload.get("response") or []
        if isinstance(result,list):
            return [x for x in result if isinstance(x,dict)]
        if isinstance(result,dict):
            inner = result.get("events") or result.get("data") or []
            if isinstance(inner,list):
                return [x for x in inner if isinstance(x,dict)]
            if result.get("id") is not None:
                return [result]
    raise ValueError(f"Unexpected {provider} events response format")


def collect_api_sports(db: sqlite3.Connection, api: ApiClient, sport: str,
                       match: str | None, league: str | None, season: str | None,
                       day: str | None, start_page: int = 1) -> tuple[int,int]:
    if day and sport != "football":
        raise ValueError("API-Sports date-based bulk odds exist only for football")
    if not (match or (league and season) or day):
        raise ValueError("API-Sports needs --date (football), --match or --league + --season")
    params = ({"fixture" if sport == "football" else "game":match} if match else
              {"date":day} if day else {"league":league,"season":season})
    pages = start_page
    count = quotes = 0
    page = start_page
    while page <= pages:
        if api.used >= api.max_requests:
            print(f"  PAUSED: resume with --start-page {page}")
            break
        query = {**params,"page":page} if sport == "football" else params
        payload = api.get(sport,"/odds",query)
        if not isinstance(payload,dict):
            raise ValueError("Expected API-Sports JSON object")
        found,priced = ingest(db,"api-sports",sport,_events(payload,"api-sports"))
        count += found
        quotes += priced
        if sport != "football":
            break
        paging = payload.get("paging") or {}
        pages = max(1,int(paging.get("total") or 1))
        if page == start_page:
            print(f"    total pages: {pages}; each API-Sports page has at most 10 fixtures")
        page += 1
    return count,quotes


def collect_the_odds_api(db: sqlite3.Connection, api: ApiClient, sport: str,
                         league: str, event_id: str | None,
                         markets: str, regions: str,
                         all_markets: bool = False) -> tuple[int,int]:
    # One sport-key request fetches the whole current round. Extra markets
    # require an explicit single-event request according to the vendor.
    params = {"regions":regions,"markets":markets,"oddsFormat":"decimal"}
    if event_id:
        path = f"/sports/{urllib.parse.quote(league)}/events/{urllib.parse.quote(event_id)}/odds"
        if all_markets:
            available = api.get(sport,path.rsplit("/",1)[0]+"/markets",{"regions":regions})
            if not isinstance(available,dict):
                raise ValueError("Unexpected The Odds API market discovery response")
            keys = sorted({item["key"] for book in available.get("bookmakers",[])
                           for item in book.get("markets",[])
                           if isinstance(item,dict) and item.get("key")})
            if not keys:
                print("    No markets currently offered for this event")
                return 0,0
            params["markets"] = ",".join(keys)
            print(f"    DISCOVERED {len(keys)} markets (potential paid credits: up to {len(keys) * len(regions.split(','))})")
    else:
        if not set(markets.split(",")).issubset({"h2h","spreads","totals","outrights"}):
            raise ValueError("Bulk API only supports h2h,spreads,totals,outrights; add --event-id")
        path = f"/sports/{urllib.parse.quote(league)}/odds"
    result = api.get(sport,path,params)
    return ingest(db,"the-odds-api",sport,_events(result,"the-odds-api"))


def collect_odds_api_io(db: sqlite3.Connection, api: ApiClient, sport: str,
                        league: str | None, ids: str | None,
                        bookmakers: str, markets: str | None) -> tuple[int,int]:
    if not bookmakers:
        raise ValueError("Odds-API.io requires --bookmakers (selected books on your plan)")
    if ids:
        event_ids = [x.strip() for x in ids.split(",") if x.strip()]
    else:
        params = {"sport":sport,"status":"pending"}
        if league:
            params["league"] = league
        found = _events(api.get(sport,"/events",params),"odds-api-io")
        event_ids = [str(x["id"]) for x in found if x.get("id") is not None]
        print(f"    DISCOVERED {len(event_ids)} upcoming events")
    count = quotes = 0
    for start in range(0,len(event_ids),10):
        if api.used >= api.max_requests:
            print("  PAUSED: remaining IDs (pass to --event-ids): "+",".join(event_ids[start:]))
            break
        params = {"eventIds":",".join(event_ids[start:start+10]),"bookmakers":bookmakers}
        if markets:
            params["markets"] = markets
        result = api.get(sport,"/odds/multi",params)
        found,priced = ingest(db,"odds-api-io",sport,_events(result,"odds-api-io"))
        count += found
        quotes += priced
    return count,quotes


def show(db: sqlite3.Connection, sport: str | None, limit: int) -> None:
    rows = db.execute("""
        SELECT o.provider,o.sport,o.external_id,o.match_id,o.home_name,o.away_name,
               o.kickoff_utc,MAX(s.fetched_at) AS last_fetched_at,
               COUNT(DISTINCT s.id) AS snapshots,COUNT(q.id) AS prices
        FROM odds_events o LEFT JOIN odds_snapshots s
          ON s.provider=o.provider AND s.sport=o.sport AND s.external_id=o.external_id
        LEFT JOIN odds_quotes q ON q.snapshot_id=s.id
        WHERE (? IS NULL OR o.sport=?)
        GROUP BY o.provider,o.sport,o.external_id
        ORDER BY last_fetched_at DESC LIMIT ?
    """,(sport,sport,limit))
    print(json.dumps([dict(row) for row in rows],ensure_ascii=False,indent=2))


def show_quotes(db: sqlite3.Connection, provider: str, sport: str,
                event_id: str, limit: int) -> None:
    event = db.execute("""
        SELECT * FROM odds_events WHERE provider=? AND sport=? AND external_id=?
    """,(provider,sport,event_id)).fetchone()
    if event is None:
        raise ValueError("No such odds event")
    latest = db.execute("""
        SELECT id,fetched_at FROM odds_snapshots
        WHERE provider=? AND sport=? AND external_id=?
        ORDER BY id DESC LIMIT 1
    """,(provider,sport,event_id)).fetchone()
    quotes = [dict(row) for row in db.execute("""
        SELECT bookmaker_name,market_name,outcome_name,line,price,source_updated_at
        FROM odds_quotes WHERE snapshot_id=? ORDER BY bookmaker_name,market_name,id LIMIT ?
    """,(latest["id"],limit))]
    print(json.dumps({"event":dict(event),"last_fetched_at":latest["fetched_at"],
                      "quotes":quotes},ensure_ascii=False,indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="Bulk bookmaker odds collector + SQLite history")
    parser.add_argument("action",nargs="?",choices=["collect","list","quotes","link"],default="collect")
    parser.add_argument("--db",default=str(DEFAULT_DB))
    parser.add_argument("--provider",choices=["api-sports","the-odds-api","odds-api-io"])
    parser.add_argument("--sport",choices=[*SPORTS,"tennis"])
    parser.add_argument("--date",help="API-Sports football YYYY-MM-DD")
    parser.add_argument("--league",help="API-Sports league ID or aggregator league slug")
    parser.add_argument("--season",help="API-Sports season label for league query")
    parser.add_argument("--match",help="API-Sports fixture/game ID")
    parser.add_argument("--start-page",type=int,default=1,
                        help="API-Sports football: resume pagination here")
    parser.add_argument("--event-id",help="The Odds API extra markets for one event")
    parser.add_argument("--all-markets",action="store_true",
                        help="The Odds API: discover every available market for --event-id (costs extra credits)")
    parser.add_argument("--event-ids",help="Odds-API.io comma-separated IDs (skips discovery)")
    parser.add_argument("--markets",help="The Odds API default h2h,spreads,totals; other providers default ALL")
    parser.add_argument("--regions",default="eu",help="The Odds API bookmaker region")
    parser.add_argument("--bookmakers",help="Required for Odds-API.io, comma-separated")
    parser.add_argument("--max-requests",type=int,default=100)
    parser.add_argument("--delay",type=float,default=7.0,help="Seconds between API requests")
    parser.add_argument("--timeout",type=int,default=30)
    parser.add_argument("--limit",type=int,default=30,help="List/quotes output size; increase for full lines")
    parser.add_argument("--canonical-match-id",type=int,help="Verified manual link target")
    parser.add_argument("--dry-run",action="store_true",help="Print plan; do not spend credits or alter DB")
    args = parser.parse_args()
    try:
        if args.max_requests < 1 or args.delay < 0 or args.timeout < 1 or args.start_page < 1:
            raise ValueError("Invalid budget, delay or timeout")
        if args.action == "collect":
            if not args.provider:
                raise ValueError("Choose --provider")
            sport = args.sport or (sport_for_the_odds_api(args.league)
                                   if args.provider == "the-odds-api" and args.league else None)
            if not sport:
                raise ValueError("Choose --sport")
            if args.provider == "api-sports" and sport not in SPORTS:
                raise ValueError("API-Sports tennis is not integrated")
            if args.provider == "the-odds-api" and not args.league:
                raise ValueError("The Odds API needs its --league key, e.g. soccer_epl")
            if args.all_markets and (args.provider != "the-odds-api" or not args.event_id):
                raise ValueError("--all-markets requires --provider the-odds-api and --event-id")
            print(f"Provider: {args.provider}; sport: {sport}; max requests: {args.max_requests}")
            if args.provider == "the-odds-api":
                print("Bulk: entire current round, h2h/spreads/totals; extra markets per event")
            elif args.provider == "odds-api-io":
                print("Bulk: discovery plus 10 events per odds request; no market filter = ALL")
            else:
                print("Bulk: date/league for football (10/page); league-season for other sports")
            if args.dry_run:
                print("DRY RUN: no network requests, keys or database changes")
                return 0
            load_local_env()
            key_name = {"api-sports":"API_SPORTS_KEY",
                        "the-odds-api":"THE_ODDS_API_KEY",
                        "odds-api-io":"ODDS_API_IO_KEY"}[args.provider]
            key = os.environ.get(key_name, "").strip()
            if args.provider == "odds-api-io" and (not key or key.lower().startswith("your_")):
                print("SKIP: Odds-API.io disabled (ODDS_API_IO_KEY is empty or a placeholder); "
                      "no API requests made")
                return 0
            if not key or key.lower().startswith("your_"):
                raise ValueError("Missing "+key_name+" in .env")
            if args.provider == "odds-api-io" and not args.bookmakers:
                raise ValueError("Odds-API.io needs --bookmakers, e.g. Bet365,Unibet")
            with open_db(Path(args.db)) as db:
                api = ApiClient(args.provider,key,args.max_requests,args.delay,args.timeout)
                if args.provider == "api-sports":
                    result = collect_api_sports(db,api,sport,args.match,args.league,args.season,
                                                args.date,args.start_page)
                elif args.provider == "the-odds-api":
                    result = collect_the_odds_api(db,api,sport,args.league,args.event_id,
                                                  args.markets or "h2h,spreads,totals",args.regions,
                                                  args.all_markets)
                else:
                    result = collect_odds_api_io(db,api,sport,args.league,args.event_ids,
                                                 args.bookmakers,args.markets)
            print(f"TOTAL: {result[0]} odds event snapshots, {result[1]} prices, {api.used} API calls")
        elif args.action == "list":
            with open_db(Path(args.db)) as db:
                show(db,args.sport,max(1,args.limit))
        elif args.action == "quotes":
            if not (args.provider and args.sport and args.event_id):
                raise ValueError("quotes needs --provider --sport --event-id")
            with open_db(Path(args.db)) as db:
                show_quotes(db,args.provider,args.sport,args.event_id,max(1,args.limit))
        else:
            if not (args.provider and args.sport and args.event_id and args.canonical_match_id):
                raise ValueError("link needs --provider --sport --event-id --canonical-match-id")
            with open_db(Path(args.db)) as db:
                link_verified_event(db,args.provider,args.sport,args.event_id,args.canonical_match_id)
            print("Verified odds event linked to canonical match")
        return 0
    except (ValueError,RuntimeError,sqlite3.Error,urllib.error.URLError,OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
