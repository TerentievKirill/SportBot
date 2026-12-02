#!/usr/bin/env python3
"""Extend the API-Sports team catalog with verified schedules from two other feeds.

No API-Sports HTTP calls, no new teams, no database reset. Search each anchor
team, validate its identity against its known competition, attach the provider
ID, then import fixtures whose two sides are already known. Unresolved sides
remain in the HTTP cache for a later pass.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from audit_teams import identity_parts, words
from catalog_db import merge_teams, upsert_match
from collect_sportsapi_app import Api as AppApi, matching_sport, parse_fixture
from competition_scope import classify, country_key, league_key
from probe_api_sports import load_local_env
from scoped_ingest import _competition
from sync_data import Api as SportApi, DB, open_db, parse_sportapi
from team_identity_rules import plausible_opponent_alias

BASE = "api-sports"
APP = "sportsapi_app"
AI = "sportapi"


def anchors(db, args):
    return db.execute("""
        SELECT t.* FROM teams t
        WHERE EXISTS (SELECT 1 FROM team_external_ids x
                      WHERE x.team_id=t.id AND x.provider='api-sports')
          AND (? IS NULL OR t.id=?)
          AND (? IS NULL OR lower(t.name) LIKE '%' || lower(?) || '%')
          AND (? IS NULL OR t.sport=?)
          AND t.id>?
        ORDER BY t.id
    """, (args.team_id,args.team_id,args.team,args.team,args.sport,args.sport,
          args.after_id)).fetchall()[:args.limit]


def leagues(db, team_id):
    return db.execute("""
        SELECT DISTINCT c.id,c.name,c.country,c.gender,s.scope_key
        FROM match_participants p JOIN canonical_matches m ON m.id=p.match_id
        JOIN competitions c ON c.id=m.competition_id
        JOIN target_scope_competitions s ON s.competition_id=c.id
        WHERE p.team_id=?
    """, (team_id,)).fetchall()


def mapped(db, provider, sport, remote_id):
    if remote_id is None:
        return None
    row=db.execute("""SELECT team_id FROM team_external_ids
        WHERE provider=? AND sport=? AND external_id=?""",
        (provider,sport,str(remote_id))).fetchone()
    return int(row[0]) if row else None


def ids(db, team_id, provider):
    return [str(r[0]) for r in db.execute(
        "SELECT external_id FROM team_external_ids WHERE team_id=? AND provider=?",
        (team_id,provider))]


def same_name(team, remote_name, remote_gender=None, remote_country=None):
    if not remote_name:
        return False
    a, da, ga=identity_parts(team["name"],team["gender"])
    b, db, gb=identity_parts(str(remote_name),remote_gender)
    if da!=db or (ga!="unknown" and gb!="unknown" and ga!=gb):
        return False
    if team["country"] and remote_country and country_key(team["country"])!=country_key(remote_country):
        return False
    # Gender not supplied in a search hit is checked against the fixture league.
    first=dict(sport=team["sport"],name=team["name"],division=da,gender=ga,country=None)
    second=dict(sport=team["sport"],name=str(remote_name),division=db,
                gender=ga if gb=="unknown" else gb,country=None)
    return a==b or plausible_opponent_alias(first,second)


def country(value):
    if isinstance(value,dict):
        value=value.get("name") or value.get("code")
    return str(value) if value else None


def slug(name):
    return "-".join(words(name))


def scope_for(f):
    return classify(f["sport"],f["provider"],f.get("league_id"),
                    f.get("league_name"),f.get("league_country"),
                    f.get("home_name"),f.get("away_name")).scope


def confirmed(team, remote_id, fixtures, known):
    keys={r["scope_key"] for r in known}
    for f in fixtures:
        if str(remote_id) not in {str(f.get("home_id")),str(f.get("away_id"))}:
            continue
        scope=scope_for(f)
        if scope and scope.key in keys and (
                team["gender"] in ("unknown",scope.gender)):
            return True
    return False


def attach(db, team, provider, remote_id):
    """Only merge a row after a live/cached remote lookup confirmed its ID."""
    keep=team["id"]
    current=ids(db,keep,provider)
    if current and str(remote_id) not in current:
        return False
    owner=mapped(db,provider,team["sport"],remote_id)
    if owner==keep:
        return True
    db.execute("SAVEPOINT attach_team")
    try:
        if owner is not None:
            other=db.execute("SELECT * FROM teams WHERE id=?", (owner,)).fetchone()
            if ids(db,owner,BASE) or not other or not same_name(
                    team,other["name"],other["gender"],other["country"]):
                raise ValueError("conflicting existing team")
            # Refuse if the two IDs occur on opposite sides of one game.
            if db.execute("""SELECT 1 FROM match_participants a
                JOIN match_participants b ON a.match_id=b.match_id
                WHERE a.team_id=? AND b.team_id=? LIMIT 1""",(keep,owner)).fetchone():
                raise ValueError("teams play each other")
            merge_teams(db,keep,owner)
        else:
            db.execute("""INSERT INTO team_external_ids(team_id,provider,sport,external_id)
                VALUES(?,?,?,?)""",(keep,provider,team["sport"],str(remote_id)))
        db.execute("RELEASE SAVEPOINT attach_team")
        db.commit()
        return True
    except (sqlite3.Error,ValueError) as exc:
        db.execute("ROLLBACK TO SAVEPOINT attach_team")
        db.execute("RELEASE SAVEPOINT attach_team")
        print("  ID conflict:",exc,flush=True)
        return False


def app_pages(api, sport, rid, kind, pages):
    fixtures=[]
    for page in range(pages):
        payload=api.get(sport,"/teams/"+rid+"/fixtures",
                        {"type":kind,"page":page},ttl_hours=8)
        if payload is None:
            return fixtures,False
        for item in payload.get("data",[]):
            if isinstance(item,dict):
                f=parse_fixture(sport,item)
                if f:
                    fixtures.append(f)
        if not (payload.get("meta") or {}).get("hasNextPage"):
            return fixtures,True
    return fixtures,False


def app_lookup(db, api, team, known, pages):
    sport=team["sport"]
    remote=ids(db,team["id"],APP)
    if len(remote)>1:
        return "ambiguous",[]
    if remote:
        rid=remote[0]
    else:
        payload=api.get(sport,"/search",{"q":team["name"],"type":"team","page":0},
                        ttl_hours=72)
        if payload is None:
            return "unavailable",[]
        candidates={str(x["id"]) for x in payload.get("data",[])
            if isinstance(x,dict) and x.get("id") is not None and x.get("type")=="team"
            and matching_sport(x.get("sport"),sport)
            and same_name(team,x.get("name"),x.get("gender"),country(x.get("country")))}
        if len(candidates)!=1:
            return ("ambiguous" if candidates else "not_found"),[]
        rid=candidates.pop()
    upcoming,complete=app_pages(api,sport,rid,"upcoming",pages)
    if not remote:
        evidence=upcoming
        if not confirmed(team,rid,evidence,known):
            recent,_=app_pages(api,sport,rid,"recent",1)
            evidence=evidence+recent
        if not confirmed(team,rid,evidence,known):
            return "unverified",[]
        if not attach(db,team,APP,rid):
            return "conflict",[]
    return ("ok" if complete else "partial"),upcoming


def ai_fixture(sport, item, profile, rid):
    f=parse_sportapi(sport,item)
    if not f:
        return None
    # Team-profile football fixtures omit IDs and use Central European time.
    if sport=="football":
        if not item.get("kickoff_utc") and item.get("datetime"):
            try:
                dt=datetime.fromisoformat(item["datetime"])
                if dt.tzinfo is None:
                    dt=dt.replace(tzinfo=ZoneInfo("Europe/Berlin"))
                f["kickoff"]=dt.astimezone(timezone.utc).isoformat()
            except ValueError:
                pass
        for side in ("home","away"):
            if f[side+"_id"] is None and (
                    item.get(side+"_slug")==profile.get("slug") and profile.get("slug")
                    or f[side+"_name"]==profile.get("name")):
                f[side+"_id"]=rid
        main=profile.get("league") or {}
        if isinstance(main,dict) and league_key(sport,main.get("name"))==league_key(sport,f["league_name"]):
            f["league_id"]=f["league_id"] or main.get("id")
            f["league_country"]=f["league_country"] or country(profile.get("country"))
        f["league_country"]=f["league_country"] or item.get("league_zone")
    if f.get("season") is None:
        f["season"]=item.get("season")
    return f


def ai_lookup(db, api, team, known, season):
    sport=team["sport"]
    if sport not in ("football","basketball","hockey"):
        return "unsupported",[]
    prefix="" if sport=="football" else "/"+sport
    remote=ids(db,team["id"],AI)
    if len(remote)>1:
        return "ambiguous",[]
    endpoint=prefix+"/teams/slug/"+slug(team["name"])
    payload=api.get(sport,endpoint,ttl_hours=8)
    if (not payload or not isinstance(payload.get("team"),dict)) and remote:
        payload=api.get(sport,prefix+"/teams/"+remote[0],ttl_hours=8)
    if not payload or not isinstance(payload.get("team"),dict):
        return "unavailable",[]
    profile=payload["team"]
    rid=str(profile.get("id") or "")
    if not rid or (remote and rid!=remote[0]) or not same_name(
            team,profile.get("name"),profile.get("gender"),country(profile.get("country"))):
        return "unverified",[]
    if sport=="football":
        future=payload.get("upcoming")
        rows=(future or [])+(payload.get("results") or [])+(payload.get("matches") or [])
        complete=isinstance(future,list)
    else:
        rows=(payload.get("next_games") or [])+(payload.get("last_games") or [])
        complete=False
        # Full current-season schedule, not only the handful in the team profile.
        # The shared client's SportAPI branch does not encode params into the URL,
        # so use the documented query string as part of the endpoint.
        full=api.get(sport,prefix+"/teams/"+rid+"/games?season="+season+"&limit=200",ttl_hours=8)
        if full:
            data=full.get("data")
            if isinstance(data,list):
                rows=rows+data
                complete=len(data)<200
    fixtures=[f for item in rows if isinstance(item,dict)
              if (f:=ai_fixture(sport,item,profile,rid))]
    if not remote and not confirmed(team,rid,fixtures,known):
        return "unverified",[]
    if not remote and not attach(db,team,AI,rid):
        return "conflict",[]
    return ("ok" if complete else "partial"),fixtures


def store(db, f, now, end, ai_api):
    """Store by provider IDs only. Never call a resolver that creates a team."""
    sport,provider=f["sport"],f["provider"]
    try:
        dt=datetime.fromisoformat(str(f["kickoff"]).replace("Z","+00:00"))
        if dt.tzinfo is None or not now<=dt<end:
            return "outside_window"
    except (ValueError,TypeError):
        return "outside_window"
    if provider==AI and sport=="football" and (
            f.get("home_id") is None or f.get("away_id") is None):
        # The slug profile returns a summary without the opponent ID.
        detail=ai_api.get(sport,"/fixtures/"+str(f["fixture_id"]),ttl_hours=24)
        if not detail or not isinstance(detail.get("fixture"),dict):
            return "missing_opponent_id"
        parsed=parse_sportapi(sport,detail["fixture"])
        if not parsed or str(parsed["fixture_id"])!=str(f["fixture_id"]):
            return "missing_opponent_id"
        parsed["league_country"]=parsed.get("league_country") or detail["fixture"].get("league_zone")
        # Revalidate the full fixture, including the timestamp.
        if parsed.get("home_id") is None or parsed.get("away_id") is None:
            return "missing_opponent_id"
        return store(db,parsed,now,end,ai_api)
    scope=scope_for(f)
    if not scope:
        return "out_of_scope"
    home=mapped(db,provider,sport,f.get("home_id"))
    away=mapped(db,provider,sport,f.get("away_id"))
    if not home or not away:
        return "unmapped_opponent"
    if home==away:
        return "identity_conflict"
    for team_id in (home,away):
        g=db.execute("SELECT gender FROM teams WHERE id=?",(team_id,)).fetchone()
        if not g or g[0] not in ("unknown",scope.gender):
            return "identity_conflict"
    db.execute("SAVEPOINT save_fixture")
    try:
        comp=_competition(db,scope,provider,f.get("league_id"))
        ext=str(f["fixture_id"])
        existing=db.execute("""SELECT match_id FROM match_external_ids
             WHERE provider=? AND sport=? AND external_id=?""",(provider,sport,ext)).fetchone()
        if existing:
            m=db.execute("""SELECT m.competition_id,a.team_id,b.team_id
                FROM canonical_matches m JOIN match_participants a ON a.match_id=m.id AND a.position=1
                JOIN match_participants b ON b.match_id=m.id AND b.position=2
                WHERE m.id=?""",(existing[0],)).fetchone()
            if not m or tuple(m)!=(comp,home,away):
                raise ValueError("existing fixture identity conflict")
            # Preserve primary provider's schedule/status if already linked.
            result="existing"
        else:
            candidates=db.execute("""SELECT m.id FROM canonical_matches m
                JOIN match_participants a ON a.match_id=m.id AND a.position=1
                JOIN match_participants b ON b.match_id=m.id AND b.position=2
                WHERE m.sport=? AND m.competition_id=? AND a.team_id=? AND b.team_id=?
                  AND ABS((julianday(m.kickoff_utc)-julianday(?))*86400)<=900
            """,(sport,comp,home,away,dt.isoformat())).fetchall()
            if len(candidates)>1:
                raise ValueError("multiple matching canonical fixtures")
            if candidates:
                mid=candidates[0][0]
                if db.execute("SELECT 1 FROM match_external_ids WHERE match_id=? AND provider=?",
                              (mid,provider)).fetchone():
                    raise ValueError("two remote fixtures for same canonical match")
                db.execute("""INSERT INTO match_external_ids(match_id,provider,sport,external_id)
                     VALUES(?,?,?,?)""",(mid,provider,sport,ext))
                result="linked"
            else:
                upsert_match(db,provider=provider,sport=sport,external_id=ext,
                    kickoff=dt.astimezone(timezone.utc).isoformat(),status=f.get("status"),
                    competition_id=comp,home_team_id=home,away_team_id=away,
                    season=f.get("season"))
                result="new"
        db.execute("RELEASE SAVEPOINT save_fixture")
        db.commit()
        return result
    except (ValueError,sqlite3.Error) as exc:
        db.execute("ROLLBACK TO SAVEPOINT save_fixture")
        db.execute("RELEASE SAVEPOINT save_fixture")
        print("  fixture conflict:",exc,flush=True)
        return "conflict"


def count(db, team_id, now, end):
    return db.execute("""SELECT COUNT(DISTINCT m.id) FROM canonical_matches m
        JOIN match_participants p ON p.match_id=m.id WHERE p.team_id=?
        AND julianday(m.kickoff_utc)>=julianday(?)
        AND julianday(m.kickoff_utc)<julianday(?)""",
        (team_id,now.isoformat(),end.isoformat())).fetchone()[0]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,default=DB)
    p.add_argument("--team")
    p.add_argument("--team-id",type=int)
    p.add_argument("--sport",choices=["football","hockey","basketball","volleyball"])
    p.add_argument("--after-id",type=int,default=0)
    p.add_argument("--limit",type=int,default=20)
    p.add_argument("--days",type=int,default=45)
    p.add_argument("--app-requests",type=int,default=30)
    p.add_argument("--sportapi-requests",type=int,default=30)
    p.add_argument("--app-pages",type=int,default=3)
    p.add_argument("--dry-run",action="store_true")
    p.add_argument("--refresh",action="store_true")
    args=p.parse_args()
    if min(args.limit,args.days,args.app_pages)<1 or min(args.app_requests,args.sportapi_requests)<0:
        p.error("invalid limits")
    if not args.db.is_file():
        p.error("database not found")
    if args.dry_run:
        db=sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)
        db.row_factory=sqlite3.Row
    else:
        db=open_db(args.db)
        db.execute("PRAGMA foreign_keys=ON")
        load_local_env()
    now=datetime.now(timezone.utc)
    end=now+timedelta(days=args.days)
    year=now.year if now.month>=7 else now.year-1
    season=f"{year}-{(year+1)%100:02d}"
    teams=anchors(db,args)
    before={t["id"]:count(db,t["id"],now,end) for t in teams}
    print("API-Sports anchor teams:",len(teams),flush=True)
    if args.dry_run:
        for t in teams:
            print(t["id"],t["sport"],t["name"],before[t["id"]],sep=" | ")
        db.close()
        return 0
    app=AppApi(db,os.environ["SPORTSAPI_APP_KEY"],args.app_requests,7,25,args.refresh) if (
        args.app_requests and os.getenv("SPORTSAPI_APP_KEY")) else None
    ai=SportApi(db,AI,args.sportapi_requests,7,25,args.refresh) if (
        args.sportapi_requests and os.getenv("SPORTAPI_KEY")) else None
    if not app and not ai:
        p.error("no enabled provider keys")
    # First resolve identities for the entire batch. Then ingest matches so a
    # fixture involving a later anchor can use that anchor's newly confirmed ID.
    pending={}
    for t in teams:
        known=leagues(db,t["id"])
        print(f'[{t["id"]}] {t["name"]} ({t["sport"]})',flush=True)
        for provider,client,lookup in ((APP,app,app_lookup),(AI,ai,ai_lookup)):
            if not client:
                continue
            state,fixtures=lookup(db,client,t,known,args.app_pages if provider==APP else season)
            print(f"  {provider}: {state}, received={len(fixtures)}",flush=True)
            for f in fixtures:
                pending[(provider,f["sport"],str(f["fixture_id"]))]=f
    from collections import Counter
    result=Counter(store(db,f,now,end,ai) for f in pending.values())
    zero=0
    print("\n=== RESULT ===")
    for t in teams:
        n=count(db,t["id"],now,end)
        zero+=n==0
        print(f'{t["name"]} — {before[t["id"]]} -> {n}')
    print("Teams:",len(teams),"without fixtures:",zero)
    print("Fixture results:",dict(result))
    print("Requests:",APP,app.used if app else 0,AI,ai.used if ai else 0)
    if teams:
        print("Last anchor ID:",teams[-1]["id"])
    db.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
