#!/usr/bin/env python3
"""Optional SportsEvents24 discovery (never bypass customer scope)."""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
import time
from datetime import date,timedelta
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode
from urllib.request import Request,urlopen

from catalog_db import utcnow
from scoped_ingest import import_target_fixture
from sync_data import open_db

BASE="https://sportsevents24.com/api/v1"
DB=Path(__file__).resolve().parent.parent/"data"/"sportbot.sqlite3"
SPORT_IDS={"football":1,"basketball":2,"hockey":3,"volleyball":4}


def fetch(path: str, params: dict, timeout: int) -> dict:
    req=Request(BASE+path+("?" + urlencode(params) if params else ""),
                headers={"Accept":"application/json","User-Agent":"SportBot/1.0"})
    with urlopen(req,timeout=timeout) as response:
        result=json.load(response)
    if not isinstance(result,dict) or result.get("error"):
        raise ValueError(str(result.get("error") if isinstance(result,dict) else "Invalid response"))
    return result


def main() -> int:
    p=argparse.ArgumentParser(description="SportsEvents24 -> canonical SportBot SQLite")
    p.add_argument("--db",default=str(DB))
    p.add_argument("--timeout",type=int,default=20)
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("account")
    for action in ("events","tournaments"):
        x=sub.add_parser(action)
        scope=x.add_mutually_exclusive_group(required=True)
        scope.add_argument("--country")
        scope.add_argument("--tournament-id",type=int)
        x.add_argument("--sport",choices=list(SPORT_IDS))
        x.add_argument("--max-pages",type=int,default=1)
        x.add_argument("--limit",type=int,default=100)
        x.add_argument("--refresh",action="store_true")
        if action=="events":
            x.add_argument("--from-date",default=date.today().isoformat())
            x.add_argument("--to-date",default=(date.today()+timedelta(days=7)).isoformat())
    args=p.parse_args()
    try:
        if args.action=="account":
            print(json.dumps(fetch("/account",{},args.timeout),ensure_ascii=False,indent=2))
            return 0
        if args.country and not args.sport:
            raise ValueError("--sport required with --country")
        if not 1<=args.max_pages<=20 or not 1<=args.limit<=100:
            raise ValueError("--max-pages must be 1..20, --limit 1..100")
        params={"limit":args.limit}
        if args.tournament_id:
            params["tournament_id"]=args.tournament_id
        else:
            params.update({"country":args.country.upper(),
                           "sport_id":SPORT_IDS[args.sport]})
        if args.action=="events":
            params.update({"from":args.from_date,"to":args.to_date})
        db=open_db(Path(args.db))
        total=0
        for page in range(args.max_pages):
            key=json.dumps(params,sort_keys=True,separators=(",",":"))
            row=db.execute("""
                SELECT payload FROM provider_payloads WHERE provider='sportsevents24'
                  AND sport=? AND endpoint=? AND cache_key=?
            """,(args.sport or "unknown",args.action,key)).fetchone()
            if row and not args.refresh:
                payload=json.loads(row["payload"])
                print("CACHE page "+str(page+1))
            else:
                payload=fetch("/"+args.action,params,args.timeout)
                db.execute("""
                    INSERT INTO provider_payloads
                        (provider,sport,endpoint,cache_key,fetched_at,expires_at,payload)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(provider,sport,endpoint,cache_key)
                    DO UPDATE SET fetched_at=excluded.fetched_at,payload=excluded.payload
                """,("sportsevents24",args.sport or "unknown",args.action,key,
                     utcnow(),None,json.dumps(payload,ensure_ascii=False)))
            events=payload.get("data") or []
            count=0
            for item in events:
                if not isinstance(item,dict) or item.get("id") is None:
                    continue
                sport=args.sport or next((label for label,n in SPORT_IDS.items()
                                          if item.get("sportId")==n),None)
                if not sport:
                    continue
                if args.action=="tournaments":
                    # Tournament listings are discovery metadata, not a reason
                    # to create unrelated canonical competitions.
                    count+=1
                    continue
                home=item.get("teamHome")
                away=item.get("teamAway")
                outcome=import_target_fixture(
                    db,provider="sportsevents24",sport=sport,fixture_id=item["id"],
                    kickoff=item.get("startsAt"),status=item.get("category"),
                    league_id=item.get("tournamentId"),
                    league_name=item.get("tournament"),
                    league_country=item.get("country") or args.country,
                    home_id=item.get("teamHomeId") or (
                        home.get("id") if isinstance(home,dict) else None),
                    home_name=(home.get("name") if isinstance(home,dict) else home),
                    away_id=item.get("teamAwayId") or (
                        away.get("id") if isinstance(away,dict) else None),
                    away_name=(away.get("name") if isinstance(away,dict) else away))
                count+=outcome.status in ("stored","linked")
            db.commit()
            total+=count
            print("Saved "+str(count)+" "+args.action+" objects")
            next_cursor=payload.get("nextCursor")
            if not next_cursor:
                break
            params["cursor"]=next_cursor
            if page+1<args.max_pages:
                time.sleep(7)
        print("Total saved: "+str(total))
        db.close()
        return 0
    except (HTTPError,URLError,ValueError,sqlite3.Error,OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
