#!/usr/bin/env python3
"""Offline match discovery and evidence-based cards from collect_sports.py SQLite.

No network requests. A missing field is marked missing, never invented.

Examples (Windows PowerShell):
  python scripts/match_card.py search --team Chelsea --sport football
  python scripts/match_card.py search --team челси --sport football
  python scripts/match_card.py search --team Bulls --sport basketball
  python scripts/match_card.py card --sport football --id 1649502
  python scripts/match_card.py card --sport basketball --id 519816
"""
from __future__ import annotations

import argparse
import difflib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parent.parent
DB_DEFAULT=ROOT/"data"/"sportbot.sqlite3"
ALIASES={
    "челси":"chelsea","реал":"real madrid","реал мадрид":"real madrid",
    "арсенал":"arsenal","ливерпуль":"liverpool","манчестер сити":"manchester city",
    "манчестер юнайтед":"manchester united","барселона":"barcelona",
    "бавария":"bayern munich","ювентус":"juventus","милан":"ac milan",
    "интер":"inter","псж":"paris saint germain","атлетико":"atletico madrid",
    "буллз":"chicago bulls","лейкерс":"los angeles lakers",
}
FINISHED={"FT","AET","PEN"}


def json_text(x: object) -> str:
    return json.dumps(x,ensure_ascii=False,indent=2)


def normalize(value: str) -> str:
    import re
    result=value.casefold().replace("ё","е")
    return re.sub(r"[^\w]+"," ",result,flags=re.UNICODE).strip()


def team_matches(name: str, query: str) -> bool:
    n,q=normalize(name),normalize(query)
    translated=ALIASES.get(q,q)
    if q in n or translated in n:
        return True
    return difflib.SequenceMatcher(None,n,translated).ratio()>=0.78


def open_db(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"Database not found: {path}. Run collect_sports.py day/sync first.")
    db=sqlite3.connect(f"file:{path.as_posix()}?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    return db


def cached(db: sqlite3.Connection,sport: str,endpoint: str,params: dict) -> dict | None:
    key=json.dumps(params,sort_keys=True,separators=(",",":"))
    row=db.execute("""SELECT payload,fetched_at,expires_at FROM api_cache
        WHERE sport=? AND endpoint=? AND params=?""",(sport,endpoint,key)).fetchone()
    if not row:
        return None
    payload=json.loads(row["payload"])
    return {
        "response":payload.get("response"),
        "fetched_at":datetime.fromtimestamp(row["fetched_at"],timezone.utc).isoformat(),
        "expired":row["expires_at"]<datetime.now(timezone.utc).timestamp(),
        "errors":payload.get("errors"),
    }


def previous_games(db: sqlite3.Connection,sport: str,team_id: int | None,
                   kickoff: str | None,current_id: int) -> list[dict]:
    if not team_id:
        return []
    rows=db.execute("""SELECT id,date_utc,league_name,home_name,away_name,
         status,raw_json FROM matches WHERE sport=? AND id<>? AND date_utc<?
         AND (home_id=? OR away_id=?) ORDER BY date_utc DESC LIMIT 400""",
        (sport,current_id,kickoff or "9999",team_id,team_id)).fetchall()
    result=[]
    for r in rows:
        if r["status"] not in FINISHED:
            continue
        item=json.loads(r["raw_json"])
        result.append({
            "id":r["id"],"date_utc":r["date_utc"],"league":r["league_name"],
            "home":r["home_name"],"away":r["away_name"],
            "score":item.get("goals") if sport=="football" else item.get("scores"),
        })
        if len(result)==4:
            break
    return result


def summarize_odds(payload: dict | None) -> dict | None:
    if not payload or not payload.get("response"):
        return None
    response=payload["response"]
    if not isinstance(response,list):
        return None
    bookmakers=[]
    for item in response:
        for bookmaker in item.get("bookmakers",[]) or []:
            bets=bookmaker.get("bets") or []
            bookmakers.append({
                "name":bookmaker.get("name"),
                "markets":len(bets),
                "examples":[{
                    "market":bet.get("name"),
                    "outcomes":(bet.get("values") or [])[:5],
                } for bet in bets[:3]],
            })
    return {
        "bookmaker_count":len(bookmakers),
        "bookmakers":bookmakers[:20],
        "fetched_at":payload.get("fetched_at"),
        "expired":payload.get("expired"),
        "note":"Only sample markets displayed; full raw odds remain in collector cache.",
    }



def sportapi_detail(db: sqlite3.Connection, match_id: int, home_id: str | None,
                    away_id: str | None, league_id: str | None) -> dict:
    """Read previously fetched SportAPI.ai details; never make network calls."""
    table=db.execute("""SELECT name FROM sqlite_master
        WHERE type='table' AND name='sportapi_detail_cache'""").fetchone()
    if not table:
        return {}
    endpoints={"fixture":f"/fixtures/{match_id}"}
    if home_id:
        endpoints["home_team"]=f"/teams/{home_id}"
        endpoints["home_squad"]=f"/teams/{home_id}/squad"
    if away_id:
        endpoints["away_team"]=f"/teams/{away_id}"
        endpoints["away_squad"]=f"/teams/{away_id}/squad"
    if league_id:
        endpoints["standings"]=f"/standings/{league_id}"
    found={}
    for label,endpoint in endpoints.items():
        row=db.execute("SELECT payload,fetched_at FROM sportapi_detail_cache WHERE endpoint=?",
                       (endpoint,)).fetchone()
        if row:
            found[label]={"data":json.loads(row["payload"]),
                          "fetched_at":row["fetched_at"]}
    return found


def sportapi_last4(team_response: dict | None, before: str | None) -> list[dict]:
    """Completed fixtures only; unrecognized statuses are deliberately excluded."""
    if not isinstance(team_response,dict):
        return []
    candidates=team_response.get("matches")
    if not isinstance(candidates,list):
        return []
    finished={"FT","AET","PEN","Finished","finished","completed","Complete"}
    result=[]
    for item in candidates:
        if not isinstance(item,dict):
            continue
        status=item.get("status")
        if isinstance(status,dict):
            status=status.get("short") or status.get("name")
        if status not in finished:
            continue
        kickoff=item.get("date") or item.get("date_utc") or item.get("start_time")
        if before and kickoff and str(kickoff)>=before:
            continue
        result.append(item)
    result.sort(key=lambda x:str(x.get("date") or x.get("date_utc") or
                                 x.get("start_time") or ""),reverse=True)
    return result[:4]



def attach_sportapi_history_stats(db: sqlite3.Connection, matches: list[dict]) -> int:
    """Add cached per-fixture statistics to prior matches; return available count."""
    present=0
    for match in matches:
        match_id=match.get("id")
        if match_id is None:
            continue
        table=db.execute("""SELECT name FROM sqlite_master
            WHERE type='table' AND name='sportapi_detail_cache'""").fetchone()
        if not table:
            break
        row=db.execute("SELECT payload,fetched_at FROM sportapi_detail_cache WHERE endpoint=?",
                       (f"/fixtures/{match_id}/stats",)).fetchone()
        if not row:
            match["statistics_available"]=False
            continue
        payload=json.loads(row["payload"])
        match["statistics_available"]=bool(payload.get("success",True))
        match["statistics"]=payload.get("data",payload.get("stats"))
        if match["statistics"] is None:
            # Some SportAPI responses wrap the fixture/team stats under another key.
            match["statistics"]={k:v for k,v in payload.items() if k!="success"}
        match["statistics_fetched_at"]=row["fetched_at"]
        if match["statistics_available"] and match["statistics"]:
            present+=1
    return present


def card(db: sqlite3.Connection,sport: str,match_id: int) -> dict:
    row=db.execute("SELECT * FROM matches WHERE sport=? AND id=?",(sport,match_id)).fetchone()
    if not row:
        raise ValueError(f"Match {sport}/{match_id} not found. Load its day first.")
    item=json.loads(row["raw_json"])
    home_id,away_id=row["home_id"],row["away_id"]
    kickoff=row["date_utc"]
    path="/fixtures" if sport=="football" else "/games"
    detail=cached(db,sport,path,{"id":match_id})
    if detail and detail.get("response"):
        item=detail["response"][0]
    if sport=="football":
        injuries=cached(db,sport,"/injuries",{"fixture":match_id})
        predictions=cached(db,sport,"/predictions",{"fixture":match_id})
        odds=cached(db,sport,"/odds",{"fixture":match_id})
        h2h=cached(db,sport,"/fixtures/headtohead",{"h2h":f"{home_id}-{away_id}"}) if home_id and away_id else None
        stats=item.get("statistics")
        players=item.get("players")
        lineups=item.get("lineups")
    else:
        injuries=predictions=h2h=None
        odds=cached(db,sport,"/odds",{"game":match_id})
        stats_payload=cached(db,sport,"/games/statistics/teams",{"id":match_id}) if sport=="basketball" else None
        stats=stats_payload.get("response") if stats_payload else None
        players_payload=cached(db,sport,"/games/statistics/players",{"id":match_id}) if sport=="basketball" else None
        players=players_payload.get("response") if players_payload else None
        lineups=None
    home_last=previous_games(db,sport,home_id,kickoff,match_id)
    away_last=previous_games(db,sport,away_id,kickoff,match_id)
    availability={
        "match":True,"detailed_match":bool(detail and detail.get("response")),
        "team_statistics":bool(stats),"player_statistics":bool(players),
        "lineups":bool(lineups),"injuries":bool(injuries and injuries.get("response")),
        "predictions":bool(predictions and predictions.get("response")),
        "odds":bool(odds and odds.get("response")),
        "home_last4_complete":len(home_last)==4,
        "away_last4_complete":len(away_last)==4,
    }
    return {
        "sport":sport,"match_id":match_id,"league":row["league_name"],
        "season":row["season"],"kickoff_utc":kickoff,
        "status":row["status"],"target_competition":bool(row["target"]),
        "teams":{"home":{"id":home_id,"name":row["home_name"]},
                 "away":{"id":away_id,"name":row["away_name"]}},
        "score":item.get("goals") if sport=="football" else item.get("scores"),
        "home_last4":home_last,"away_last4":away_last,
        "head_to_head":(h2h or {}).get("response") if h2h else None,
        "team_statistics":stats,"player_statistics":players,
        "lineups":lineups,
        "injuries":(injuries or {}).get("response") if injuries else None,
        "predictions":(predictions or {}).get("response") if predictions else None,
        "odds_summary":summarize_odds(odds),
        "availability":availability,
        "missing_data":[key for key,available in availability.items() if not available],
        "quality_notes":[
            "These are collected facts, not a betting prediction.",
            "Missing data can mean absent coverage or data not yet collected.",
            "Previous 4 games are limited to dates cached in SQLite.",
            "Odds values are snapshots, not guaranteed current prices.",
        ],
    }


from catalog_db import related_news_for_fixture

def main() -> int:
    p=argparse.ArgumentParser(description="Offline team search and match cards")
    p.add_argument("--db",default=str(DB_DEFAULT),help="SQLite database from collect_sports.py")
    sub=p.add_subparsers(dest="action",required=True)
    s=sub.add_parser("search",help="Search team in cached match schedule")
    s.add_argument("--team",required=True)
    s.add_argument("--sport",choices=["football","hockey","basketball","volleyball"])
    s.add_argument("--all",action="store_true",help="Include leagues outside client scope")
    s.add_argument("--limit",type=int,default=20)
    k=sub.add_parser("card",help="Build full offline JSON card")
    k.add_argument("--sport",required=True,choices=["football","hockey","basketball","volleyball"])
    k.add_argument("--source",choices=["api-sports","sportapi","sportsevents24"],default="api-sports")
    k.add_argument("--id",type=int,required=True)
    k.add_argument("--output-dir",default=str(ROOT/"outputs"/"cards"))
    args=p.parse_args()
    try:
        db=open_db(Path(args.db))
        if args.action=="search":
            sql="SELECT sport,id,date_utc,league_name,home_name,away_name,status,target FROM matches WHERE 1=1"
            params=[]
            if args.sport:
                sql+=" AND sport=?"
                params.append(args.sport)
            if not args.all:
                sql+=" AND target=1"
            sql+=" ORDER BY date_utc DESC"
            rows=db.execute(sql,params).fetchall()
            matches=[{**dict(r),"source":"api-sports"} for r in rows
                     if team_matches(r["home_name"] or "",args.team)
                     or team_matches(r["away_name"] or "",args.team)]
            # SportAPI keeps provider-specific IDs in another table.
            available=db.execute("""SELECT name FROM sqlite_master
                WHERE type='table' AND name='external_matches'""").fetchone()
            if available:
                external_sql="""SELECT source,sport,source_id AS id,date_utc,league_name,
                    home_name,away_name,status FROM external_matches
                    WHERE source='sportapi'"""
                external_params=[]
                if args.sport:
                    external_sql+=" AND sport=?"
                    external_params.append(args.sport)
                for row in db.execute(external_sql,external_params):
                    if team_matches(row["home_name"] or "",args.team) or team_matches(row["away_name"] or "",args.team):
                        matches.append({**dict(row),"target":None})
            current=datetime.now(timezone.utc).isoformat()
            upcoming=sorted((x for x in matches if (x["date_utc"] or "")>=current),
                            key=lambda x:x["date_utc"] or "")
            past=sorted((x for x in matches if (x["date_utc"] or "")<current),
                        key=lambda x:x["date_utc"] or "",reverse=True)
            matches=(upcoming+past)[:max(0,args.limit)]
            print(json_text(matches))
            print(f"Found {len(matches)} matches. Card: python scripts/match_card.py card --source <source> --sport <sport> --id <id>")
        else:
            if args.source in ("sportapi","sportsevents24"):
                row=db.execute("""SELECT * FROM external_matches
                    WHERE source=? AND sport=? AND source_id=?""",
                    (args.source,args.sport,str(args.id))).fetchone()
                if not row:
                    raise ValueError(f"{args.source} fixture {args.sport}/{args.id} not found")
                result={
                    "source":args.source,"sport":args.sport,"match_id":args.id,
                    "league":row["league_name"],"kickoff_utc":row["date_utc"],
                    "status":row["status"],
                    "teams":{"home":{"id":row["home_source_id"],"name":row["home_name"]},
                             "away":{"id":row["away_source_id"],"name":row["away_name"]}},
                    "score":{"home":row["home_score"],"away":row["away_score"]},
                    "raw_schedule":json.loads(row["raw_json"]),
                    "missing_data":["api_sports_match_id","detailed_statistics","injuries","odds"],
                    "quality_notes":["Provider-specific ID is not an API-Sports fixture ID.",
                                     "Provider-to-provider match mapping is not yet verified."],
                }
                if args.source=="sportapi" and args.sport=="football":
                    detail=sportapi_detail(db,args.id,row["home_source_id"],
                                           row["away_source_id"],row["league_source_id"])
                    home=(detail.get("home_team") or {}).get("data")
                    away=(detail.get("away_team") or {}).get("data")
                    result["sportapi_details"]=detail
                    result["home_last4"]=sportapi_last4(home,row["date_utc"])
                    result["away_last4"]=sportapi_last4(away,row["date_utc"])
                    home_stats=attach_sportapi_history_stats(db,result["home_last4"])
                    away_stats=attach_sportapi_history_stats(db,result["away_last4"])
                    result["historical_statistics_count"]={
                        "home":home_stats,"away":away_stats
                    }
                    result["availability"]={
                        "home_last4_statistics":home_stats==len(result["home_last4"])==4,
                        "away_last4_statistics":away_stats==len(result["away_last4"])==4,
                        "fixture_detail":"fixture" in detail,
                        "home_team":"home_team" in detail,
                        "away_team":"away_team" in detail,
                        "standings":"standings" in detail,
                        "home_squad":"home_squad" in detail,
                        "away_squad":"away_squad" in detail,
                        "home_last4_complete":len(result["home_last4"])==4,
                        "away_last4_complete":len(result["away_last4"])==4,
                        "injuries":False,"odds":False,
                    }
                    result["missing_data"]=["api_sports_match_id","detailed_statistics"]+[
                        name for name,available in result["availability"].items() if not available
                    ]
                    result["quality_notes"].extend([
                        "Team matches are only those returned by the SportAPI team endpoint.",
                        "An empty last4 list can mean different provider status format or incomplete coverage.",
                        "Team squad shows registered players, not confirmed match lineup or fitness.",
                        "SportAPI odds and injury status have not been verified for this fixture.",
                    ])
            else:
                result=card(db,args.sport,args.id)
            canonical=related_news_for_fixture(
                db,args.source,args.sport,args.id)
            if canonical is not None:
                result["catalog_links"]=canonical
            out=Path(args.output_dir)/f"{args.source}_{args.sport}_{args.id}.json"
            dump_dir=out.parent
            dump_dir.mkdir(parents=True,exist_ok=True)
            out.write_text(json_text(result),encoding="utf-8")
            concise={k:result[k] for k in ("sport","match_id","league","kickoff_utc",
                                          "status","teams","score","availability","missing_data")
                     if k in result}
            print(json_text(concise))
            print(f"Full card exported to: {out}")
        db.close()
        return 0
    except (OSError,sqlite3.Error,ValueError) as exc:
        print(f"ERROR: {exc}")
        return 1


if __name__=="__main__":
    raise SystemExit(main())
