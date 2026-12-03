import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from collector_common import main, target, doubles, write, MAPPING
import json
import struct
from urllib.parse import urlencode

class Flat:
    def __init__(self, data):
        self.b = data

    def n(self, p, fmt='I'):
        if p < 0 or p + struct.calcsize('<'+fmt) > len(self.b):
            raise ValueError('FlatBuffers offset out of range')
        return struct.unpack_from('<'+fmt, self.b, p)[0]

    def field(self, t, k):
        v = t - self.n(t, 'i')
        length = self.n(v, 'H')
        offset = self.n(v+4+2*k, 'H') if 4+2*k < length else 0
        return t+offset if offset else None

    def val(self, t, k, fmt='I'):
        f = self.field(t,k)
        return self.n(f,fmt) if f is not None else 0

    def vec(self,t,k):
        f = self.field(t,k)
        if f is None:
            return []
        p = f+self.n(f)
        count = self.n(p)
        if count > (len(self.b)-p-4)//4:
            raise ValueError('Invalid vector length')
        return [q+self.n(q) for q in range(p+4,p+4+4*count,4)]

    def string(self,t,k):
        f = self.field(t,k)
        if f is None or not self.n(f):
            return ''
        p = f+self.n(f)
        length = self.n(p)
        if p+4+length > len(self.b):
            raise ValueError('Invalid string length')
        return self.b[p+4:p+4+length].decode('utf-8')

    def decode(self):
        r = self.n(0)
        catalog = {name: [{'id': self.val(t,0), 'name': self.string(t,2),
                          **({'category_id': self.val(t,5)} if name=='tournaments' else {})}
                         for t in self.vec(r,k)]
                   for k,name in enumerate(('sports','categories','tournaments'))}
        events = []
        for t in self.vec(r,3):
            e = dict(id=self.val(t,0), sport_id=self.val(t,8),
                     category_id=self.val(t,9), tournament_id=self.val(t,10),
                     scheduled=self.val(t,11,'Q'),
                     tracker_ref=self.string(t,33),
                     competitors=[dict(id=self.val(c,0),name=self.string(c,1))
                                  for c in self.vec(t,14)], markets=[])
            for m in self.vec(t,15):
                e['markets'].append(dict(id=self.val(m,0),specifiers=self.string(m,1),
                    outcomes=[dict(id=self.val(q,0),odds=self.val(q,1)/100,
                                   binary_field3_present=self.field(q,3) is not None)
                              for q in self.vec(m,7)]))
            events.append(e)
        return catalog, events


BASE = "https://winline.kz"
SPORTS = {149:"football",167:"tennis",10:"basketball",102:"hockey",172:"volleyball"}


def collect(run):
    # Public application configuration, no personal account or login.
    raw=run.get("app_config.tmp",BASE+"/js/env.js")
    try:
        text=raw.decode("utf-8")
        config=json.loads(text[text.index("{"):text.rindex("}")+1])
        headers={"x-access-token":config["SPORTSBOOK_KEY"],"x-application-id":"unknown",
                 "Referer":BASE+"/","Origin":BASE}
    finally:
        (run.root/"app_config.tmp").unlink(missing_ok=True)
    run.attempt(run.get_json,"dictionaries/marketbook.json","https://assets.winline.kz/kz/prod/marketbook-505.json")
    page=1
    ids=set()
    while True:
        params={"query[provider]":"internal","query[state]":1,"page":page,"pageSize":5000,
                "fields[0]":"id","fields[1]":"name","lang":"ru","fallbackLang":"en"}
        d=run.attempt(run.get_json,f"dictionaries/outcomes-{page}.json",BASE+"/sb/api/outcomes/list?"+urlencode(params),headers=headers)
        if d is None:
            break
        new={x["id"] for x in d["rows"]}
        if d["page"]!=page or ids.intersection(new):
            run.issue("Outcome dictionary pagination mismatch")
            break
        ids.update(new)
        if page>=d["totalPages"]:
            if len(ids)!=d["total"]:
                run.issue("Outcome dictionary count mismatch")
            break
        page+=1
    raw=run.get("winline-events.bin",BASE+"/cormache/sb-actual?version=3&platform=mobile&language=ru")
    catalog,events=Flat(raw).decode()
    write(run.root/"catalog.json",catalog)
    cats={x["id"]:x["name"] for x in catalog["categories"]}
    tournaments={x["id"]:x for x in catalog["tournaments"]}
    chosen={}
    for e in events:
        sport=SPORTS.get(e["sport_id"])
        if not sport or e["scheduled"]<=run.now.timestamp()*1000:
            continue
        t=tournaments.get(e["tournament_id"])
        if t is None:
            run.issue(f"Unknown tournament {e['tournament_id']}")
            continue
        country=cats.get(t["category_id"],"")
        if target("winline",sport,t["id"],t["name"],country):
            chosen[e["id"]]=e
    write(run.root/"events.json",list(chosen.values()))
    for sid,sport in SPORTS.items():
        rows=[e for e in chosen.values() if e["sport_id"]==sid]
        run.report["coverage"][sport]={"events":len(rows),"tournaments":len({e["tournament_id"] for e in rows}),
            "known_ids_absent":sorted({i for r in MAPPING["competitions"] if r["sport"]==sport for i in r["winline"]}-{str(e["tournament_id"]) for e in events if e["sport_id"]==sid})}
    received=0
    for eid,e in chosen.items():
        body={"query":{"id":eid},"with":["competitors.players","markets","match.venue"],
              "userId":None,"withQuery":{},"lang":"ru","fallbackLang":"en","raw":False}
        d=run.attempt(run.get_json,f"matches/{eid}.json",BASE+"/sb/api/kz/actual",body=body,headers=headers)
        if d is None:
            continue
        if not isinstance(d,list) or len(d)!=1 or d[0]["id"]!=eid:
            run.issue(f"{eid}: unexpected detail response")
            continue
        received+=1
        n=len(d[0].get("markets") or [])
        if d[0].get("activeMarketsCount") is not None and d[0]["activeMarketsCount"]!=n:
            run.issue(f"{eid}: {n}/{d[0]['activeMarketsCount']} markets")
    run.report["matches"]={"expected":len(chosen),"received":received}


if __name__=="__main__":
    raise SystemExit(main("winline",collect))
