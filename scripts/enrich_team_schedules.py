#!/usr/bin/env python3
"""Search actual provider team identities; merge by returned external IDs.

API-Sports is the existing primary catalog. Never call its API here.
SportsAPI.app and SportAPI.ai are queried by team name, with real provider
quotas, cached responses, and persistent search progress. No local aliases,
no artificial team/request limit, no new teams from secondary fixtures.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

from audit_teams import identity_parts, words
from collect_sportsapi_app import Api as AppApi, matching_sport, parse_fixture
from competition_scope import classify, country_key
from probe_api_sports import load_local_env
from scoped_ingest import import_target_fixture, safe_merge_team, preferred_team, merge_fixture_records
from sync_data import Api as AiApi, DB, open_db, parse_sportapi

BASE, APP, AI = "api-sports", "sportsapi_app", "sportapi"
NOW = lambda: datetime.now(timezone.utc)
UNSUPPORTED = {"tennis"}
PLACEHOLDERS = {"tbd", "tba", "unknown", "to be determined", "winner", "loser"}


def key(name):
    return " ".join(words(str(name or "")))


def gender(value):
    value = str(value or "").lower()
    return {"male":"men","female":"women","m":"men","f":"women"}.get(value,value or "unknown")


def country(value):
    if isinstance(value,dict):
        value=value.get("name") or value.get("code")
    return country_key(str(value)) if value else ""


def sources(db,tid,provider=None):
    return [r[0] for r in db.execute(
        "SELECT external_id FROM team_external_ids WHERE team_id=? AND provider=?",
        (tid,provider))] if provider else {
        r[0] for r in db.execute("SELECT provider FROM team_external_ids WHERE team_id=?",(tid,))}


def owner(db,provider,sport,rid):
    if rid is None:
        return None
    r=db.execute("""SELECT team_id FROM team_external_ids
                   WHERE provider=? AND sport=? AND external_id=?""",
                 (provider,sport,str(rid))).fetchone()
    return r[0] if r else None


def row_for(db,tid):
    return db.execute("SELECT * FROM teams WHERE id=?",(tid,)).fetchone()


def check_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS team_source_checks (
        team_id INTEGER NOT NULL REFERENCES teams(id),
        provider TEXT NOT NULL,
        remote_id TEXT,
        remote_name TEXT,
        state TEXT NOT NULL,
        checked_at TEXT NOT NULL,
        PRIMARY KEY(team_id,provider)
    )""")
    db.commit()


def record(db,tid,provider,state,rid=None,name=None):
    db.execute("""INSERT INTO team_source_checks
        (team_id,provider,remote_id,remote_name,state,checked_at) VALUES(?,?,?,?,?,?)
        ON CONFLICT(team_id,provider) DO UPDATE SET remote_id=excluded.remote_id,
          remote_name=excluded.remote_name,state=excluded.state,checked_at=excluded.checked_at""",
        (tid,provider,rid,name,state,NOW().isoformat()))
    db.commit()


def checked(db,tid,provider):
    r=db.execute("SELECT * FROM team_source_checks WHERE team_id=? AND provider=?",
                 (tid,provider)).fetchone()
    if not r:
        return False
    if r["state"]=="linked":
        t=row_for(db,tid)
        return t is not None and owner(db,provider,t["sport"],r["remote_id"])==tid
    # Negative searches can be retried, without burning the quota every run.
    return r["checked_at"]>(NOW()-timedelta(days=3)).isoformat()


def search_names(db,t):
    names=[t["name"]]
    names.extend(r[0] for r in db.execute(
        "SELECT remote_name FROM team_source_checks WHERE team_id=? AND state='linked' AND remote_name IS NOT NULL",
        (t["id"],)))
    return list(dict.fromkeys(names))


def compatible_profile(t,profile):
    name=profile.get("name")
    if not name or key(name) in PLACEHOLDERS:
        return False
    _,d,g=identity_parts(str(name),gender(profile.get("gender")))
    _,local_d,local_g=identity_parts(t["name"],t["gender"])
    if d!=local_d or (g!="unknown" and local_g!="unknown" and g!=local_g):
        return False
    c=country(profile.get("country"))
    if t["country"] and c and country(t["country"])!=c:
        return False
    return True


def exact_profile(t,profile,names):
    if not compatible_profile(t,profile):
        return False
    if key(profile["name"]) not in {key(n) for n in names}:
        return False
    _,_,g=identity_parts(profile["name"],gender(profile.get("gender")))
    return not (t["gender"]=="women" and g=="unknown")


def same_fixture(db,t,provider,rid,fixtures):
    """Alternate spelling only if source match actually identifies this team."""
    for f in fixtures:
        if not f or not f.get("kickoff"):
            continue
        for side,pos,other in (("home",1,"away"),("away",2,"home")):
            if str(f.get(side+"_id"))!=str(rid):
                continue
            scope=classify(t["sport"],provider,f.get("league_id"),f.get("league_name"),
                f.get("league_country"),f.get("home_name"),f.get("away_name")).scope
            if not scope or scope.gender!=t["gender"]:
                continue
            rows=db.execute("""SELECT ot.id,ot.name FROM canonical_matches m
                JOIN target_scope_competitions c ON c.competition_id=m.competition_id
                JOIN match_participants p ON p.match_id=m.id AND p.position=?
                JOIN match_participants op ON op.match_id=m.id AND op.position<>p.position
                JOIN teams ot ON ot.id=op.team_id
                WHERE p.team_id=? AND c.scope_key=?
                AND ABS((julianday(m.kickoff_utc)-julianday(?))*86400)<=900""",
                (pos,t["id"],scope.key,f["kickoff"])).fetchall()
            remote_other=owner(db,provider,t["sport"],f.get(other+"_id"))
            if len(rows)==1 and (remote_other==rows[0]["id"] or
                    key(f.get(other+"_name"))==key(rows[0]["name"])):
                return True
    return False


def attach(db,t,provider,profile):
    """The provider's returned ID is the only key used to locate a duplicate."""
    rid=str(profile["id"])
    tid=t["id"]
    duplicate=owner(db,provider,t["sport"],rid)
    db.execute("SAVEPOINT provider_identity")
    try:
        if duplicate is not None and duplicate!=tid:
            other=row_for(db,duplicate)
            keep=preferred_team(db,[t,other])["id"]
            drop=duplicate if keep==tid else tid
            # Preserve successful lookup progress as well as all match/news IDs.
            db.execute("""INSERT OR IGNORE INTO team_source_checks
                (team_id,provider,remote_id,remote_name,state,checked_at)
                SELECT ?,provider,remote_id,remote_name,state,checked_at
                FROM team_source_checks WHERE team_id=?""",(keep,drop))
            db.execute("DELETE FROM team_source_checks WHERE team_id=?",(drop,))
            safe_merge_team(db,keep,drop)
            print(f"MERGED {drop} -> {keep}: {provider} ID {rid} ({profile['name']})",flush=True)
            tid=keep
        elif duplicate is None:
            db.execute("""INSERT INTO team_external_ids(team_id,provider,sport,external_id)
                          VALUES(?,?,?,?)""",(tid,provider,t["sport"],rid))
        db.execute("RELEASE SAVEPOINT provider_identity")
        record(db,tid,provider,"linked",rid,profile["name"])
        print(f"  LINKED {provider}: {profile['name']} [{rid}] -> team {tid}",flush=True)
        return tid
    except (ValueError,sqlite3.IntegrityError) as exc:
        db.execute("ROLLBACK TO SAVEPOINT provider_identity")
        db.execute("RELEASE SAVEPOINT provider_identity")
        print(f"  CONFLICT {provider}: {exc}",flush=True)
        return None


def app_get(api,sport,endpoint,params,ttl=8):
    if api.remaining is not None and api.remaining<=0:
        api.blocked=True
    return api.get(sport,endpoint,params,ttl_hours=ttl)


def app_fixtures(api,sport,rid,kind="upcoming",first_only=False):
    page=0
    while True:
        payload=app_get(api,sport,"/teams/"+str(rid)+"/fixtures",{"type":kind,"page":page})
        if not payload:
            return
        rows=payload.get("data")
        if not isinstance(rows,list):
            return
        for item in rows:
            if isinstance(item,dict):
                f=parse_fixture(sport,item)
                if f:
                    yield f
        if first_only or not (payload.get("meta") or {}).get("hasNextPage"):
            return
        page+=1


def app_search(db,api,t):
    names=search_names(db,t)
    candidates={}
    complete=True
    for name in names:
        page=0
        while True:
            payload=app_get(api,t["sport"],"/search",{"q":name,"type":"team","page":page},72)
            if payload is None:
                complete=False
                break
            rows=payload.get("data")
            if not isinstance(rows,list):
                return None,"unavailable"
            for hit in rows:
                if isinstance(hit,dict) and hit.get("type")=="team" and hit.get("id") is not None \
                        and matching_sport(hit.get("sport"),t["sport"]) and compatible_profile(t,hit):
                    candidates[str(hit["id"])]=hit
            if not (payload.get("meta") or {}).get("hasNextPage"):
                break
            page+=1
        if not complete:
            break
    if not complete:
        return None,"unavailable"
    exact=[p for p in candidates.values() if exact_profile(t,p,names)]
    if len(exact)==1:
        return exact[0],"found"
    proven=[]
    # No approximate-name merge. Only a matching real fixture can validate an alias.
    for p in exact or (list(candidates.values()) if len(candidates)==1 else []):
        for kind in ("upcoming","recent"):
            fixtures=list(app_fixtures(api,t["sport"],p["id"],kind,first_only=True))
            if same_fixture(db,t,APP,p["id"],fixtures):
                proven.append(p)
                break
        if api.blocked:
            return None,"unavailable"
    if len(proven)==1:
        return proven[0],"found"
    return None,"ambiguous" if candidates else "not_found"


def ai_profile(payload):
    if not isinstance(payload,dict):
        return None
    data=payload.get("data")
    for item in (payload.get("team"),data.get("team") if isinstance(data,dict) else None,data):
        if isinstance(item,dict) and item.get("id") is not None and item.get("name"):
            return item
    return None


def parse_ai_fixture(sport,item):
    f=parse_sportapi(sport,item)
    if not f:
        return None
    if sport=="football":
        f["league_country"]=f.get("league_country") or item.get("league_zone")
        if item.get("kickoff_utc"):
            f["kickoff"]=item["kickoff_utc"]
        elif item.get("datetime"):
            try:
                dt=datetime.fromisoformat(str(item["datetime"]).replace("Z","+00:00"))
                if dt.tzinfo is None:
                    dt=dt.replace(tzinfo=ZoneInfo("Europe/Berlin"))
                f["kickoff"]=dt.astimezone(timezone.utc).isoformat()
            except ValueError:
                f["kickoff"]=None
        elif not item.get("start"):
            f["kickoff"]=None
    return f


def ai_games(sport,payload):
    profile=ai_profile(payload) or {}
    result=[]
    for node in (payload,profile):
        for field in ("upcoming","upcoming_fixtures","next_games","matches","last_games","results","data","games"):
            if not isinstance(node.get(field),list):
                continue
            for item in node[field]:
                if isinstance(item,dict):
                    f=parse_ai_fixture(sport,item)
                    if f:
                        result.append(f)
    return result


def ai_search(db,api,t):
    sport=t["sport"]
    if sport not in ("football","basketball","hockey"):
        return None,"unsupported"
    prefix="" if sport=="football" else "/"+sport
    names=search_names(db,t)
    failures=[]
    for name in names:
        slug="-".join(words(name))
        payload=api.get(sport,prefix+"/teams/slug/"+quote(slug),ttl_hours=72)
        p=ai_profile(payload)
        failures.append(payload is not None or api.last_http_status==404)
        if p and (exact_profile(t,p,names) or
                (compatible_profile(t,p) and same_fixture(db,t,AI,p["id"],ai_games(sport,payload)))):
            return p,"found"
        if api.blocked:
            return None,"unavailable"
    # A previously recorded ID is a valid direct profile query, not another name guess.
    for rid in sources(db,t["id"],AI):
        payload=api.get(sport,prefix+"/teams/"+quote(str(rid)),ttl_hours=72)
        p=ai_profile(payload)
        if p and str(p["id"])==str(rid) and (exact_profile(t,p,names) or
                (compatible_profile(t,p) and same_fixture(db,t,AI,p["id"],ai_games(sport,payload)))):
            return p,"found"
        if api.blocked:
            return None,"unavailable"
    # Cache confirmed negative searches, not transport or quota failures.
    return None,"not_found" if failures and all(failures) else "unavailable"


def fetch_schedules(db,app,ai):
    # Finish identity searches first; then fetch schedules by confirmed external IDs.
    rows=db.execute("""SELECT c.team_id,c.provider,c.remote_id,t.sport,t.name
        FROM team_source_checks c JOIN teams t ON t.id=c.team_id
        WHERE c.state='linked'
        ORDER BY COALESCE((SELECT MAX(p.fetched_at) FROM provider_payloads p
          WHERE p.provider=c.provider AND p.sport=t.sport AND (
            p.endpoint='/teams/'||c.remote_id||'/fixtures'
            OR p.endpoint='/teams/'||c.remote_id
            OR p.endpoint LIKE '/'||t.sport||'/teams/'||c.remote_id||'/games?%'
          )),''),c.team_id,c.provider""").fetchall()
    for r in rows:
        provider,sport,rid=r["provider"],r["sport"],r["remote_id"]
        if owner(db,provider,sport,rid)!=r["team_id"]:
            continue
        if provider==APP and app and not app.blocked:
            if app.remaining is not None and app.remaining<=0:
                app.blocked=True
                continue
            fs=list(app_fixtures(app,sport,rid))
            print(f"  SCHEDULE {r['name']} {provider}: {len(fs)}",flush=True)
        elif provider==AI and ai and not ai.blocked:
            prefix="" if sport=="football" else "/"+sport
            if sport in ("hockey","basketball"):
                now=NOW()
                year=now.year if now.month>=7 else now.year-1
                ep=prefix+"/teams/"+quote(str(rid))+"/games?season="+str(year)+"-"+str((year+1)%100).zfill(2)+"&limit=200"
                payload=ai.get(sport,ep,ttl_hours=8)
            elif sport=="football":
                payload=ai.get(sport,"/teams/"+quote(str(rid)),ttl_hours=8)
            else:
                continue
            print(f"  SCHEDULE {r['name']} {provider}: {len(ai_games(sport,payload or {}))}",flush=True)


def replay(db,ai):
    # Includes responses from interrupted earlier runs. All actual source IDs
    # must already be mapped; no local-name-based team creation or merge.
    pending={}
    now=NOW()
    for r in db.execute("""SELECT provider,sport,endpoint,payload,cache_key
             FROM provider_payloads WHERE provider IN ('sportsapi_app','sportapi')
             ORDER BY fetched_at""").fetchall():
        sport=r["sport"]
        if sport in UNSUPPORTED:
            continue
        try:
            payload=json.loads(r["payload"])
            if not isinstance(payload,dict):
                continue
            if r["provider"]==APP:
                endpoint=r["endpoint"]
                if not (endpoint.startswith("/teams/") and endpoint.endswith("/fixtures") or
                        endpoint in ("/fixtures","/fixtures/summary")):
                    continue
                params=json.loads(r["cache_key"])
                if endpoint.endswith("/fixtures") and endpoint.startswith("/teams/") and params.get("type")!="upcoming":
                    continue
                rows=payload.get("data")
                fixtures=[parse_fixture(sport,x) for x in rows if isinstance(x,dict)] if isinstance(rows,list) else []
            else:
                fixtures=ai_games(sport,payload)
                if isinstance(payload.get("fixture"),dict):
                    f=parse_ai_fixture(sport,payload["fixture"])
                    if f:
                        fixtures.append(f)
            for f in fixtures:
                if not f or f.get("fixture_id") is None:
                    continue
                try:
                    dt=datetime.fromisoformat(str(f["kickoff"]).replace("Z","+00:00"))
                    if dt.tzinfo is None or dt<now:
                        continue
                except (ValueError,TypeError):
                    continue
                k=(r["provider"],sport,str(f["fixture_id"]))
                if k not in pending or (f.get("home_id") is not None and f.get("away_id") is not None):
                    pending[k]=f
        except (ValueError,TypeError,AttributeError):
            continue
    result=Counter()
    for (provider,sport,rid),f in pending.items():
        if db.execute("""SELECT 1 FROM match_external_ids WHERE provider=? AND sport=? AND external_id=?""",
                      (provider,sport,rid)).fetchone():
            result["existing"]+=1
            continue
        if provider==AI and sport=="football" and (f.get("home_id") is None or f.get("away_id") is None or f.get("league_id") is None):
            # Team profiles can return abbreviated fixtures. Fetch the actual fixture,
            # never derive an external opponent ID from a local name.
            if ai and not ai.blocked:
                p=ai.get(sport,"/fixtures/"+quote(rid),ttl_hours=24)
                if p and isinstance(p.get("fixture"),dict):
                    f=parse_ai_fixture(sport,p["fixture"]) or f
        outcome=import_target_fixture(db,known_teams_only=True,**f)
        db.commit()
        result[outcome.status if outcome.status!="skipped" else outcome.reason]+=1
    print("FIXTURE IMPORT:",dict(result),flush=True)


def dedupe_matches(db):
    groups=defaultdict(list)
    for r in db.execute("""SELECT m.id,m.sport,m.competition_id,m.kickoff_utc,
            a.team_id AS home,b.team_id AS away
            FROM canonical_matches m JOIN match_participants a ON a.match_id=m.id AND a.position=1
            JOIN match_participants b ON b.match_id=m.id AND b.position=2
            WHERE a.team_id IS NOT NULL AND b.team_id IS NOT NULL AND a.team_id<>b.team_id
              AND m.competition_id IS NOT NULL"""):
        try:
            dt=datetime.fromisoformat(r["kickoff_utc"].replace("Z","+00:00"))
            if dt.tzinfo is None:
                continue
        except (ValueError,TypeError,AttributeError):
            continue
        groups[(r["sport"],r["competition_id"],r["home"],r["away"])].append((dt,r["id"]))
    count=0
    def match_sources(mid):
        return {r[0] for r in db.execute("SELECT provider FROM match_external_ids WHERE match_id=?",(mid,))}
    for group in groups.values():
        group.sort()
        clusters=[]
        for dt,mid in group:
            if not clusters or (dt-clusters[-1][0][0]).total_seconds()>900:
                clusters.append([])
            clusters[-1].append((dt,mid))
        for cluster in clusters:
            if len(cluster)<2:
                continue
            keep=min((mid for _,mid in cluster),key=lambda m:(BASE not in match_sources(m),m))
            for _,mid in cluster:
                if mid==keep or match_sources(keep)&match_sources(mid):
                    continue
                db.execute("SAVEPOINT fixture_merge")
                try:
                    merge_fixture_records(db,keep,mid)
                    db.execute("RELEASE SAVEPOINT fixture_merge")
                    db.commit()
                    count+=1
                except (ValueError,sqlite3.IntegrityError) as exc:
                    db.execute("ROLLBACK TO SAVEPOINT fixture_merge")
                    db.execute("RELEASE SAVEPOINT fixture_merge")
                    print("MATCH CONFLICT:",exc,flush=True)
    print("Merged duplicate fixtures:",count,flush=True)


def stats(db):
    return db.execute("SELECT COUNT(*) FROM teams").fetchone()[0]


def main():
    if not DB.is_file():
        raise SystemExit("Database not found: "+str(DB))
    load_local_env()
    db=open_db(DB)
    db.execute("PRAGMA foreign_keys=ON")
    backup=DB.with_name(DB.stem+".before_provider_search_"+NOW().strftime("%Y%m%dT%H%M%S%f")+".sqlite3")
    dest=sqlite3.connect(backup)
    try:
        db.backup(dest)
    finally:
        dest.close()
    print("Backup:",backup,flush=True)
    check_table(db)
    before=stats(db)
    # No software-imposed request cap. The existing clients stop on provider
    # 429/401/403; SportsAPI.app also exposes remaining daily quota.
    app=AppApi(db,os.environ["SPORTSAPI_APP_KEY"],2**31-1,7,25,False) if os.getenv("SPORTSAPI_APP_KEY") else None
    ai=AiApi(db,AI,2**31-1,7,25,False) if os.getenv("SPORTAPI_KEY") else None
    if not app and not ai:
        raise SystemExit("Configure SPORTSAPI_APP_KEY and SPORTAPI_KEY")
    ids=[r[0] for r in db.execute("""SELECT t.id FROM teams t
        WHERE EXISTS(SELECT 1 FROM team_external_ids x WHERE x.team_id=t.id)
        ORDER BY NOT EXISTS(SELECT 1 FROM team_external_ids x
            WHERE x.team_id=t.id AND x.provider='api-sports'),t.id""")]
    result=Counter()
    for tid in ids:
        t=row_for(db,tid)
        if not t or t["sport"] in UNSUPPORTED or key(t["name"]) in PLACEHOLDERS:
            continue
        print(f"[{tid}] {t['sport']} / {t['name']}",flush=True)
        for provider,client,lookup in ((APP,app,app_search),(AI,ai,ai_search)):
            if not client or client.blocked:
                continue
            t=row_for(db,tid)
            if not t:
                break
            if sources(db,tid)=={provider} or checked(db,tid,provider):
                continue
            profile,state=lookup(db,client,t)
            if profile:
                merged=attach(db,t,provider,profile)
                if merged is not None:
                    tid=merged
                    result[provider+":linked"]+=1
                else:
                    result[provider+":conflict"]+=1
            else:
                if state in ("not_found","ambiguous","unsupported"):
                    record(db,tid,provider,state)
                result[provider+":"+state]+=1
                print(f"  {provider}: {state}",flush=True)
    # Commit identity changes even when the quota is exhausted.
    dedupe_matches(db)
    replay(db,ai)
    fetch_schedules(db,app,ai)
    replay(db,ai)
    dedupe_matches(db)
    print("\n=== RESULT ===")
    print(f"Teams: {before} -> {stats(db)}")
    print("Search results:",dict(result))
    print("Requests:",APP,app.used if app else 0,AI,ai.used if ai else 0,BASE,0)
    print("Provider stopped:",APP,app.blocked if app else "not configured",
          AI,ai.blocked if ai else "not configured")
    for provider in (APP,AI):
        n=db.execute("""SELECT COUNT(*) FROM teams t WHERE
             EXISTS(SELECT 1 FROM team_external_ids x WHERE x.team_id=t.id AND x.provider='api-sports')
             AND NOT EXISTS(SELECT 1 FROM team_source_checks c WHERE c.team_id=t.id
                            AND c.provider=? AND c.state='linked')""",(provider,)).fetchone()[0]
        print(f"Primary teams not verified by {provider}: {n}")
    errors=db.execute("PRAGMA foreign_key_check").fetchall()
    if errors:
        raise RuntimeError("Foreign key check failed: "+str([tuple(r) for r in errors[:10]]))
    db.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
