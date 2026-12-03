import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from collector_common import main, target, write, MAPPING

BASE = "https://1xbet.kz/service-api/main-line-feed/v3/"
SPORTS = {"football":1,"hockey":2,"basketball":3,"tennis":4,"volleyball":6}
CDN = "https://v3.traincdn.com/genfiles/cms/betstemplates/v2/"


def leaves(nodes):
    for node in nodes:
        if node.get("subLigas"):
            yield from leaves(node["subLigas"])
        else:
            yield node


def ordinary(game):
    return (game.get("homeAwayFlag") is not True
            and game.get("id")==game.get("mainGameId")
            and game.get("opponent1",{}).get("opps")
            and game.get("opponent2",{}).get("opps"))


def collect(run):
    query="fcountry=82&gr=664&lng=ru&ref=78"
    # selectedMs expands ligas only for the requested sport. The unselected
    # sports in the same response contain counts, not tournament records.
    catalog={}
    all_events={}
    seeds={"football":88637,"hockey":30619,"basketball":13589,"tennis":2330105,"volleyball":946219}
    for sport,sid in SPORTS.items():
        cid=seeds[sport]
        selection=f"1.{sid}.{cid},2.{sid}.{cid},10.{sid}.{cid}"
        data=run.get_json(f"catalog-{sport}.json",BASE+"leftMenuSports?"+query+"&selectedMs="+selection)
        section=next(s for s in data if s["menuSectionId"]==2)
        src=next((s for s in section["sports"] if s["id"]==sid),None)
        if src is None:
            run.report["coverage"][sport]={"status":"not in current catalog"}
            continue
        if "ligas" not in src:
            run.issue(f"{sport}: tournament list missing in expanded catalog (declared {src.get('champsCount')})")
            continue
        leagues=list(leaves(src["ligas"]))
        if src.get("champsCount") is not None and len(leagues)!=src["champsCount"]:
            run.issue(f"{sport}: {len(leagues)}/{src['champsCount']} tournaments")
        catalog[sport]=[{k:v for k,v in l.items() if k!="games"} for l in leagues]
        chosen=[l for l in leagues if target("xbet",sport,l["id"],l.get("nameEng","")+" "+l.get("name",""),l.get("countryNameEng",""))]
        run.report["coverage"][sport]={"catalog":len(leagues),"selected":len(chosen),
            "known_ids_absent":sorted({i for r in MAPPING["competitions"] if r["sport"]==sport for i in r["xbet"]}-{str(l["id"]) for l in leagues}),
            "tournaments":[]}
        for league in chosen:
            cid=league["id"]
            selection=f"1.{sid}.{cid},2.{sid}.{cid},10.{sid}.{cid}"
            d=run.attempt(run.get_json,f"events/{sid}-{cid}.json",BASE+"leftMenuSports?"+query+"&selectedMs="+selection)
            if d is None:
                continue
            s=next((s for s in d if s["menuSectionId"]==2),{})
            sp=next((s for s in s.get("sports",[]) if s["id"]==sid),{})
            item=next((l for l in leaves(sp.get("ligas",[])) if l["id"]==cid),None)
            if item is None:
                run.issue(f"Tournament {cid} disappeared during collection")
                continue
            games={g["id"]:g for g in item.get("games",[])}
            expected=item.get("gamesCount")
            if expected is not None and len(games)<expected:
                more=run.attempt(run.get_json,f"events/{sid}-{cid}-list.json",
                    BASE+f"games1x2?cfView=3&count={max(40,expected)}&countryFirst=true&grMode=4&"+query+"&selectedMs="+selection)
                if isinstance(more,list):
                    for g in more:
                        if g.get("liga",{}).get("id")==cid:
                            games[g["id"]]=g
                if len(games)<expected:
                    run.issue(f"Tournament {cid}: {len(games)}/{expected} events, pagination not confirmed")
            rows=[g for g in games.values() if ordinary(g) and g.get("startTs",0)>run.now.timestamp()]
            for g in rows:
                all_events[g["id"]]=g
            run.report["coverage"][sport]["tournaments"].append({"id":cid,"name":league["name"],"declared":expected,"received":len(games),"matches":len(rows)})
    write(run.root/"catalog.json",catalog)
    write(run.root/"events.json",list(all_events.values()))
    groups=set()
    received=0
    incomplete=[]
    for eid,game in all_events.items():
        count=max(250,game.get("eventsCount") or 0)
        card=run.attempt(run.get_json,f"matches/{eid}.json",
            BASE+f"gameEvents?cfView=3&countEvents={count}&fcountry=82&gameId={eid}&gr=665&grMode=4&lng=ru&marketType=1&ref=78")
        if card is None:
            continue
        if card.get("id")!=eid or card.get("mainGameId")!=eid:
            run.issue(f"{eid}: wrong card ID")
            continue
        received+=1
        sections=[card,*card.get("subGamesForMainGame",[])]
        for block in sections:
            groups.update(g["groupId"] for g in block.get("eventGroups",[]))
        n=sum(len(row) for g in card.get("eventGroups",[]) for row in g.get("events",[]))
        expected=card.get("eventsCount")
        expected_subs={g["id"] for g in game.get("subGamesForMainGame",[])}
        actual_subs={g["id"] for g in sections[1:]}
        if (expected is not None and n<expected) or card.get("isEventAll") is False or expected_subs-actual_subs or len(actual_subs)<(card.get("subGamesCount") or 0):
            incomplete.append(eid)
            run.issue(f"{eid}: full odds coverage not confirmed ({n}/{expected}, subgames {len(actual_subs)})")
    run.report["matches"]={"expected":len(all_events),"received":received,"incomplete_odds":incomplete}
    model=run.attempt(run.get_json,"dictionaries/map.json",CDN+"bets_model_map_short_ru.json")
    if isinstance(model,dict):
        parts={str(k) for k,v in model.items() if isinstance(v,list) and len(v)==2 and any(v[0]<=g<=v[1] for g in groups)}
        if any(g<=3 for g in groups):
            parts.add("0")
        for part in sorted(parts,key=int):
            run.attempt(run.get_json,f"dictionaries/part-{part}.json",CDN+f"bets_model_short_ru_{part}.json")


if __name__=="__main__":
    raise SystemExit(main("xbet",collect))
