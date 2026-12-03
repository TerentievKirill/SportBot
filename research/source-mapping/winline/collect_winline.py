"""Winline research collector. Run only with permission for automated access.
Uses previously obtained dictionaries; no credentials, retries or access workarounds.
Binary schema is inferred from samples, not an official FlatBuffers schema.
"""
import argparse
import collections
import datetime as dt
import json
import math
import pathlib
import re
import shutil
import struct
import subprocess

SPORTS = {149: 92, 167: 1000755819, 10: 88, 102: 96, 172: 65943094}
BASE = 'https://winline.kz'
LINE = BASE + '/cormache/sb-actual?version=3&platform=mobile&language=ru'
DETAIL = BASE + '/sb/api/kz/actual'


def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))


def write(p, obj):
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')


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


def dictionaries(folder):
    book = read(folder/'winline-marketbook.json')
    files = sorted(folder.glob('winline-outcomes-*.json'))
    pages = [read(p) for p in files]
    if not pages:
        raise ValueError('No outcome dictionary pages')
    total = pages[0]['total']
    count = pages[0]['totalPages']
    if sorted(p['page'] for p in pages) != list(range(1,count+1)):
        raise ValueError('Missing/duplicate dictionary pages')
    if any(p['total']!=total or p['totalPages']!=count for p in pages):
        raise ValueError('Dictionary metadata changed between pages')
    rows = [r for p in pages for r in p['rows']]
    ids = {r['id']:r['name'] for r in rows}
    if len(rows)!=total or len(ids)!=total:
        raise ValueError('Dictionary row count or uniqueness mismatch')
    return book, ids


def audit(e,book,ids, binary=False):
    markets = e['markets']
    outcomes = [(m,o) for m in markets for o in m['outcomes']]
    keys = collections.Counter((m['id'],m['specifiers'],o['id']) for m,o in outcomes)
    result = dict(id=e['id'],sport_id=e['sport_id'],market_count=len(markets),
                  outcome_count=len(outcomes),odds_equal_one=sum(o['odds']==1 for m,o in outcomes),
                  invalid_odds=sum(not isinstance(o['odds'],(float,int)) or not math.isfinite(o['odds']) or o['odds']<1 for m,o in outcomes),
                  duplicate_keys=sum(n-1 for n in keys.values()),
                  unknown_market_ids=sorted({m['id'] for m in markets if str(m['id']) not in book['marketTable']}),
                  unknown_outcome_ids=sorted({o['id'] for m,o in outcomes if o['id'] not in ids}))
    if not binary:
        result.update(declared_markets=e.get('activeMarketsCount'),
                      market_count_matches=e.get('activeMarketsCount')==len(markets),
                      active_outcomes=sum(o.get('active') is True for m,o in outcomes),
                      active_odds_equal_one=sum(o.get('active') is True and o['odds']==1 for m,o in outcomes),
                      players=sum(len(c.get('players') or []) for c in e.get('competitors',[])))
    return result


def compare(b,e):
    full = {(m['id'],m['specifiers'],o['id']):o for m in e['markets'] for o in m['outcomes']}
    pairs = [(m['id'],m['specifiers'],o['id'],o['odds']) for m in b['markets'] for o in m['outcomes']]
    return dict(binary_outcomes=len(pairs), matched=sum(k[:3] in full for k in pairs),
                equal_prices=sum(k[:3] in full and k[3]==full[k[:3]]['odds'] for k in pairs))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dict-dir',type=pathlib.Path,default=pathlib.Path('.'))
    ap.add_argument('--offline',type=pathlib.Path,help='Folder with winline-events.bin and winline-match*.json')
    ap.add_argument('--output',type=pathlib.Path,default=pathlib.Path('research_raw/winline'))
    ap.add_argument('--catalog-only',action='store_true')
    ap.add_argument('--event-ids',nargs='+',type=int,help='Explicit limited sample, maximum five events')
    args=ap.parse_args()
    if args.event_ids and len(args.event_ids)>5: ap.error('Research sample: maximum five events')
    now=dt.datetime.now(dt.timezone.utc)
    out=args.output/now.strftime('%Y%m%dT%H%M%S_%fZ');out.mkdir(parents=True)
    report={'started_utc':now.isoformat(),'offline':bool(args.offline),'requests':[], 'complete_run':False,'cards':[]}
    def fetch(url,dest,body=None):
        curl=shutil.which('curl.exe') or shutil.which('curl')
        if not curl: raise RuntimeError('curl not found')
        cmd=[curl,'-sS','--max-time','60','-w','%{http_code}','-o',str(dest),'-H','Accept: application/json' if body else 'Accept: */*']
        if body is not None:
            bodypath=out/'request.json';write(bodypath,body)
            cmd+=['-X','POST','-H','Content-Type: application/json','--data-binary','@'+str(bodypath)]
        p=subprocess.run(cmd+[url],capture_output=True,text=True)
        report['requests'].append(dict(url=url,http=p.stdout.strip(),exit=p.returncode,file=dest.name,observed_utc=dt.datetime.now(dt.timezone.utc).isoformat()))
        print(p.stdout.strip(),dest.name,flush=True)
        if p.returncode or p.stdout.strip()!='200': raise RuntimeError('Request failed; stopping without retry')
    try:
        book,ids=dictionaries(args.dict_dir)
        report['dictionary']={'marketbook_types':len(book['marketTable']),'outcomes':len(ids)}
        raw=out/'winline-events.bin'
        if args.offline: shutil.copyfile(args.offline/raw.name,raw)
        else: fetch(LINE,raw)
        catalog,events=Flat(raw.read_bytes()).decode()
        index={e['id']:e for e in events}
        if len(index)!=len(events): raise ValueError('Duplicate binary event IDs')
        write(out/'catalog.json',catalog);write(out/'events.json',events)
        report['catalog']={k:len(v) for k,v in catalog.items()}
        checks=[audit(e,book,ids,True) for e in events]
        report['binary']={'events':len(events),'markets':sum(c['market_count'] for c in checks),'outcomes':sum(c['outcome_count'] for c in checks),
                          'unknown_market_ids':sorted({i for c in checks for i in c['unknown_market_ids']}),
                          'unknown_outcome_ids':sorted({i for c in checks for i in c['unknown_outcome_ids']}),
                          'duplicate_keys':sum(c['duplicate_keys'] for c in checks),'invalid_odds':sum(c['invalid_odds'] for c in checks),
                          'odds_equal_one':sum(c['odds_equal_one'] for c in checks)}
        report['sports']={str(s):{'events':sum(c['sport_id']==s for c in checks),'outcomes':sum(c['outcome_count'] for c in checks if c['sport_id']==s)} for s in SPORTS}
        files=[]
        if not args.catalog_only:
            if args.offline:
                for f in sorted(args.offline.glob('winline-match*.json')):
                    dest=out/f.name;shutil.copyfile(f,dest);files.append(dest)
            else:
                selected=args.event_ids or []
                if not args.event_ids:
                    for s,t in SPORTS.items():
                        candidates=[e for e in events if e['sport_id']==s and e['tournament_id']==t and len(e['competitors'])==2 and e['scheduled']>now.timestamp()*1000 and e['markets']]
                        if candidates: selected.append(min(candidates,key=lambda e:e['scheduled'])['id'])
                        else: print('No upcoming sample in tournament',t)
                for eid in selected:
                    if eid not in index: raise ValueError(f'Event {eid} missing in current line')
                    dest=out/f'winline-match-{eid}.json'
                    fetch(DETAIL,dest,{'query':{'id':eid},'with':['competitors.players','markets','match.venue'],'userId':None,'withQuery':{},'lang':'ru','fallbackLang':'en','raw':False})
                    d=read(dest)
                    if not isinstance(d,list) or len(d)!=1 or d[0]['id']!=eid: raise ValueError('Unexpected detail response')
                    files.append(dest)
            for f in files:
                d=read(f)
                if not isinstance(d,list) or len(d)!=1: raise ValueError('Unexpected detail response')
                e=d[0];c=audit(e,book,ids)
                c['product']=e.get('product')
                c['comparison']=compare(index[e['id']],e) if e['id'] in index else None
                report['cards'].append(c)
                print('Card',e['id'],c['market_count'],c['outcome_count'],c['comparison'])
        report['complete_run']=True
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,struct.error) as exc:
        report['error']=str(exc);print('STOP:',exc)
    finally:
        report['finished_utc']=dt.datetime.now(dt.timezone.utc).isoformat()
        write(out/'manifest.json',report);print('Manifest:',out/'manifest.json')
    return 0 if report['complete_run'] else 1


if __name__=='__main__':
    raise SystemExit(main())
