#!/usr/bin/env python3
"""On-demand SportsAPI.app schedule gap filler for SportBot canonical SQLite.

No global scrape: check known teams' next 14 days first, then use the new API
only for missing schedules. Keep provider IDs separate until a match proves
two identities belong together. All HTTP requests have a strict run budget.

Examples:
  python scripts/collect_sportsapi_app.py gaps --days 14 --dry-run
  python scripts/collect_sportsapi_app.py gaps --days 14 --max-teams 10 --max-requests 20
  python scripts/collect_sportsapi_app.py gaps --team-id 358 --days 14
  python scripts/collect_sportsapi_app.py seed --sport tennis --date 2026-12-05 --max-pages 1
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

from catalog_db import (import_fixture, merge_matches, merge_teams,
                        merge_players, merge_competitions, normalize)
from scoped_ingest import import_target_fixture
from probe_api_sports import load_local_env
from sync_data import open_db

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"
BASE="https://api.sportsapi.app/v2"
PROVIDER="sportsapi_app"
SPORT_SLUGS={
    "football":"football", "hockey":"ice-hockey",
    "basketball":"basketball", "volleyball":"volleyball", "tennis":"tennis",
}
SPORT_PRIORITIES=("volleyball","tennis","hockey","basketball","football")
CHECK_TTL_HOURS=12


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_in(hours: float) -> str:
    return (datetime.now(timezone.utc)+timedelta(hours=hours)).isoformat(timespec="seconds")


def create_check_table(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS sportsapi_schedule_checks_v2 (
          entity_kind TEXT NOT NULL CHECK(entity_kind IN ('team','player')),
          entity_id INTEGER NOT NULL,
          provider TEXT NOT NULL,
          checked_at TEXT NOT NULL,
          until_utc TEXT NOT NULL,
          remote_id TEXT,
          result_count INTEGER NOT NULL,
          state TEXT NOT NULL,
          PRIMARY KEY(entity_kind,entity_id,provider)
        )
    """)
    db.commit()


def matching_sport(remote_slug: str | None, sport: str) -> bool:
    if not remote_slug:
        return False
    return remote_slug.lower().replace("_","-") in {
        SPORT_SLUGS[sport], sport, "icehockey" if sport=="hockey" else sport
    }


def parse_fixture(sport: str, item: dict) -> dict | None:
    if item.get("id") is None:
        return None
    home=item.get("home") if isinstance(item.get("home"),dict) else {}
    away=item.get("away") if isinstance(item.get("away"),dict) else {}
    league=item.get("league") if isinstance(item.get("league"),dict) else {}
    country=(league.get("country") or league.get("countryName") or
             league.get("countryCode") or item.get("leagueCountry"))
    if isinstance(country,dict):
        country=country.get("name") or country.get("code")
    status=item.get("status")
    if isinstance(status,dict):
        status=status.get("type") or status.get("name")
    season=item.get("season")
    if isinstance(season,dict):
        season=season.get("name") or season.get("year")
    return {
        "provider":PROVIDER, "sport":sport, "fixture_id":item["id"],
        "kickoff":item.get("startTime"),
        "status":str(status) if status is not None else None,
        "league_id":league.get("id"), "league_name":league.get("name"),
        "league_country":country,
        "home_id":home.get("id"), "home_name":home.get("name"),
        "away_id":away.get("id"), "away_name":away.get("name"),
        "season":str(season) if isinstance(season,(str,int)) else None,
    }


def parties(db: sqlite3.Connection, match_id: int) -> list[sqlite3.Row]:
    return db.execute("""
        SELECT p.position,p.team_id,p.player_id,
               COALESCE(t.name,pl.name) AS name,
               t.gender AS gender
        FROM match_participants p
        LEFT JOIN teams t ON t.id=p.team_id
        LEFT JOIN players pl ON pl.id=p.player_id
        WHERE p.match_id=? ORDER BY p.position
    """,(match_id,)).fetchall()


def reconcile_fixture(db: sqlite3.Connection, new_id: int, sport: str) -> bool:
    """Only auto-merge a UNIQUE same-sport, same-sides match within 15 minutes."""
    match=db.execute(
        "SELECT kickoff_utc FROM canonical_matches WHERE id=?",(new_id,)
    ).fetchone()
    if not match or not match["kickoff_utc"]:
        return False
    new_sides=parties(db,new_id)
    if len(new_sides)!=2 or not all(p["name"] for p in new_sides):
        return False
    old_candidates=db.execute("""
        SELECT m.id FROM canonical_matches m
        WHERE m.sport=? AND m.id<>?
          AND ABS((julianday(m.kickoff_utc)-julianday(?))*86400)<=900
          AND EXISTS (SELECT 1 FROM match_external_ids e
                      WHERE e.match_id=m.id AND e.provider<>?)
    """,(sport,new_id,match["kickoff_utc"],PROVIDER)).fetchall()
    matches=[]
    for candidate in old_candidates:
        old_sides=parties(db,candidate["id"])
        if len(old_sides)!=2:
            continue
        if all(normalize(a["name"] or "")==normalize(b["name"] or "")
               for a,b in zip(new_sides,old_sides)):
            genders_compatible=all(
                a["gender"] in (None,"unknown") or
                b["gender"] in (None,"unknown") or
                a["gender"]==b["gender"]
                for a,b in zip(new_sides,old_sides)
            )
            if genders_compatible:
                matches.append((candidate["id"],old_sides))
    if len(matches)!=1:
        return False
    keep_id,old_sides=matches[0]
    competitions=db.execute("""
        SELECT m.id,m.competition_id,c.name,c.gender
        FROM canonical_matches m LEFT JOIN competitions c ON c.id=m.competition_id
        WHERE m.id IN (?,?)
    """,(keep_id,new_id)).fetchall()
    by_match={row["id"]:row for row in competitions}
    old_comp,new_comp=by_match[keep_id],by_match[new_id]
    # A verified fixture also anchors the competition identity, provided
    # the competition labels agree. Do not merge similarly named leagues alone.
    if (old_comp["competition_id"] and new_comp["competition_id"]
            and old_comp["competition_id"]!=new_comp["competition_id"]
            and old_comp["name"] and new_comp["name"]
            and normalize(old_comp["name"])==normalize(new_comp["name"])
            and (old_comp["gender"] in (None,"unknown")
                 or new_comp["gender"] in (None,"unknown")
                 or old_comp["gender"]==new_comp["gender"])):
        merge_competitions(db,int(old_comp["competition_id"]),
                           int(new_comp["competition_id"]))
    for new_side,old_side in zip(new_sides,old_sides):
        if sport=="tennis":
            new_player,old_player=new_side["player_id"],old_side["player_id"]
            if new_player and old_player and new_player!=old_player:
                merge_players(db,int(old_player),int(new_player))
        else:
            new_team,old_team=new_side["team_id"],old_side["team_id"]
            if new_team and old_team and new_team!=old_team:
                merge_teams(db,int(old_team),int(new_team))
    # Keep the original canonical match ID, attach the new provider ID.
    merge_matches(db,int(keep_id),int(new_id))
    db.commit()
    return True


def ingest(db: sqlite3.Connection, sport: str, data: list,
           start: datetime | None = None,
           end: datetime | None = None) -> tuple[int,int]:
    saved=merged=0
    for item in data:
        if not isinstance(item,dict):
            continue
        parsed=parse_fixture(sport,item)
        if parsed is None:
            continue
        if start is not None or end is not None:
            raw=parsed["kickoff"]
            if not raw:
                continue
            try:
                kickoff=datetime.fromisoformat(str(raw).replace("Z","+00:00"))
                if kickoff.tzinfo is None:
                    kickoff=kickoff.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if (start is not None and kickoff<start) or (end is not None and kickoff>=end):
                continue
        outcome=import_target_fixture(db,**parsed)
        saved+=outcome.status in ("stored","linked")
        merged+=outcome.status=="linked"
    db.commit()
    return saved,merged


class Api:
    def __init__(self, db: sqlite3.Connection, key: str, budget: int,
                 delay: float, timeout: int, force: bool):
        self.db,self.key=db,key
        self.budget,self.delay,self.timeout,self.force=budget,delay,timeout,force
        self.used=0
        self.last_call=0.0
        self.blocked=False
        self.remaining: int | None = None

    def get(self, sport: str, endpoint: str, params: dict,
            ttl_hours: float) -> dict | None:
        cache_key=json.dumps(params,sort_keys=True,separators=(",",":"))
        row=self.db.execute("""
            SELECT payload,expires_at FROM provider_payloads
            WHERE provider=? AND sport=? AND endpoint=? AND cache_key=?
        """,(PROVIDER,sport,endpoint,cache_key)).fetchone()
        if row and not self.force and (row["expires_at"] is None or
                                      row["expires_at"]>utcnow()):
            print("  CACHE "+endpoint+" "+cache_key,flush=True)
            return json.loads(row["payload"])
        if self.blocked or self.used>=self.budget:
            print("  SKIP: API budget exhausted/blocked",flush=True)
            return None
        wait=self.delay-(time.monotonic()-self.last_call)
        if self.last_call and wait>0:
            time.sleep(wait)
        self.last_call=time.monotonic()
        self.used+=1
        url=BASE+endpoint
        if params:
            url+="?"+urllib.parse.urlencode(params)
        print("  API ["+str(self.used)+"/"+str(self.budget)+"] "+endpoint+
              " "+str(params),flush=True)
        req=urllib.request.Request(url,headers={
            "Authorization":"Bearer "+self.key,"Accept":"application/json",
            "User-Agent":"SportBot/1.0",
        })
        try:
            with urllib.request.urlopen(req,timeout=self.timeout) as response:
                payload=json.load(response)
                remaining=response.headers.get("RateLimit-Remaining")
            if not isinstance(payload,dict) or not isinstance(payload.get("data"),(dict,list)):
                print("  ERROR: unexpected API response shape",flush=True)
                return None
            self.db.execute("""
                INSERT INTO provider_payloads
                    (provider,sport,endpoint,cache_key,fetched_at,expires_at,payload)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(provider,sport,endpoint,cache_key)
                DO UPDATE SET fetched_at=excluded.fetched_at,
                              expires_at=excluded.expires_at,payload=excluded.payload
            """,(PROVIDER,sport,endpoint,cache_key,utcnow(),utc_in(ttl_hours),
                 json.dumps(payload,ensure_ascii=False)))
            self.db.commit()
            if remaining is not None:
                print("  Quota remaining: "+remaining,flush=True)
                try:
                    self.remaining=int(remaining)
                except ValueError:
                    pass
            return payload
        except urllib.error.HTTPError as exc:
            retry=exc.headers.get("Retry-After")
            print("  HTTP "+str(exc.code)+
                  (" Retry-After="+retry if retry else ""),flush=True)
            if exc.code in (401,403,429):
                self.blocked=True
        except (urllib.error.URLError,TimeoutError,OSError,ValueError) as exc:
            print("  NETWORK ERROR: "+str(exc)[:160],flush=True)
        return None


def gap_entities(db: sqlite3.Connection, start: datetime, end: datetime,
                 sports: list[str], team_id: int | None,
                 player_id: int | None, name: str | None) -> list[dict]:
    """Find participants with no recorded kickoff in the next N days."""
    result=[]
    sources=[
        ("team","teams","team_id",[s for s in sports if s!="tennis"],team_id),
        ("player","players","player_id",["tennis"] if "tennis" in sports else [],player_id),
    ]
    for kind,table,foreign,selected,id_filter in sources:
        if not selected or (team_id is not None and kind!="team") or (
                player_id is not None and kind!="player"):
            continue
        marks=",".join("?" for _ in selected)
        sql=f"""
            SELECT e.id,e.name,e.sport,e.country,e.gender
            FROM {table} e WHERE e.sport IN ({marks})
              AND EXISTS (SELECT 1 FROM match_participants p
                          WHERE p.{foreign}=e.id)
              AND NOT EXISTS (
                SELECT 1 FROM match_participants p
                JOIN canonical_matches m ON m.id=p.match_id
                WHERE p.{foreign}=e.id
                  AND julianday(m.kickoff_utc)>=julianday(?)
                  AND julianday(m.kickoff_utc)<julianday(?)
              )
        """
        params=[*selected,start.isoformat(),end.isoformat()]
        if id_filter is not None:
            sql+=" AND e.id=?"
            params.append(id_filter)
        if name:
            sql+=" AND lower(e.name) LIKE lower(?)"
            params.append("%"+name+"%")
        for row in db.execute(sql,params):
            result.append({**dict(row),"kind":kind})
    rank={sport:i for i,sport in enumerate(SPORT_PRIORITIES)}
    result.sort(key=lambda e:(rank.get(e["sport"],99),e["name"].casefold(),e["id"]))
    return result


def get_verified_id(db: sqlite3.Connection, team: dict) -> str | None:
    if team["kind"]=="player":
        table,identity="player_external_ids","player_id"
    else:
        table,identity="team_external_ids","team_id"
    rows=db.execute(
        f"SELECT external_id FROM {table} WHERE provider=? AND {identity}=? AND sport=?",
        (PROVIDER,team["id"],team["sport"])
    ).fetchall()
    return str(rows[0][0]) if len(rows)==1 else None


def search_remote(db: sqlite3.Connection, api: Api,
                  team: sqlite3.Row) -> str | None:
    payload=api.get(team["sport"],"/search",
                    {"q":team["name"],"type":"team","page":0},ttl_hours=72)
    if payload is None:
        return None
    matches=[]
    for item in payload.get("data",[]):
        if not isinstance(item,dict):
            continue
        if item.get("type")!="team" or not matching_sport(item.get("sport"),team["sport"]):
            continue
        if normalize(item.get("name") or "")!=normalize(team["name"]):
            continue
        local_gender=team["gender"]
        remote_gender=item.get("gender")
        if local_gender not in (None,"unknown") and remote_gender not in (None,"unknown",local_gender):
            continue
        local_country=team["country"]
        remote_country=item.get("country")
        if isinstance(remote_country,dict):
            remote_country=remote_country.get("code") or remote_country.get("name")
        if local_country and remote_country and normalize(str(local_country))!=normalize(str(remote_country)):
            continue
        if item.get("id") is not None:
            matches.append(str(item["id"]))
    unique=set(matches)
    if len(unique)==1:
        return unique.pop()
    print("  Identity unresolved: "+str(len(unique))+
          " exact remote candidates for "+team["name"],flush=True)
    return None


def check_team(db: sqlite3.Connection, api: Api, team: sqlite3.Row,
               start: datetime, end: datetime) -> tuple[str,int,int,str | None]:
    remote_id=get_verified_id(db,team)
    if remote_id is None:
        remote_id=search_remote(db,api,team)
    if remote_id is None:
        return ("failed" if api.blocked else "unresolved"),0,0,None
    payload=api.get(team["sport"],"/teams/"+remote_id+"/fixtures",
                    {"type":"upcoming","page":0},ttl_hours=8)
    if payload is None:
        return "failed",0,0,remote_id
    rows=payload.get("data") or []
    saved,merged=ingest(db,team["sport"],rows,start,end)
    # The searched name is merely a candidate until a fixture proves identity.
    confirmed=get_verified_id(db,team)==remote_id
    state="verified" if confirmed else "candidate_not_merged"
    return state,saved,merged,remote_id


def run_gaps(db: sqlite3.Connection, api: Api | None,
             args: argparse.Namespace) -> int:
    start=datetime.now(timezone.utc)
    end=start+timedelta(days=args.days)
    candidates=gap_entities(db,start,end,args.sports,args.team_id,args.player_id,args.team)
    print("Known participants with no fixtures in next "+str(args.days)+
          " days: "+str(len(candidates)),flush=True)
    pending=0
    for team in candidates:
        checked=db.execute("""
            SELECT checked_at,until_utc,state FROM sportsapi_schedule_checks_v2
            WHERE entity_kind=? AND entity_id=? AND provider=?
        """,(team["kind"],team["id"],PROVIDER)).fetchone()
        if checked and not args.force:
            since=datetime.fromisoformat(checked["checked_at"])
            if ((start-since)<timedelta(hours=CHECK_TTL_HOURS) and
                datetime.fromisoformat(checked["until_utc"])>=end-timedelta(hours=CHECK_TTL_HOURS)):
                continue
        if pending>=args.max_teams:
            break
        pending+=1
        print("  "+team["kind"].upper()+" "+str(team["id"])+" "+team["sport"]+" / "+team["name"],flush=True)
        if args.dry_run:
            continue
        if api is None or api.blocked or api.used>=api.budget:
            print("  STOP: request budget reached.",flush=True)
            break
        state,saved,merged,remote_id=check_team(db,api,team,start,end)
        if state in ("failed",) and (api.blocked or api.used>=api.budget):
            break
        db.execute("""
            INSERT INTO sportsapi_schedule_checks_v2
                (entity_kind,entity_id,provider,checked_at,until_utc,remote_id,result_count,state)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(entity_kind,entity_id,provider)
            DO UPDATE SET checked_at=excluded.checked_at,
              until_utc=excluded.until_utc,remote_id=excluded.remote_id,
              result_count=excluded.result_count,state=excluded.state
        """,(team["kind"],team["id"],PROVIDER,utcnow(),end.isoformat(),remote_id,saved,state))
        db.commit()
        print("  "+state+": "+str(saved)+" fixtures, "+str(merged)+
              " cross-provider fixture matches verified",flush=True)
    if ("tennis" in args.sports and not db.execute(
            "SELECT 1 FROM players WHERE sport='tennis' LIMIT 1").fetchone()):
        print("No tennis players exist in the canonical database yet. "+
              "Use the seed action once to discover them.",flush=True)
    return pending


def run_seed(db: sqlite3.Connection, api: Api, args: argparse.Namespace) -> int:
    day=date.fromisoformat(args.date)
    total=0
    for page in range(args.max_pages):
        if api.used>=api.budget or api.blocked:
            break
        data=api.get(args.sport,"/fixtures",
                     {"date":day.isoformat(),"sport":SPORT_SLUGS[args.sport],"page":page},
                     ttl_hours=12)
        if data is None:
            break
        count,merged=ingest(db,args.sport,data.get("data") or [])
        total+=count
        print("  Seed page "+str(page)+": "+str(count)+
              " fixtures; "+str(merged)+" cross-provider matches",flush=True)
        meta=data.get("meta") or {}
        if not meta.get("hasNextPage"):
            break
    print("Seed fixtures saved: "+str(total)+
          ". Page-limited discovery, not a complete worldwide calendar.")
    return total


def run_backfill(db: sqlite3.Connection, api: Api | None,
                 args: argparse.Namespace) -> int:
    """Broad calendar sweep: first page for every sport/day, then extra pages.

    Summary pages cover up to 50 leagues, unlike the 10-league detailed endpoint.
    An unfinished page chain is explicitly reported as partial coverage.
    """
    start=date.fromisoformat(args.from_date)
    dates=[(start+timedelta(days=i)).isoformat() for i in range(args.days)]
    sports=args.sports
    print(f"SportsAPI.app schedule: {dates[0]} through {dates[-1]}",flush=True)
    print(f"First pass: {len(dates)*len(sports)} day/sport pages; "
          f"request budget: {args.max_requests}; reserve: {args.reserve_requests}",flush=True)
    if args.dry_run:
        print("Dry-run: no external requests. Sports: "+", ".join(sports))
        return 0
    assert api is not None
    before=db.execute("SELECT COUNT(*) FROM canonical_matches").fetchone()[0]
    state={(sport,day):{"next_page":0,"processed":0,"merged":0,
                         "pages":0,"complete":False,"source_partial":False,
                         "error":None}
           for day in dates for sport in sports}
    stop=False
    for page in range(args.max_pages_per_day):
        for day in dates:
            for sport in sports:
                current=state[(sport,day)]
                if current["next_page"]!=page:
                    continue
                if (api.blocked or api.used>=api.budget or
                    (api.remaining is not None and api.remaining<=args.reserve_requests)):
                    stop=True
                    break
                print(f"  SCHEDULE {day} / {sport} / page {page}",flush=True)
                payload=api.get(sport,"/fixtures/summary",
                                {"date":day,"sport":SPORT_SLUGS[sport],"page":page},
                                ttl_hours=18)
                if payload is None:
                    current["error"]="provider unavailable or unexpected response"
                    current["next_page"]=None
                    if api.blocked:
                        stop=True
                        break
                    continue
                rows=payload.get("data") or []
                if not isinstance(rows,list):
                    current["error"]="unexpected data type"
                    current["next_page"]=None
                    continue
                processed,merged=ingest(db,sport,rows)
                meta=payload.get("meta") or {}
                current["processed"]+=processed
                current["merged"]+=merged
                current["pages"]+=1
                current["source_partial"]|=(meta.get("complete") is False)
                has_more=bool(meta.get("hasNextPage") or meta.get("nextCursor"))
                current["next_page"]=page+1 if has_more else None
                current["complete"]=not has_more and meta.get("complete") is not False
                print(f"    processed={processed} verified_matches={merged} "
                      f"more_pages={has_more} source_complete={meta.get('complete')}",
                      flush=True)
            if stop:
                break
        if stop or not any(entry["next_page"] is not None for entry in state.values()):
            break
    report={
        "provider":PROVIDER,"window":{"from":dates[0],"through":dates[-1]},
        "api_requests":api.used,"api_daily_remaining":api.remaining,
        "net_new_canonical_matches":db.execute(
            "SELECT COUNT(*) FROM canonical_matches").fetchone()[0]-before,
        "coverage":[],
    }
    for day in dates:
        for sport in sports:
            entry=state[(sport,day)]
            report["coverage"].append({"date":day,"sport":sport,
                "pages_fetched_or_cached":entry["pages"],
                "fixtures_processed":entry["processed"],
                "verified_cross_provider_matches":entry["merged"],
                "complete":entry["complete"],
                "provider_partial":entry["source_partial"],
                "next_page":entry["next_page"],"error":entry["error"]})
    output=Path(getattr(args,"report_path","outputs/sportsapi_backfill_report.json"))
    if not output.is_absolute():
        output=ROOT/output
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    full=sum(entry["complete"] for entry in report["coverage"])
    partial=sum(entry["pages_fetched_or_cached"]>0 and not entry["complete"]
                for entry in report["coverage"])
    not_started=sum(entry["pages_fetched_or_cached"]==0
                    for entry in report["coverage"])
    print(f"SCHEDULE RESULT: {full} complete day/sport combinations, "
          f"{partial} partial, {not_started} not yet fetched; "
          f"net matches +{report['net_new_canonical_matches']}",flush=True)
    print("Saved coverage report: "+str(output),flush=True)
    return api.used


def main() -> int:
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser=argparse.ArgumentParser(description="Quota-aware SportsAPI.app canonical gap filler")
    parser.add_argument("--db",default=str(DB))
    parser.add_argument("--max-requests",type=int,default=20)
    parser.add_argument("--delay",type=float,default=7)
    parser.add_argument("--timeout",type=int,default=20)
    parser.add_argument("--force",action="store_true")
    sub=parser.add_subparsers(dest="action",required=True)
    gaps=sub.add_parser("gaps")
    gaps.add_argument("--days",type=int,default=14)
    gaps.add_argument("--max-teams",type=int,default=10)
    gaps.add_argument("--sports",nargs="+",choices=list(SPORT_SLUGS),
                      default=list(SPORT_PRIORITIES))
    gaps.add_argument("--team-id",type=int)
    gaps.add_argument("--player-id",type=int)
    gaps.add_argument("--team")
    gaps.add_argument("--dry-run",action="store_true")
    seed=sub.add_parser("seed")
    seed.add_argument("--sport",required=True,choices=list(SPORT_SLUGS))
    seed.add_argument("--date",default=date.today().isoformat())
    seed.add_argument("--max-pages",type=int,default=1)
    backfill=sub.add_parser("backfill",help="Bulk 14-day schedule using compact summary pages")
    backfill.add_argument("--from-date",default=date.today().isoformat())
    backfill.add_argument("--days",type=int,default=14)
    backfill.add_argument("--sports",nargs="+",choices=list(SPORT_SLUGS),
                          default=list(SPORT_PRIORITIES))
    backfill.add_argument("--max-pages-per-day",type=int,default=8)
    backfill.add_argument("--reserve-requests",type=int,default=5)
    backfill.add_argument("--report-path",default="outputs/sportsapi_backfill_report.json",
                          help="Where to write the coverage report")
    backfill.add_argument("--dry-run",action="store_true")
    args=parser.parse_args()
    if args.max_requests<0 or args.delay<6.1 or args.timeout<1:
        parser.error("Invalid API limits: delay must be >=6.1 seconds")
    if args.action=="gaps" and (args.days<1 or args.max_teams<1):
        parser.error("Invalid gap options")
    if args.action=="seed" and not 1<=args.max_pages<=10:
        parser.error("--max-pages must be 1..10")
    if args.action=="backfill" and not (1<=args.days<=31 and
            1<=args.max_pages_per_day<=100 and
            0<=args.reserve_requests<=args.max_requests):
        parser.error("Invalid backfill window, page count or reserve")
    if not getattr(args,"dry_run",False):
        load_local_env()
        key=os.environ.get("SPORTSAPI_APP_KEY","").strip()
        if not key or key.startswith("your_"):
            parser.error("Set SPORTSAPI_APP_KEY in your local .env")
    try:
        db=open_db(Path(args.db))
        create_check_table(db)
        api=None if getattr(args,"dry_run",False) else Api(db,key,args.max_requests,
                                          args.delay,args.timeout,args.force)
        if args.action=="gaps":
            touched=run_gaps(db,api,args)
            print("Gap candidates processed: "+str(touched))
        elif args.action=="seed":
            run_seed(db,api,args)
        else:
            run_backfill(db,api,args)
        print("API requests this run: "+str(api.used if api else 0),flush=True)
        db.close()
        return 0
    except (sqlite3.Error,ValueError,OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
