from paths import ROOT, SNAPSHOTS
import csv,json,re,sqlite3
from collections import Counter
from pathlib import Path
from datetime import datetime,timedelta,timezone
root=ROOT
checks=json.loads((SNAPSHOTS / 'xbet-rechecked.json').read_text())
db=sqlite3.connect(root/'data/customer-coverage.sqlite3')
db.row_factory=sqlite3.Row
db.execute('PRAGMA foreign_keys=ON')
months='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
def when(raw, at):
    if not raw: return None
    m=re.fullmatch(r'(Сегодня|Завтра), (\d\d:\d\d)',raw)
    if m:
        day=datetime.fromisoformat(at).astimezone(timezone(timedelta(hours=5))).date()+timedelta(days=m[1]=='Завтра')
        return day.strftime('%d.%m'),m[2]
    m=re.fullmatch(r'(\d+) (\w+)(?: \d{4})?, (\d\d:\d\d)',raw)
    if m and m[2] in months: return f'{int(m[1]):02}.{months.index(m[2])+1:02}',m[3]
def norm(s):return ' '.join(re.findall(r'\w+',s.casefold().replace('ё','е')))
aliases={'брайтон энд хав альбион':'брайтон','тоттенхэм хотспур':'тоттенхэм','лидс юнайтед':'лидс','ипсвич таун':'ипсвич'}
ref=list(db.execute('''select e.*,c.source_label from (
select url,tournament_url,participant_1,participant_2,kickoff_raw,observed_at_utc from event_followup
union all
select url,tournament_url,participant_1,participant_2,kickoff_raw,observed_at_utc from events e
where not exists(select 1 from event_followup f where f.url=e.url)
) e join catalog c on c.url=e.tournament_url'''))
by={r['url']:r for r in ref}
decisions=[]
used={r[0] for r in db.execute('select reference_url from xbet_cards where reference_url is not null')}
for r in db.execute("select * from xbet_cards where match_status!='matched'").fetchall():
    u=r['source_url']; league=r['source_league']; a,b=r['participant_1'],r['participant_2']
    reason=None; target=None; observed=None; detail=checks.get(u)
    if a in ('Хозяева','Хозяева (специальное)') and b in ('Гости','Гости (специальное)'):
        status='excluded_special'; reason='aggregate market'
    elif detail:
        cand=json.loads(r['candidates_json'])
        header=detail.get('header') or {}
        txt=header.get('txt','').splitlines()
        observed=(next((x for x in txt if re.fullmatch(r'\d\d\.\d\d',x)),None),header.get('time'))
        status='review'
        reason='start time differs or not confirmed'
        if detail['actual']==u and a in txt and b in txt and len(cand)==1 and all(observed):
            c=by[cand[0]]
            if observed==when(c['kickoff_raw'],c['observed_at_utc']) and c['url'] not in used:
                target=c['url'];status='matched';reason='same league, names and scoreboard kickoff'
    elif league=='Англия. Премьер-лига':
        observed=(r['source_date'],r['source_time'])
        keys=tuple(aliases.get(norm(x),norm(x)) for x in (a,b))
        poss=[c for c in ref if c['source_label']==league and (norm(c['participant_1']),norm(c['participant_2']))==keys and when(c['kickoff_raw'],c['observed_at_utc'])==observed]
        if len(poss)==1 and poss[0]['url'] not in used:
            target=poss[0]['url'];status='matched';reason='same league and kickoff, verified name variants'
    if reason:
        if target: used.add(target)
        decisions.append((u,target,status,reason,*(observed or (None,None)),json.dumps(detail,ensure_ascii=False)))
with db:
    db.execute('''create table if not exists xbet_reconciliation(
       source_url text primary key references xbet_cards(source_url),
       reference_url text references reference_event_keys(url), status text, evidence text,
       verified_date text, verified_time text, browser_evidence_json text)''')
    db.executemany('insert or ignore into xbet_reconciliation values (?,?,?,?,?,?,?)', decisions)
    for u,target,status,reason,date,time,_ in decisions:
        db.execute('update xbet_cards set match_status=?,reference_url=?,source_date=coalesce(?,source_date),source_time=coalesce(?,source_time) where source_url=?',(status,target,date,time,u))
    assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
    assert not db.execute('pragma foreign_key_check').fetchall()
    assert not db.execute('select reference_url from xbet_cards where reference_url is not null group by reference_url having count(*)>1').fetchall()
    print(Counter((r[2],r[3]) for r in decisions))
    print(db.execute('select match_status,count(*) from xbet_cards group by match_status').fetchall())
    q=db.execute('''select x.source_league, x.participant_1, x.participant_2, x.source_url,
       x.reference_url, x.match_status, x.source_date, x.source_time, v.evidence
       from xbet_cards x left join xbet_reconciliation v on v.source_url=x.source_url order by 1,2,3''')
    with (root/'outputs/customer-coverage/1xbet-reconciliation.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow([c[0] for c in q.description]+['olimp_participant_1','olimp_participant_2'])
        for r in q:
            c=by.get(r['reference_url'])
            w.writerow([*r,*([c['participant_1'],c['participant_2']] if c else ['', ''])])
    for r in decisions:
        if r[2]=='review': print(r[:6])
    print([tuple(r) for r in db.execute('select match_status,count(*) from xbet_cards group by match_status')])
