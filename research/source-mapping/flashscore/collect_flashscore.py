import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from collector_common import main, target, write, doubles, UTC
import datetime as dt
import json
import re
from urllib.parse import urlencode

WEB = "https://www.flashscore.com"
BASE = "https://2.flashscore.ninja/2/x/feed/"
GQL = "https://2.ds.lsapp.eu/pq_graphql"
SPORTS = {"football":1,"hockey":4,"basketball":3,"tennis":2,"volleyball":12}
HEADERS = {"x-fsign":"SW9D1eZo","Referer":WEB+"/"}
FOOTBALL = """england/premier-league england/championship england/league-one
germany/bundesliga germany/2-bundesliga spain/laliga spain/laliga2 italy/serie-a italy/serie-b
netherlands/eredivisie france/ligue-1 france/ligue-2 portugal/liga-portugal turkey/super-lig
saudi-arabia/saudi-professional-league russia/premier-league switzerland/super-league usa/mls
europe/champions-league europe/europa-league europe/conference-league europe/uefa-nations-league
europe/euro asia/asian-cup africa/africa-cup-of-nations south-america/copa-america
north-central-america/gold-cup world/world-championship""".split()
# Known paths plus candidates for competitions not in today's feed.
CLUBS = {
    "football": FOOTBALL,
    "hockey": "usa/nhl usa/ahl russia/khl".split(),
    "basketball": """usa/nba europe/euroleague europe/euroleague-women europe/eurocup europe/eurocup-women
europe/champions-league russia/vtb-united-league spain/acb spain/liga-femenina-women
italy/serie-a italy/serie-a1-women russia/premier-league-women turkey/super-lig turkey/super-lig-women
france/elite france/ligue-feminine-women australia/nbl australia/wnbl-women""".split(),
    "volleyball": """russia/superleague russia/superleague-women poland/plusliga poland/tauron-liga-women
germany/1-bundesliga germany/1-bundesliga-women turkey/efeler-ligi turkey/sultanlar-ligi-women
brazil/superliga brazil/superliga-women argentina/liga-a1 argentina/liga-femenina-women
japan/sv-league japan/sv-league-women south-korea/volleyball-league south-korea/volleyball-league-women
france/ligue-a france/ligue-a-women italy/superlega italy/serie-a1-women spain/superliga spain/superliga-women
europe/champions-league europe/champions-league-women europe/cev-cup europe/cev-cup-women
europe/challenge-cup europe/challenge-cup-women""".split(),
    "tennis": []
}


def records(data):
    if not data:
        return []
    return [[field.split("÷",1) for field in row.split("¬") if "÷" in field]
            for row in data.decode("utf-8-sig").split("~") if "÷" in row]


def first(row):
    result={}
    for k,v in row:
        result.setdefault(k,v)
    return result


def events(data):
    league={}
    leagues=[]
    matches=[]
    for row in records(data):
        r=first(row)
        if "ZA" in r:
            league=r
            leagues.append(r)
        if re.fullmatch(r"[A-Za-z0-9]+",r.get("AA","")):
            matches.append(dict(r,league=league))
    return leagues,matches


def timestamp(value):
    try:
        n=int(value)
        return n if 946684800<=n<=4102444800 else None
    except (ValueError,TypeError):
        return None


def header(html):
    block=html.split("leaguePageHeaderData",1)
    if len(block)!=2:
        return {}
    return {k:m.group(1) for k in ("tournamentId","tournamentStageId","tournamentTemplateId")
            if (m:=re.search(r'\b'+k+r'\s*:\s*"([A-Za-z0-9]+)"',block[1][:2500]))}


def initial_feeds(html):
    out={}
    for m in re.finditer(r'cjs\.initialFeeds\[["\']([^"\'\n]+)["\']\]\s*=\s*\{\s*data:\s*\x60((?:\\.|[^\x60\\])*)\x60([^}]*?)\}',html,re.S):
        name,raw,meta=m.groups()
        raw=raw.replace("\\\x60","\x60").replace(r"\$","$").replace(r"\/","/").replace(r"\\","\\")
        count=re.search(r"allEventsCount\s*:\s*(\d+)",meta)
        season=re.search(r'seasonId\s*:\s*["\']?([A-Za-z0-9]+)',meta)
        _,rows=events(raw.encode("utf-8"))
        out[name]=(rows,int(count[1]) if count else None,season[1] if season else None)
    return out


def collect(run):
    start=int(run.now.timestamp())
    end=start+86400
    def feed(file,ep):
        return run.attempt(run.get,file,BASE+ep,headers=HEADERS)
    def gql(folder,op,eid,name):
        d=run.attempt(run.get_json,folder+"/"+name+".json",GQL+"?"+urlencode({"_hash":op,"eventId":eid,"projectId":2}))
        if d is not None and d.get("errors"):
            run.issue(f"{eid}: {name} GraphQL error")
    def selected(sport,l):
        return target("flashscore",sport,l.get("ZEE",""),l.get("ZA",""),l.get("ZY",""),l.get("ZL",""))

    pools={s:{} for s in SPORTS}
    season_history={s:{} for s in SPORTS}
    paths={s:{"/"+s+"/"+p+"/" for p in CLUBS[s]} for s in SPORTS}
    for sport,sid in SPORTS.items():
        # Today and tomorrow; yesterday provides newly finished results.
        league_catalog={}
        for day in (-1,0,1):
            data=feed(f"{sport}/daily_{day}.txt",f"f_{sid}_{day}_5_en_1")
            leagues,rows=events(data)
            for l in leagues:
                if selected(sport,l):
                    league_catalog[l.get("ZEE")]=l
                    p=l.get("ZL","")
                    if re.fullmatch(r"/"+sport+r"/[a-z0-9-]+/[a-z0-9-]+/",p):
                        paths[sport].add(p)
            for e in rows:
                if selected(sport,e["league"]):
                    pools[sport][e["AA"]]=e
        write(run.root/f"{sport}/catalog.json",list(league_catalog.values()))
        feed(f"{sport}/news.raw",f"nl_{sid}_59")
        run.report["coverage"][sport]={"daily_events":len(pools[sport]),"tournaments":[]}

    for sport,sid in SPORTS.items():
        for path in sorted(paths[sport]):
            folder=sport+"/leagues/"+path.strip("/").replace("/","_")
            info={"path":path}
            run.report["coverage"][sport]["tournaments"].append(info)
            for typ,prefix in (("fixtures","tf"),("results","tr")):
                raw=run.attempt(run.get,folder+"/"+typ+".html",WEB+path+typ+"/")
                if raw is None:
                    continue
                html=raw.decode("utf-8",errors="replace")
                meta=header(html)
                if len(meta)!=3:
                    run.issue(f"{path}: tournament header missing")
                    continue
                info.update(meta)
                blocks=initial_feeds(html)
                block=blocks.get(typ) or blocks.get("summary-"+typ)
                if not block:
                    info[typ]={"status":"no embedded feed; availability not confirmed"}
                    run.issue(f"{path}: no {typ} feed")
                    continue
                rows,declared,season=block
                index={e["AA"]:e for e in rows}
                league=rows[0]["league"] if rows else {}
                country=league.get("ZB")
                template=meta["tournamentTemplateId"]
                if rows and league.get("ZEE")!=template:
                    run.issue(f"{path}: template mismatch")
                    continue
                page=1
                while declared is not None and len(index)<declared:
                    if not season or not country:
                        run.issue(f"{path}: missing pagination identifiers")
                        break
                    more=feed(folder+f"/{typ}_{page}.txt",f"{prefix}_{sid}_{country}_{template}_{season}_{page}_5_en_1")
                    _,extra=events(more)
                    previous=len(index)
                    for e in extra:
                        if e["league"].get("ZEE")==template:
                            index[e["AA"]]=e
                    if len(index)==previous:
                        run.issue(f"{path}: {typ} pagination stopped at {len(index)}/{declared}")
                        break
                    page+=1
                info[typ]={"expected":declared,"received":len(index),"season_id":season}
                if declared is None:
                    run.issue(f"{path}: {typ} total not provided")
                elif len(index)!=declared:
                    run.issue(f"{path}: {typ} {len(index)}/{declared}")
                write(run.root/(folder+"/"+typ+".json"),list(index.values()))
                pools[sport].update(index)
                if typ=="results":
                    season_history[sport].update(index)
            if sport!="tennis" and info.get("tournamentId") and info.get("tournamentStageId"):
                tid,stage=info["tournamentId"],info["tournamentStageId"]
                data=feed(folder+"/table_sections.txt",f"tx_{tid}_{stage}")
                if any(k=="TB" and "1" in v.split(",") for row in records(data) for k,v in row):
                    feed(folder+"/standings.txt",f"to_{tid}_{stage}_1")

    def detail(sport,eid,event=None,history=False):
        folder=f"{sport}/matches/{eid}"
        state=feed(folder+"/state.txt",f"dc_1_{eid}")
        if not state:
            run.issue(f"{eid}: no state")
            return []
        tags=first([p for row in records(state) for p in row])
        flags={v for row in records(state) for k,val in row if k=="DX" for v in val.split(",")}
        if event:
            event=dict(event)
            if timestamp(tags.get("DC")):
                event["AD"]=tags["DC"]
            write(run.root/(folder+"/event.json"),event)
        feed(folder+"/summary.txt",f"df_sui_1_{eid}")
        for flag,name,ep in (("ST","statistics","df_st"),("PS","player_statistics","df_psn"),("NF","match_news","df_nf"),("MR","match_report","df_mr")):
            if flag in flags:
                if flag=="PS" and event and event.get("AB")=="1":
                    ep="df_psp"
                feed(folder+"/"+name+".raw",f"{ep}_1_{eid}")
        if "LI" in flags:
            gql(folder,"dlie2",eid,"lineups")
        if not history:
            if "PLI" in flags:
                gql(folder,"dplie",eid,"predicted_lineups")
            if sport in ("football","hockey","basketball"):
                gql(folder,"dmpe2",eid,"missing_players")
            if "LT" in flags and sport!="tennis":
                feed(folder+"/standings.txt",f"df_to_1_{eid}_1")
            raw=feed(folder+"/h2h.txt",f"df_hh_1_{eid}")
            h2h=[first(r) for r in records(raw) if "KP" in first(r)]
            cutoff=min(timestamp((event or {}).get("AD")) or start,start)
            past=[r for r in h2h if timestamp(r.get("KC")) is not None and int(r["KC"])<cutoff
                  and r.get("AC") in ("3","10","11") and r["KP"]!=eid]
            write(run.root/(folder+"/history.json"),past)
            return past
        return []

    for sport,pool in pools.items():
        write(run.root/f"{sport}/events.json",list(pool.values()))
        upcoming=[e for e in pool.values() if e.get("AB")=="1" and
                  timestamp(e.get("AD")) is not None and start<=int(e["AD"])<=end]
        # Include finished games from the last day for result updates.
        recent=[e for e in pool.values() if e.get("AB") in ("3","10","11") and
                timestamp(e.get("AD")) is not None and start-86400<=int(e["AD"])<=start]
        unique={e["AA"]:e for e in upcoming+recent}
        old={}
        participants=set()
        for eid,e in unique.items():
            past=detail(sport,eid,e)
            for pid in (e.get("PX"),e.get("PY")):
                if not pid:
                    continue
                participants.add(pid)
                candidates={r["KP"]:r for r in past if pid in (r.get("UQ"),r.get("UO"))}
                for r in sorted(candidates.values(),key=lambda r:int(r["KC"]),reverse=True)[:4]:
                    old[r["KP"]]=r
        for eid in old.keys()-unique.keys():
            detail(sport,eid,pool.get(eid),history=True)
        for pid in sorted(participants):
            if re.fullmatch(r"[A-Za-z0-9]+",pid):
                feed(f"{sport}/participants/{pid}_news.raw",f"pnf_{pid}")
        run.report["coverage"][sport].update(calendar_events=len(pool),upcoming_24h=len(upcoming),
              recent_finished=len(recent),history_matches=len(old),participants=len(participants))

    for tour in ("atp","wta"):
        raw=run.attempt(run.get,f"tennis/rankings/{tour}.html",WEB+f"/tennis/rankings/{tour}/")
        if raw:
            ids=set(re.findall(r'(?i)(?:rankingId|ranking_id)["\']?\s*[:=]\s*["\']?([A-Za-z0-9]+)',raw.decode("utf-8",errors="replace")))
            if len(ids)==1:
                feed(f"tennis/rankings/{tour}.raw",f"ran_{ids.pop()}_1")
            else:
                run.issue(f"{tour}: ranking ID not found")


if __name__=="__main__":
    raise SystemExit(main("flashscore",collect))
