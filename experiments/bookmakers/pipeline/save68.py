from paths import ROOT, SNAPSHOTS
import sqlite3,json,csv,re
from pathlib import Path
root=ROOT
shared=SNAPSHOTS
queue=json.loads((shared/'olimp-find68.json').read_text())['xbet']
live=json.loads((shared/'olimp-find68-observed.json').read_text())
ids="""9378427 9379131 9377439 9377442 9377445 9377446 9379903 9379429
9403170 9403169 9396765 9403184 9403183 9403171 9403173 9403176 9403180 9403186
9411919 9411914 9411351 9411363 9411159 9411913 9411358
9447070 9447098 9447170 9447120 9449766 9447146 9446191 9446197 9446192
9448085 9445908 9445907 9445911 9445933 9445958 9445959
9429124 9429128 9437482 9384459 - 9448775 9448862 9448780 9448781 - 9448812 9448815
9431685 9444660 9448037 9439636 9441856 9451273 9448893
9448767 9450091 9450094 9448768 9452836 9450092 9452835 9452834""".split()
assert len(ids)==len(queue)==68
observed={r['url'].split('/')[-1]:(u,p['at'],r) for u,p in live.items() for r in p['rows']}
def time(cells):
    return next((c for c in cells[1:-1] if re.search(r'\d\d:\d\d',c)),None)
months='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
def displayed(raw):
    if raw.startswith(('Сегодня','Завтра')):
        return ('02.12' if raw.startswith('Сегодня') else '03.12',raw[-5:])
    m=re.match(r'(\d+) (\w+).* (\d\d:\d\d)$',raw)
    return (f'{int(m[1]):02}.{months.index(m[2])+1:02}',m[3])
with sqlite3.connect(root/'data/customer-coverage.sqlite3') as db:
    db.execute('pragma foreign_keys=on')
    db.execute('''create table if not exists xbet_olimp_manual (
      xbet_url text primary key references xbet_cards(source_url),
      olimp_url text references reference_event_keys(url), matched_by text not null,
      olimp_league_url text, olimp_kickoff_raw text, olimp_observed_at text, olimp_cells_json text
    )''')
    cl='https://olimpbet.kz/line/football-100/30984'
    db.execute("insert or ignore into catalog values (?,?,?,?,?,?)",(cl,'Футбол','Лига Чемпионов UEFA. Общий этап',18,18,'counter_matches'))
    occupied={r[0] for r in db.execute('select reference_url from xbet_cards where reference_url is not null')}
    report=[]
    for x, key in zip(queue,ids,strict=True):
        u=x['source_url']
        if key=='-':
            db.execute("update xbet_cards set match_status='excluded_special' where source_url=?",(u,))
            record=(u,None,'aggregate_points_market',None,None,None,None)
            report.append((*record[:6],*([x['participant_1'],x['participant_2'],'',''])))
        else:
            league,at,row=observed[key]
            url=row['url']; cells=row['cells']; a,b=cells[0].splitlines()
            assert url not in occupied, url
            occupied.add(url)
            raw=time(cells)
            if x['source_date'] and x['source_time']:
                assert displayed(raw)==(x['source_date'],x['source_time']), (key,raw,x['source_date'],x['source_time'])
                evidence='league_participants_and_start'
            else:
                evidence='league_and_unique_participant_pair'
            db.execute('insert or ignore into reference_event_keys values (?)',(url,))
            db.execute('''insert or ignore into events values (?,?,?,?,?,?,?,?,?)''',(url,league,key,a,b,raw,at,cells[-1],json.dumps(cells,ensure_ascii=False)))
            db.execute("update xbet_cards set reference_url=?,match_status='matched' where source_url=?",(url,u))
            record=(u,url,evidence,league,raw,at,json.dumps(cells,ensure_ascii=False))
            report.append((*record[:6],x['participant_1'],x['participant_2'],a,b))
        db.execute('insert or replace into xbet_olimp_manual values (?,?,?,?,?,?,?)',record)
    assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
    assert not db.execute('pragma foreign_key_check').fetchall()
    print(db.execute('select match_status,count(*) from xbet_cards group by match_status').fetchall())
    print(db.execute('select matched_by,count(*) from xbet_olimp_manual group by matched_by').fetchall())
    print(db.execute('select count(*) from reference_event_keys').fetchone())
    out=root/'outputs/customer-coverage/1xbet-olimpbet-manual.csv'
    with out.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['1xbet_url','olimpbet_url','evidence','olimpbet_league_url','olimpbet_kickoff','observed_at','1xbet_1','1xbet_2','canonical_1','canonical_2'])
        w.writerows(report)
