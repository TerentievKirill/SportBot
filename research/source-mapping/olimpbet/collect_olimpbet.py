import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from collector_common import main, target, doubles, write, MAPPING
from urllib.parse import urlencode
from datetime import timezone, timedelta

BASE = "https://olimpbet.kz/api/"
SPORTS = {"football":100,"tennis":101,"basketball":102,"hockey":103,"volleyball":104}
STATUSES = ("TRADING","SUSPENDED","PLANNING","OPEN")
SORT = ("sportOrder.asc","tournamentTagOrder.asc","tournamentWeight.topEvent.desc")


def collect(run):
    scheduled = run.now.astimezone(timezone(timedelta(hours=5))).isoformat(timespec="minutes")
    def get(ep, params, file):
        return run.get_json(file, BASE+ep+"?"+urlencode(params,doseq=True))
    def pages(ep, params, folder, catalog=False):
        result, seen, cursors = {}, set(), set()
        extra = []
        page = 0
        while True:
            page += 1
            data = get(ep, params+extra, f"{folder}/{page:03}.json")
            new = 0
            for row in data["items"]:
                if row["id"] not in seen:
                    new += 1
                seen.add(row["id"])
                result[row["id"]] = row
            key = data["paginationKey" if catalog else "paginationKeyForward"]
            if not key:
                return list(result.values())
            if key in cursors or (page>1 and not new):
                raise ValueError(f"{folder}: pagination did not advance")
            cursors.add(key)
            extra = [("page-key",key)]+([] if catalog else [("page-key-direction","FORWARD")])

    for d in ("sports","countries","markets","outcome-categories","market-categories","market-groups","virtual-categories","match-phases"):
        run.attempt(get,d,[("locale","ru")],f"dictionaries/{d}.json")
    catalog, selected = {}, []
    for sport,sid in SPORTS.items():
        params = [("locale","ru"),("sport-ids",sid),("scheduled-from",scheduled),
                  ("include-subsports","true"),("event-liveliness","false"),
                  *[("event-statuses",s) for s in STATUSES],
                  *[("sort",s) for s in (*SORT,"tournamentName.asc")],
                  ("page-size",200),("event-kinds","GENERAL")]
        rows = run.attempt(pages,"v2/tournaments",params,f"catalogs/{sid}",True)
        if rows is None:
            continue
        catalog[sport]=rows
        chosen=[x for x in rows if x["kind"]=="GENERAL" and target("olimpbet",sport,x["id"],x["name"])]
        selected.extend((sport,x) for x in chosen)
        run.report["coverage"][sport]={"catalog":len(rows),"selected":len(chosen),
            "unselected":[{"id":x["id"],"name":x["name"]} for x in rows if x not in chosen],
            "known_ids_absent":sorted({i for r in MAPPING["competitions"] if r["sport"]==sport for i in r["olimpbet"]}-{str(x["id"]) for x in rows})}
    write(run.root/"catalog.json",catalog)
    all_events={}
    for sport,t in selected:
        tid=t["id"]
        params=[("locale","ru"),("include-subsports","true"),("tournament-ids",tid),
                ("statuses",",".join(STATUSES)),("live","false"),("scheduled-from",scheduled),
                ("has-line-outcomes","true"),("kinds","GENERAL"),
                *[("sort",s) for s in (*SORT,"tournamentId.asc","scheduledAt.asc","eventWeight.topEvent.desc")],
                ("page-size",20)]
        rows=run.attempt(pages,"v2/events",params,f"events/{tid}")
        if rows is None:
            continue
        for x in rows:
            if x["kind"]=="GENERAL" and x.get("baseEventId") is None and (x.get("eventType") or {}).get("code")=="Main":
                all_events[x["id"]]=x
    write(run.root/"events.json",list(all_events.values()))
    received=0
    for eid in all_events:
        card=run.attempt(get,f"events/{eid}",[("locale","ru"),("with-linked-events","true")],f"matches/{eid}.json")
        if card is None:
            continue
        if card.get("id")!=eid:
            run.issue(f"{eid}: wrong card ID")
            continue
        received+=1
        for item in [card,*(card.get("linkedEvents") or [])]:
            odds=sum(len(m.get("probabilities") or []) for m in (item.get("probabilities") or {}).get("markets",[]))
            if item.get("outcomesCount") is not None and item["outcomesCount"]!=odds:
                run.issue(f"{eid}/{item.get('id',item.get('eventId'))}: {odds}/{item['outcomesCount']} outcomes")
    run.report["matches"]={"expected":len(all_events),"received":received}


if __name__=="__main__":
    raise SystemExit(main("olimpbet",collect))
