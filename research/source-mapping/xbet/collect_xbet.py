"""Collect a fresh 1xBet research snapshot. No input files or arguments.
Use only with permission for automated access. No retries or credentials.
"""
import collections
import datetime as dt
import json
import math
import pathlib
import shutil
import subprocess

BASE = 'https://1xbet.kz/service-api'
TARGETS = {
    'football': (1, 88637),
    'hockey': (2, 30619),
    'basketball': (3, 13589),
    'tennis': (4, 2330105),
    'volleyball': (6, 946219),
}


def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))


def write(p, value):
    p.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def canonical(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def leaves(nodes):
    for node in nodes:
        if node.get('subLigas'):
            yield from leaves(node['subLigas'])
        else:
            yield node


def catalog_audit(data, sid, cid):
    section = next(s for s in data if s['menuSectionId'] == 2)
    sport = next(s for s in section['sports'] if s['id'] == sid)
    leagues = list(leaves(sport['ligas']))
    ids = collections.Counter(l['id'] for l in leagues)
    selected = next((l for l in leagues if l['id'] == cid), None)
    games = selected.get('games', []) if selected else []
    ordinary = [g for g in games if g.get('homeAwayFlag') is not True
                and g.get('id') == g.get('mainGameId')
                and g.get('opponent1', {}).get('opps')
                and g.get('opponent2', {}).get('opps')]
    summary = dict(sport_id=sid, league_id=cid, declared_leagues=sport['champsCount'],
                   actual_leagues=len(leagues), unique_leagues=len(ids),
                   declared_sport_events=sport['gamesCount'],
                   sum_league_events=sum(l['gamesCount'] for l in leagues),
                   selected_league_present=selected is not None,
                   declared_selected_events=selected['gamesCount'] if selected else 0, actual_selected_events=len(games),
                   unique_selected_events=len({g['id'] for g in games}),
                   ordinary_candidates=len(ordinary),
                   aggregated_events=sum(g.get('homeAwayFlag') is True for g in games),
                   selected_subgames=sum(len(g.get('subGamesForMainGame', [])) for g in games))
    summary['counts_match'] = (summary['declared_leagues']==len(leagues)==len(ids)
        and summary['declared_sport_events']==summary['sum_league_events']
        and summary['declared_selected_events']==len(games)==summary['unique_selected_events'])
    return summary, leagues, ordinary


def card_audit(card, game):
    if card['id'] != game['id'] or card['mainGameId'] != game['id']:
        raise ValueError('Card ID mismatch')
    blocks = [card, *card.get('subGamesForMainGame', [])]
    keys, pairs = collections.Counter(), collections.Counter()
    rows, sections = [], []
    for block in blocks:
        count = 0
        for group in block.get('eventGroups', []):
            gid = group['groupId']
            for row in group['events']:
                for outcome in row:
                    typ = outcome['type']
                    key = (block['id'], gid, group.get('shortGroupId'), group.get('groupRuleId'),
                           typ, outcome.get('parameter'), canonical(outcome.get('eventParams')),
                           canonical(outcome.get('player')), outcome.get('ruleId'))
                    keys[key] += 1
                    pairs[(gid, typ)] += 1
                    rows.append(outcome); count += 1
        sections.append(dict(id=block['id'], name=block.get('subGameName', 'main'),
                             groups=len(block.get('eventGroups', [])), outcomes=count))
    expected = {b['id'] for b in game.get('subGamesForMainGame', [])}
    actual = {b['id'] for b in blocks[1:]}
    invalid = sum(not isinstance(o.get('cf'),(int,float)) or not math.isfinite(o['cf']) or o['cf']<1 for o in rows)
    return dict(id=card['id'], groups=sum(s['groups'] for s in sections),
                main_outcomes=sections[0]['outcomes'], outcomes=len(rows),
                declared_events_count=card.get('eventsCount'), is_event_all=card.get('isEventAll'),
                blocked=sum(o.get('blocked') is True for o in rows), invalid_odds=invalid,
                duplicate_keys=sum(v-1 for v in keys.values()),
                market_outcome_pairs=[dict(group_id=g,type=t,count=n) for (g,t),n in sorted(pairs.items())],
                scheduled_subgames=len(expected), actual_subgames=len(blocks)-1,
                matching_subgames=len(expected & actual), missing_subgames=sorted(expected-actual),
                extra_subgames=sorted(actual-expected), duplicate_subgame_ids=len(blocks)-1-len(actual),
                sections=sections)


def main():
    now = dt.datetime.now(dt.timezone.utc)
    out = pathlib.Path('research_raw/xbet') / now.strftime('%Y%m%dT%H%M%S_%fZ')
    out.mkdir(parents=True)
    manifest = dict(started_utc=now.isoformat(), complete_run=False,
                    requests=[], catalogs={}, cards={}, skipped=[],
                    dictionary_status='deferred; raw market and outcome IDs preserved')

    def get(name, url):
        dest = out/name
        curl = shutil.which('curl.exe') or shutil.which('curl')
        if not curl:
            raise RuntimeError('curl not found')
        proc = subprocess.run([curl,'-sS','--max-time','60','-w','%{http_code}', '-o',str(dest),url], capture_output=True,text=True)
        manifest['requests'].append(dict(url=url,file=name,http=proc.stdout.strip(),exit=proc.returncode,observed_utc=dt.datetime.now(dt.timezone.utc).isoformat()))
        print(proc.stdout.strip(), name, flush=True)
        if proc.returncode or proc.stdout.strip()!='200':
            raise RuntimeError(f'Request failed: {name}; stopping without retry')
        return read(dest)

    try:
        sports = get('xbet-sports.json', BASE+'/restcore/api/External/v1/Web/Sports?nameEng=true')
        manifest['sports'] = dict(rows=len(sports),unique_ids=len({s['sportId'] for s in sports}))
        full_catalog, samples = {}, {}
        for name,(sid,cid) in TARGETS.items():
            selected = f'1.{sid}.{cid},2.{sid}.{cid},10.{sid}.{cid}'
            url = BASE+'/main-line-feed/v3/leftMenuSports?fcountry=82&gr=664&lng=ru&ref=78&selectedMs='+selected
            raw = get(f'xbet-{name}-catalog.json',url)
            audit, leagues, ordinary = catalog_audit(raw,sid,cid)
            manifest['catalogs'][name]=audit
            full_catalog[name]=[{k:v for k,v in l.items() if k!='games'} for l in leagues]
            print('Catalog', name, audit['actual_leagues'], audit['sum_league_events'], audit['actual_selected_events'], flush=True)
            choices=sorted((g for g in ordinary if g['startTs']>now.timestamp()),key=lambda g:g['startTs'])
            if choices:
                samples[name]=choices[0]
            else:
                manifest['skipped'].append(dict(sport=name,reason='No eligible sample in selected league'))
        write(out/'catalog.json',full_catalog)
        write(out/'samples.json',samples)
        for name,game in samples.items():
            eid=game['id']
            url=BASE+f'/main-line-feed/v3/gameEvents?cfView=3&countEvents=250&fcountry=82&gameId={eid}&gr=665&grMode=4&lng=ru&marketType=1&ref=78'
            filename=f'xbet-match-{eid}.json'
            card=get(filename,url)
            result=card_audit(card,game)
            manifest['cards'][name]=result
            print('Card',eid,result['groups'],result['outcomes'],'subgames',result['matching_subgames'],flush=True)
        cards=list(manifest['cards'].values())
        manifest['totals']=dict(leagues=sum(c['actual_leagues'] for c in manifest['catalogs'].values()),
                                sport_events=sum(c['sum_league_events'] for c in manifest['catalogs'].values()),
                                cards=len(cards),outcomes=sum(c['outcomes'] for c in cards))
        manifest['complete_run']=True
    except (OSError,ValueError,TypeError,KeyError,StopIteration,RuntimeError) as exc:
        manifest['error']=str(exc)
        print('STOP:',exc,flush=True)
    finally:
        manifest['finished_utc']=dt.datetime.now(dt.timezone.utc).isoformat()
        write(out/'manifest.json',manifest)
        print('Manifest:',out/'manifest.json')
    return 0 if manifest['complete_run'] else 1


if __name__=='__main__':
    raise SystemExit(main())
