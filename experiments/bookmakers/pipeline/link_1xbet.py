from paths import ROOT, SNAPSHOTS
import collections
import csv
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

root = ROOT
shared = SNAPSHOTS
out = root / 'outputs' / 'customer-coverage'
pages = json.loads((shared/'1xbet-line.json').read_text())
card = json.loads((shared/'1xbet-card.json').read_text())
leagues = {
'88637': 'Англия. Премьер-лига', '110163': 'Италия. Серия A',
'127733': 'Испания. Ла Лига', '12821': 'Франция. Лига 1',
'96463': 'Германия. Бундеслига', '118593': 'Лига Европы UEFA. Общий этап',
'119557': 'CEV Cup. 1/16 финала. Ответные матчи. Женщины',
'26223': 'Лига чемпионов. Групповой этап. Женщины',
'3355': 'КХЛ. Регулярный чемпионат', '118387': 'Единая лига ВТБ. Регулярный сезон',
'10021': 'Евролига. Регулярный сезон. Женщины', '2330105': 'WTA 125. Анже. Франция. Хард',
'2936528': 'WTA 125. Кито. Эквадор. Грунт',
}
aliases = {
    'кристал пэлэс': 'кристал пэлас', 'лидс юнайтед': 'лидс',
    'вероника подрез': 'подрез вероника', 'мариам болквадзе': 'болквадзе мариам',
}
months = {m:i for i,m in enumerate('января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split(),1)}

def normalize(name):
    return ' '.join(re.findall(r'\w+', name.casefold().replace('ё','е')))

def kickoff(raw, timestamp):
    if not raw:
        return None
    date = dt.datetime.fromisoformat(timestamp).astimezone(dt.timezone(dt.timedelta(hours=5))).date()
    m = re.fullmatch(r'(Сегодня|Завтра), (\d\d:\d\d)',raw)
    if m:
        date += dt.timedelta(days=m[1]=='Завтра')
        return (date.strftime('%d.%m'),m[2])
    m = re.fullmatch(r'(\d+) (\w+)(?: \d{4})?, (\d\d:\d\d)',raw)
    if m and m[2] in months:
        return (f'{int(m[1]):02}.{months[m[2]]:02}',m[3])

best = {}
for url,page in pages.items():
    if len(url.split('/')) != 7:
        continue
    for r in page['rows']:
        if r['url'].startswith(url+'/'):
            best[r['url']] = (r,page['at'])
with sqlite3.connect(root/'data/customer-coverage.sqlite3') as db:
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript("""
    CREATE TABLE IF NOT EXISTS reference_event_keys(url TEXT PRIMARY KEY);
    INSERT OR IGNORE INTO reference_event_keys SELECT url FROM events UNION SELECT url FROM event_followup;
    CREATE TABLE IF NOT EXISTS xbet_cards(
      source_url TEXT PRIMARY KEY, source_league TEXT, participant_1 TEXT NOT NULL, participant_2 TEXT NOT NULL,
      source_date TEXT, source_time TEXT, observed_at_utc TEXT NOT NULL, odds_json TEXT NOT NULL,
      reference_url TEXT REFERENCES reference_event_keys(url), match_status TEXT NOT NULL,
      candidates_json TEXT NOT NULL, raw_line TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS xbet_card_samples(
      url TEXT REFERENCES xbet_cards(source_url), observed_at_utc TEXT, browser_snapshot TEXT,
      PRIMARY KEY(url,observed_at_utc)
    );
    """)
    items = db.execute("""SELECT c.source_label,f.url,f.participant_1,f.participant_2,f.kickoff_raw,f.observed_at_utc
        FROM event_followup f JOIN catalog c ON c.url=f.tournament_url
        UNION ALL SELECT c.source_label,e.url,e.participant_1,e.participant_2,e.kickoff_raw,e.observed_at_utc
        FROM events e JOIN catalog c ON c.url=e.tournament_url
        WHERE NOT EXISTS (SELECT 1 FROM event_followup f WHERE f.url=e.url)""").fetchall()
    idx=collections.defaultdict(list)
    refs={}
    for league,url,a,b,k,t in items:
        refs[url]=(a,b)
        idx[league,normalize(a),normalize(b)].append((url,kickoff(k,t)))
    results=[]
    stats=collections.Counter()
    contenders=[]
    for u,(r,t) in best.items():
        league_id=u.split('/')[-2].split('-')[0]
        league=leagues.get(league_id)
        a,b=r['teams']
        keys=[normalize(a),normalize(b)]
        if league=='Англия. Премьер-лига' or (league and league.startswith('WTA 125. Анже')):
            keys=[aliases.get(k,k) for k in keys]
        candidates=idx.get((league,*keys),[])
        exact=[v for v,k in candidates if k and (r.get('date'),r.get('time'))==k]
        status='matched' if len(exact)==1 else 'review' if candidates else 'no_reference_candidate'
        contenders.append((u,r,t,league,candidates,exact,status))
    claims=collections.Counter(exact[0] for _,_,_,_,_,exact,status in contenders if status=='matched')
    for u,r,t,league,candidates,exact,status in contenders:
        if status=='matched' and claims[exact[0]]>1:
            status='review'
        ref=exact[0] if status=='matched' else None
        stats[status]+=1
        odds={}
        if league=='Англия. Премьер-лига' and len(r['odds'])==3:
            odds=dict(zip(('П1','X','П2'),[v for _,v in r['odds']]))
        results.append((u,league,*r['teams'],r.get('date'),r.get('time'),t,
            json.dumps(odds or r['odds'],ensure_ascii=False),ref,status,
            json.dumps([v for v,_ in candidates]),r['raw']))
    db.executemany('INSERT OR REPLACE INTO xbet_cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',results)
    db.execute('INSERT OR REPLACE INTO xbet_card_samples VALUES (?,?,?)',(card['url'],card['at'],card['raw']))
    assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    assert not db.execute('PRAGMA foreign_key_check').fetchall()
    print('reference',len(items),'xbet',len(results),stats)
    print('sample',[(r[2:4],r[7:10]) for r in results if r[0]==card['url']])
    with (out/'1xbet-matches.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['1xbet_url','reference_league','1xbet_participant_1','1xbet_participant_2',
            'date','time','observed_at_utc','odds','olimpbet_url','status','candidate_urls','raw',
            'canonical_participant_1','canonical_participant_2'])
        writer.writerows((*r,*refs.get(r[8],('',''))) for r in results)
    print('AP L',collections.Counter(r[9] for r in results if r[1]=='Англия. Премьер-лига'))
