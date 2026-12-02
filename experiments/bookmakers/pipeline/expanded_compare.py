from paths import ROOT, SNAPSHOTS
import csv,json,re,sqlite3,unicodedata
from collections import defaultdict,Counter
from pathlib import Path
root=ROOT
fresh=json.loads((SNAPSHOTS / 'xbet-expanded-line.json').read_text())
mapping=dict(zip([v['label'] for v in fresh.values()],[
'Англия. Премьер-лига','Италия. Серия A','Испания. Ла Лига','Франция. Лига 1','Германия. Бундеслига',
'Лига Чемпионов UEFA. Общий этап','Лига Европы UEFA. Общий этап',None,'Лига наций UEFA.','Англия. Чемпионшип',
'Англия. 1-я лига','Германия. 2-я бундеслига','Испания. Ла Лига 2','Италия. Серия B','Россия. Премьер-лига',None,
'Нидерланды. Эредивизи','Португалия. Примейра-лига','Турция. Суперлига','Саудовская Аравия. SPL','США. MLS.',None,
'NHL. Регулярный сезон','NBA. Регулярный сезон','КХЛ. Регулярный чемпионат','CEV Cup.','Лига чемпионов. Групповой этап. Женщины',
'Россия. Суперлига. Женщины','CEV Challenge Cup.','Южная Корея. V-League','Южная Корея. V-League. Женщины',
'Италия. SuperLega','Россия. Суперлига','Единая лига ВТБ. Регулярный сезон','Евролига. Регулярный сезон. Женщины',
'Euro Cup. Групповой этап. Женщины','Австралия. NBL','WTA 125. Анже. Франция. Хард','WTA 125. Кито. Эквадор. Грунт',
'ATP Challenger. Сома-Бей 2. Египет. Хард'],strict=True))
def norm(s):
 return ' '.join(re.findall(r'\w+',unicodedata.normalize('NFKC',s).casefold().replace('ё','е')))
def special(row):
 return all(re.match(r'^(хозяева|гости)( |$)',norm(n)) for n in row['teams'])
def when(raw):
 if not raw:return None
 if raw.startswith(('Сегодня','Завтра')):return ('02.12' if raw.startswith('Сегодня') else '03.12',raw[-5:])
 m=re.match(r'(\d+) (\w+).* (\d\d:\d\d)$',raw)
 months='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
 if m and m[2] in months:return f'{int(m[1]):02}.{months.index(m[2])+1:02}',m[3]
with sqlite3.connect(root/'data/customer-coverage.sqlite3') as db:
 db.row_factory=sqlite3.Row
 db.execute('PRAGMA foreign_keys=ON')
 old={r['source_url']:r['reference_url'] for r in db.execute("select source_url,reference_url from xbet_cards where reference_url is not null")}
 refs={}
 for table in ('events','event_followup'):
  for r in db.execute(f"""select e.url,e.participant_1,e.participant_2,e.kickoff_raw,c.source_label,c.sport
      from {table} e join catalog c on e.tournament_url=c.url"""):refs[r['url']]=dict(r)
 cl='https://olimpbet.kz/line/football-100/30984'
 live=json.loads((SNAPSHOTS / 'olimp-find68-observed.json').read_text())
 for row in live[cl]['rows']:
  a,b=row['cells'][0].splitlines()
  refs.setdefault(row['url'],dict(url=row['url'],participant_1=a,participant_2=b,kickoff_raw=row['cells'][2],source_label=mapping['Лига Чемпионов УЕФА'],sport='Футбол'))
 db.executemany('INSERT OR IGNORE INTO reference_event_keys VALUES (?)',((u,) for u in refs))
 db.execute("""create table if not exists xbet_expanded (
  url text primary key, league text, observed_at text, first_name text, second_name text,
  display_date text, display_time text, odds_json text, raw text, status text,
  reference_url text references reference_event_keys(url)
 )""")
 aliases=defaultdict(lambda: defaultdict(set))
 for x in db.execute("select * from xbet_cards where reference_url is not null"):
  ref=refs[x['reference_url']]
  for f in ('participant_1','participant_2'):
   aliases[ref['sport']][norm(x[f])].add(norm(ref[f]))
 aliases['Футбол'][norm('Эльвeрсберг')].add(norm('Эльферсберг'))
 summary=[]; rows=[]
 occupied=set(old.values())
 for page, entry in fresh.items():
  label=entry['label']; ol=mapping[label]
  candidates=[r for r in refs.values() if ol and (r['source_label']==ol or (ol.endswith('.') and r['source_label'].startswith(ol)))]
  pool=defaultdict(list)
  for c in candidates:
   pool[norm(c['participant_1']),norm(c['participant_2']),when(c['kickoff_raw'])].append(c['url'])
  counts=Counter()
  for x in entry['rows']:
   u=x['url']; a,b=x['teams']; oa=old.get(u)
   status='excluded_special' if special(x) else 'unverified'
   if status!='excluded_special' and oa:
    status='previously_linked'
   elif status!='excluded_special' and candidates and x.get('date') and x.get('time'):
    names=[{n}|aliases[candidates[0]['sport']].get(n,set()) for n in map(norm,(a,b))]
    hits={v for p in names[0] for q in names[1] for v in pool[p,q,(x['date'],x['time'])]}
    if len(hits)==1 and (link:=next(iter(hits))) not in occupied:
     status='scheduled_match';oa=link;occupied.add(link)
   counts[status]+=1
   if x['odds']:counts['with_odds']+=1
   rows.append((u,label,entry['at'],a,b,x.get('date'),x.get('time'),json.dumps(x['odds']),x['raw'],status,oa))
  summary.append((label,page,ol or '',len(candidates) if candidates else None,
     len(entry['rows'])-counts['excluded_special'],counts['excluded_special'],
     counts['previously_linked'],counts['scheduled_match'],counts['unverified'],counts['with_odds']))
 assert len(rows)==len({r[0] for r in rows})
 db.executemany('insert or replace into xbet_expanded values (?,?,?,?,?,?,?,?,?,?,?)',rows)
 assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
 assert not db.execute('pragma foreign_key_check').fetchall()
 out=root/'outputs/customer-coverage'
 for name,header,data in [
  ('league-coverage-expanded.csv',['1xbet_league','1xbet_url','olimp_league','olimp_observed_events','1xbet_match_rows','1xbet_special_rows','prior_links','new_exact_links','unverified','rows_with_odds'],summary),
  ('1xbet-expanded-line.csv',['url','league','observed_at','participant_1','participant_2','date','time','odds_raw','raw','status','olimp_url'],rows)]:
  with (out/name).open('w',newline='',encoding='utf-8-sig') as f:
   w=csv.writer(f);w.writerow(header);w.writerows(data)
 print(len(summary),len(rows),Counter(r[-2] for r in rows))
 print(*[(s[0],*s[3:8]) for s in summary[:10]],sep='\n')
