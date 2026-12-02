from paths import ROOT, SNAPSHOTS
import sqlite3,json,re
from difflib import SequenceMatcher as SM
from pathlib import Path
p=ROOT / 'data/customer-coverage.sqlite3'
d=sqlite3.connect(p); d.row_factory=sqlite3.Row
x=[dict(r) for r in d.execute("select * from xbet_cards where match_status='no_reference_candidate'")]
refs=[dict(r) for r in d.execute("""select e.url,e.participant_1 a,e.participant_2 b,e.kickoff_raw k,c.source_label l,c.url league_url from events e join catalog c on c.url=e.tournament_url union select e.url,e.participant_1,e.participant_2,e.kickoff_raw,c.source_label,c.url from event_followup e join catalog c on c.url=e.tournament_url""")]
def norm(s):return ' '.join(sorted(re.findall(r'\w+',s.casefold().replace('ё','е'))))
def score(a,b):return SM(None,norm(a),norm(b)).ratio()
def pair(r,q):return max((score(r['participant_1'],q['a'])+score(r['participant_2'],q['b']))/2,(score(r['participant_1'],q['b'])+score(r['participant_2'],q['a']))/2)
for i,r in enumerate(x):
 c=sorted([q for q in refs if q['l']==r['source_league']],key=lambda q:pair(r,q),reverse=True)
 print(i,r['participant_1'],'/',r['participant_2'],r['source_date'],r['source_time'],'=>',[(round(pair(r,q),2),q['a'],q['b'],q['k'],q['url'].split('/')[-1]) for q in c[:1]])
(SNAPSHOTS / 'olimp-find68.json').write_text(json.dumps({'xbet':x,'leagues':sorted({q['league_url'] for q in refs if q['l'] in {r['source_league'] for r in x}})},ensure_ascii=False))
