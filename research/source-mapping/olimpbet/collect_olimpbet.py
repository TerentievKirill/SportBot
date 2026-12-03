"""Olimpbet research: raw JSON, paginated catalogs and selected tournaments.
Run only where collection is permitted. No retries or access-control workarounds.
Default: one detailed match from each of five sample tournaments.
"""
import argparse
import json
import shutil
import subprocess
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode

SPORTS = (100, 101, 102, 103, 104)
SAMPLES = (2, 952, 149, 131, 1145)
DICTIONARIES = ('sports', 'countries', 'markets', 'outcome-categories',
                'market-categories', 'market-groups', 'virtual-categories', 'match-phases')
BASE = 'https://olimpbet.kz/api/'
STATUSES = ('SUSPENDED', 'TRADING', 'PLANNING', 'OPEN')
SORT = ('sportOrder.asc', 'tournamentTagOrder.asc', 'tournamentWeight.topEvent.desc')


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def audit(event, markets, virtual):
    result = []
    for e in [event, *(event.get('linkedEvents') or [])]:
        odds = [(m, q) for m in (e.get('probabilities') or {}).get('markets', [])
                for q in m['probabilities']]
        expected = e.get('outcomesCount')
        unknown = sum(q['outcomeTypeId'] not in markets.get(m['marketId'], set()) for m,q in odds)
        unknown_virtual = sum(bool(q.get('virtualMarketId')) and q['virtualMarketId'] not in virtual for m,q in odds)
        result.append(dict(id=e.get('id', e.get('eventId')), event_type=(e.get('eventType') or {}).get('name'),
                           expected=expected, received=len(odds), complete=expected == len(odds) if expected is not None else None,
                           unknown_market_or_outcome=unknown, unknown_virtual=unknown_virtual))
    return result


def indexes(markets, virtual):
    return ({m['id']: {q['id'] for q in m['orderedOutcomeTypes']} for m in markets['items']},
            {v['id'] for c in virtual['items'] for v in c.get('orderedVirtualMarkets', [])})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tournaments', nargs='+', type=int, default=SAMPLES)
    ap.add_argument('--all-matches', action='store_true', help='Full cards for all ordinary matches of selected tournaments')
    ap.add_argument('--catalog-only', action='store_true')
    ap.add_argument('--output', type=Path, default=Path('research_raw/olimpbet'))
    a = ap.parse_args()
    curl = shutil.which('curl.exe') or shutil.which('curl')
    if not curl:
        ap.error('curl not found')
    now = datetime.now(timezone.utc)
    scheduled = now.astimezone(timezone(timedelta(hours=5))).isoformat(timespec='minutes')
    out = a.output / now.strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True)
    report = {'started_utc': now.isoformat(), 'scheduled_from': scheduled, 'requests': [], 'catalogs': {}, 'tournaments': {}, 'cards': [], 'complete_run': False}
    print('Output:', out)

    def get(endpoint, params, file):
        url = BASE + endpoint + '?' + urlencode(params, doseq=True)
        dest = out / file
        dest.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run([curl, '-sS', '--max-time', '60', '-w', '%{http_code}', '-H', 'Accept: application/json', '-o', str(dest), url], capture_output=True, text=True)
        status = proc.stdout.strip()
        report['requests'].append({'url':url,'file':str(file),'http':status,'exit':proc.returncode,'observed_utc':datetime.now(timezone.utc).isoformat()})
        print(status, file, flush=True)
        if proc.returncode or status != '200':
            raise RuntimeError(f'Request failed: {status} {proc.stderr.strip()}; no retry')
        return read(dest)

    def pages(endpoint, params, folder, catalog):
        result, seen, cursors = [], set(), set()
        extra = []
        page = 0
        while True:
            page += 1
            d = get(endpoint, params + extra, f'{folder}/{page:03}.json')
            for item in d['items']:
                if item['id'] in seen:
                    raise RuntimeError(f'Duplicate ID {item["id"]} in {folder}; snapshot changed or pagination failed')
                seen.add(item['id'])
                result.append(item)
            key = d['paginationKey' if catalog else 'paginationKeyForward']
            if not key:
                return result
            if key in cursors:
                raise RuntimeError(f'Repeated pagination key in {folder}')
            cursors.add(key)
            extra = [('page-key', key)] + ([] if catalog else [('page-key-direction', 'FORWARD')])

    try:
        dictionaries = {d: get(d, [('locale','ru')], f'dictionaries/{d}.json') for d in DICTIONARIES}
        markets, virtual = indexes(dictionaries['markets'], dictionaries['virtual-categories'])
        tournaments = {}
        for sport in SPORTS:
            params = [('locale','ru'),('sport-ids',sport),('scheduled-from',scheduled),
                      ('include-subsports','true'),('event-liveliness','false'),
                      *[('event-statuses',s) for s in ('TRADING','SUSPENDED','PLANNING','OPEN')],
                      *[('sort',s) for s in (*SORT,'tournamentName.asc')],('page-size',200),
                      ('event-kinds','GENERAL'),('event-kinds','OUTRIGHTS')]
            items = pages('v2/tournaments',params,f'catalogs/{sport}',True)
            tournaments.update({x['id']:x for x in items})
            report['catalogs'][sport] = dict(Counter(x['kind'] for x in items))
        if not a.catalog_only:
            for tid in dict.fromkeys(a.tournaments):
                t = tournaments.get(tid)
                if not t or t['kind'] != 'GENERAL':
                    report['tournaments'][tid] = {'status':'not in current GENERAL catalog'}
                    print('SKIP unavailable tournament',tid)
                    continue
                ids = [tid] + [x['tournamentId'] for x in t.get('linkedTournaments',[]) if x['tournamentKind']=='OUTRIGHTS']
                params = [('locale','ru'),('include-subsports','true'),('tournament-ids',','.join(map(str,ids))),
                          ('statuses',','.join(STATUSES)),('live','false'),('scheduled-from',scheduled),
                          ('has-line-outcomes','true'),('kinds','GENERAL'),('kinds','OUTRIGHTS'),
                          *[('sort',s) for s in (*SORT,'tournamentId.asc','scheduledAt.asc','eventWeight.topEvent.desc')],('page-size',20)]
                items = pages('v2/events',params,f'events/{tid}',False)
                matches = [x for x in items if x['kind']=='GENERAL' and x.get('baseEventId') is None and (x.get('eventType') or {}).get('code')=='Main']
                report['tournaments'][tid] = {'name':t['name'],'events':len(items),'ordinary_main_matches':len(matches),'kinds':dict(Counter(x['kind'] for x in items))}
                for x in (matches if a.all_matches else matches[:1]):
                    eid = x['id']
                    card = get(f'events/{eid}', [('locale','ru'),('with-linked-events','true')], f'matches/{eid}.json')
                    if card.get('id') != eid:
                        raise RuntimeError(f'Unexpected event ID for {eid}')
                    checks = audit(card, markets, virtual)
                    report['cards'].append({'id':eid,'sport':t['sportId'],'tournament':tid,'checks':checks})
                    print('  outcomes:',sum(c['received'] for c in checks),'linked:',len(checks)-1,
                          'mismatches:',sum(c['complete'] is False for c in checks),
                          'unknown:',sum(c['unknown_market_or_outcome']+c['unknown_virtual'] for c in checks))
        report['complete_run'] = True
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        report['error'] = str(exc)
        print('STOP:', exc)
    finally:
        report['finished_utc'] = datetime.now(timezone.utc).isoformat()
        (out/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Manifest:',out/'manifest.json')
    return 0 if report['complete_run'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
