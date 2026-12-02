from paths import ROOT, SNAPSHOTS
import csv, json, re, sqlite3
from collections import defaultdict,Counter
from pathlib import Path

pages=json.loads((SNAPSHOTS / 'winline-line.json').read_text())
labels={'АПЛ':'Англия. Премьер-лига','Ла Лига':'Испания. Ла Лига','Серия A':'Италия. Серия A','Бундеслига':'Германия. Бундеслига','Лига 1':'Франция. Лига 1','Эредивизи':'Нидерланды. Эредивизи','Лига Чемпионов УЕФА':'Лига Чемпионов UEFA. Общий этап','Чемпионшип':'Англия. Чемпионшип','Серия B':'Италия. Серия B','Примейра лига':'Португалия. Примейра-лига','РПЛ':'Россия. Премьер-лига','Суперлига':'Россия. Суперлига','NHL':'NHL. Регулярный сезон'}
overrides={
 ('149','Испания','Сегунда'):'Испания. Ла Лига 2',
 ('149','Турция','Суперлига'):'Турция. Суперлига',
 ('149','Саудовская Аравия','Премьер лига'):'Саудовская Аравия. SPL',
 ('149','Швейцария','Суперлига'):'Швейцария. Суперлига',
 ('149','Международные (клубы)','Лига Европы УЕФА'):'Лига Европы UEFA. Общий этап',
 ('149','Международные','Лига Наций УЕФА'):'Лига наций UEFA.',
 ('149','США','MLS'):'США. MLS.',
 ('102','Россия','КХЛ'):'КХЛ. Регулярный чемпионат',
 ('102','США','AHL'):'AHL. Регулярный сезон',
 ('102','США','NHL'):'NHL. Регулярный сезон',
 ('10','США','NBA'):'NBA. Регулярный сезон',
 ('10','Россия','Единая лига ВТБ'):'Единая лига ВТБ. Регулярный сезон',
 ('10','Европа','Евролига'):'Евролига. Регулярный сезон',
 ('10','Европа','Евролига. Женщины'):'Евролига. Регулярный сезон. Женщины',
 ('10','Европа','Еврокубок. Женщины'):'Euro Cup. Групповой этап. Женщины',
 ('10','Австралия','NBL'):'Австралия. NBL',
 ('10','Австралия','WNBL. Женщины'):'Австралия. WNBL. Женщины',
 ('10','Испания','Лига ACB'):'Испания. Liga ACB',
 ('10','Италия','Серия A'):'Италия. Баскетбол. Серия A',
 ('172','Россия','Суперлига'):'Россия. Суперлига',
 ('172','Россия','Суперлига. Женщины'):'Россия. Суперлига. Женщины',
 ('172','Италия','Серия A1'):'Италия. SuperLega',
 ('172','Польша','Суперлига'):'Польша. PlusLiga',
 ('172','Германия','Бундеслига'):'Германия. 1. Bundesliga',
 ('172','Франция','Лига A'):'Франция. Ligue A',
 ('172','Бразилия','Суперлига'):'Бразилия. Superliga',
 ('172','Испания','Суперлига'):'Испания. Superliga',
 ('172','Южная Корея','V Лига'):'Южная Корея. V-League',
 ('172','Южная Корея','V Лига. Женщины'):'Южная Корея. V-League. Женщины',
 ('172','Международные','Лига Чемпионов. Женщины'):'Лига чемпионов. Групповой этап. Женщины',
 ('172','Международные','Кубок ЕКВ. Женщины'):'CEV Cup.',
 ('172','Международные','Кубок вызова. Женщины'):'CEV Challenge Cup.',
 ('167','WTA','Анже. Франция'):'WTA 125. Анже. Франция. Хард',
 ('167','WTA','Кито. Эквадор'):'WTA 125. Кито. Эквадор. Грунт',
}
challengers={'Богота. Колумбия':'Грунт','Кишинёв. Молдова':'Хард','Сома-Бей 2. Египет':'Хард',
             'Темуко. Чили':'Хард','Трнава. Словакия':'Хард','Херсониссос 5. Греция':'Хард'}
overrides.update({('167','Челленджер',name):f'ATP Challenger. {name}. {surface}' for name,surface in challengers.items()})

def norm(s): return ' '.join(re.findall(r'\w+',s.casefold().replace('ё','е').replace('(ж)','(жен)')))
months='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
def when(s):
    if not s:return None
    if s.startswith(('Сегодня','Завтра')):return ('02.12' if s.startswith('Сегодня') else '03.12',s[-5:])
    m=re.match(r'(\d+) (\w+).* (\d\d:\d\d)$',s)
    if m and m[2] in months:return f'{int(m[1]):02}.{months.index(m[2])+1:02}',m[3]

with sqlite3.connect(ROOT / 'data/customer-coverage.sqlite3') as db:
    db.execute('pragma foreign_keys=on')
    refs={}
    for t in ('events','event_followup'):
        for u,a,b,k,l,s,o,at in db.execute(f'''select e.url,e.participant_1,e.participant_2,e.kickoff_raw,c.source_label,c.sport,e.odds_display_raw,e.observed_at_utc from {t} e join catalog c on c.url=e.tournament_url'''):
            refs[u]=(a,b,k,l,s,o,at)
    idx=defaultdict(list)
    for u,(a,b,k,l,s,_,_) in refs.items():
        for key in (l, *(p for p in ('CEV Cup.','CEV Challenge Cup.','Лига наций UEFA.','США. MLS.') if l.startswith(p))):
            idx[key,norm(a),norm(b),when(k)].append(u)
    aliases=defaultdict(set)
    xbet={}
    for u,ref,a,b,odds,at in db.execute('select url,reference_url,first_name,second_name,odds_json,observed_at from xbet_expanded where reference_url is not null'):
        ca,cb,_,_,sport,_,_=refs[ref]
        aliases[sport,norm(a)].add(norm(ca))
        aliases[sport,norm(b)].add(norm(cb))
        xbet[ref]=(u,odds,at)
    for u,ref,a,b in db.execute('select source_url,reference_url,participant_1,participant_2 from xbet_cards where reference_url is not null'):
        ca,cb,_,_,sport,_,_=refs[ref]
        aliases[sport,norm(a)].add(norm(ca))
        aliases[sport,norm(b)].add(norm(cb))
    extra=json.loads((SNAPSHOTS / 'xbet-euroleague-extra.json').read_text())
    for x in extra['rows']:
        if not x.get('date') or not x.get('time'): continue
        k=('Евролига. Регулярный сезон',*map(norm,x['teams']),(x['date'],x['time']))
        ref=idx.get(k,[])
        if len(ref)==1:
            xbet[ref[0]]=(x['url'],json.dumps(x['odds']),extra['at'])
    aliases['Футбол','лидс юнайтед'].add('лидс')
    aliases['Футбол','байер л'].add('байер 04')
    aliases['Футбол','боруссия м'].add('боруссия менхенгладбах')
    aliases['Футбол','боруссия д'].add('боруссия дортмунд')
    reviewed_aliases = {
       'Футбол': {'реал м':'реал мадрид','атлетико м':'атлетико мадрид',
                  'интер м':'интер милан','айнтрахт ф':'айнтрахт франкфурт'},
       'Хоккей': {'спартак м':'спартак москва','динамо м':'динамо москва','ска спб':'ска'},
       'Баскетбол': {'л а лейкерс':'лос анджелес лейкерс','л а клипперс':'лос анджелес клипперс'},
       'Волейбол': {'новара жен':'игор горгондзола новара жен','дрезднер жен':'дрезден жен',
                    'астерикс беверен жен':'астерикс аво жен','уни ополе жен':'ополе жен',
                    'зуль тюрингия жен':'зуль жен','тент обреновац жен':'тент жен',
                    'волунтари 2005 жен':'волунтари жен','эджзаджибаши жен':'экзаджибаши жен'}
    }
    for sport,variants in reviewed_aliases.items():
        for source,canonical in variants.items():
            aliases[sport,source].add(canonical)
    db.execute("""create table if not exists winline_cards(
      url text primary key, league text not null, participant_1 text not null, participant_2 text not null,
      kickoff_raw text not null, odds_json text not null, observed_at text not null,
      reference_url text unique references reference_event_keys(url), raw text not null)""")
    unique={r['url']:(r,p['at']) for p in sorted(pages.values(),key=lambda p:p['at']) for r in p['rows']}
    stats=Counter(); output=[]; compare=[]; claimed=set()
    for url,(r,at) in sorted(unique.items()):
        sport_id=url.split('/')[4]
        league=overrides.get((sport_id,r['country'],r['league']))
        if not league and sport_id=='149':
            league=labels.get(r['league'])
            if r['league']=='Лига 1' and r['country']=='Англия':league='Англия. 1-я лига'
        if not league:continue
        a,b=r['names']
        sport={'149':'Футбол','172':'Волейбол','102':'Хоккей','10':'Баскетбол','167':'Теннис'}[sport_id]
        names=[{n}|aliases[sport,n] for n in map(norm,(a,b))]
        hits={u for p in names[0] for q in names[1] for u in idx[league,p,q,when(r['time'])]}
        if not hits and when(r['time']):
            def compatible(source, canonical):
                if sport=='Теннис':
                    parts=source.split()
                    target=canonical.split()
                    return len(parts)==2 and len(target)>=2 and parts[0]==target[0] and target[1].startswith(parts[1])
                x,y=sorted((source,canonical),key=len)
                return len(x)>=4 and y.startswith(x+' ')
            for (l, p, q, k), urls in idx.items():
                if l==league and k==when(r['time']) and all(
                    any(name==target or compatible(name,target) for name in variants)
                    for variants,target in zip(names,(p,q))):
                    hits.update(urls)
        ref=next(iter(hits)) if len(hits)==1 else None
        if ref in claimed:ref=None
        if ref:claimed.add(ref)
        stats[league,'rows']+=1
        stats[league,'matched']+=bool(ref)
        stats[league,'three']+=ref in xbet
        db.execute('insert or replace into winline_cards values (?,?,?,?,?,?,?,?,?)',(url,league,a,b,r['time'],json.dumps(r['odds']),at,ref,r['raw']))
        output.append((league,*r['names'],r['time'],url,ref,xbet[ref][0] if ref in xbet else None,json.dumps(r['odds']),at))
        if sport=='Футбол' and ref in xbet:
            ou,oo,ot=refs[ref],refs[ref][5].splitlines()[:3],refs[ref][6]
            xu,xo,xt=xbet[ref]; xo=json.loads(xo)
            w=r['odds'][:3]
            if len(oo)==len(xo)==len(w)==3:
                compare.append((league,ou[0],ou[1],r['time'],ref,xu,url,*oo,*xo,*w,ot,xt,at))
    assert not db.execute('pragma foreign_key_check').fetchall()
    assert db.execute('pragma integrity_check').fetchone()==('ok',)
    out=ROOT / 'outputs/customer-coverage'
    for name,h,rows in [
         ('winline-matches.csv',['league','winline_first','winline_second','kickoff','winline_url','olimpbet_url','1xbet_url','winline_odds','observed_at'],output),
         ('three-bookmakers-1x2.csv',['league','home','away','kickoff','olimpbet_url','1xbet_url','winline_url','olimp_p1','olimp_x','olimp_p2','xbet_p1','xbet_x','xbet_p2','winline_p1','winline_x','winline_p2','olimp_observed','xbet_observed','winline_observed'],compare)]:
        with (out/name).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f);w.writerow(h);w.writerows(rows)
    print(len(output),len(claimed),sum(v for (l,k),v in stats.items() if k=='three'),len(compare))
    for l in sorted({l for l,k in stats}):print(l,[stats[l,k] for k in ('rows','matched','three')])
    print(next((r for r in compare if r[1]=='Ливерпуль' and r[2]=='Сандерленд'),None))
