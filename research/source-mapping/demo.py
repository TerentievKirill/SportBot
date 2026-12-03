"""Local, read-only SportBot data browser. Run: py demo.py"""
import datetime as dt
import html
import json
import os
from decimal import Decimal
from functools import lru_cache
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo
import sqlalchemy as sa
from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import HTMLResponse
from import_data import SPORTS, SOURCES

app=FastAPI(title='SportBot — данные',docs_url=None,redoc_url=None)
NAMES=dict(olimpbet='Olimpbet',winline='Winline',xbet='1xBet',flashscore='Flashscore')
SPORT_NAMES=dict(football='Футбол',hockey='Хоккей',basketball='Баскетбол',tennis='Теннис',volleyball='Волейбол')
TZ=ZoneInfo('Asia/Almaty')
@lru_cache(maxsize=1)
def engine():
    url=os.environ.get('DATABASE_URL')
    if not url: raise RuntimeError('Укажите DATABASE_URL')
    if url.startswith('postgresql://'):url=url.replace('postgresql://','postgresql+psycopg://',1)
    return sa.create_engine(url)
def query(c,sql,**p):
    rows=[dict(r) for r in c.execute(sa.text(sql),p).mappings()]
    if c.dialect.name=='sqlite':
        for r in rows:
            for k in ('payload','parameters'):
                if isinstance(r.get(k),str):r[k]=json.loads(r[k])
            if 'active' in r and r['active'] is not None:r['active']=bool(r['active'])
    return rows
def esc(x):return html.escape(str(x if x is not None else '—'),quote=True)
def fmt(x):
    if isinstance(x,str):
        try:x=dt.datetime.fromisoformat(x.replace('Z','+00:00'))
        except ValueError:return x
    if isinstance(x,dt.datetime): return x.astimezone(TZ).strftime('%d.%m.%Y %H:%M') if x.tzinfo else x.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime('%d.%m.%Y %H:%M')
    return str(x) if x is not None else '—'
def money(x):return format(Decimal(str(x)).normalize(),'f')
def href(path,**params):return esc(path+'?'+urlencode({k:v for k,v in params.items() if v is not None}))
def link(url,label):
    if not isinstance(url,str) or urlsplit(url).scheme not in ('http','https') or not urlsplit(url).hostname:return esc(label)
    return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(label)} ↗</a>'
def page(title,body):
    return HTMLResponse('''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SportBot</title><style>
    *{box-sizing:border-box}body{margin:0;background:#f3f6fa;color:#172335;font:15px system-ui,sans-serif}header{background:#14243b;color:white;padding:20px 5%;display:flex;align-items:center;gap:30px}header a{color:white;text-decoration:none;font-weight:700}main{max-width:1440px;margin:auto;padding:25px}h1{font-size:27px;margin:0 0 14px}h2{font-size:19px;margin:25px 0 10px}a{color:#245f9d}small,.muted{color:#65758b}section,.panel{background:white;border:1px solid #dbe3ed;border-radius:12px;padding:18px;margin:12px 0;overflow:auto}.cards{display:flex;gap:12px;flex-wrap:wrap}.metric{background:white;border:1px solid #dbe3ed;border-radius:12px;padding:16px;flex:1;min-width:160px}.metric b{display:block;font-size:26px;margin-top:6px}form{display:flex;gap:12px;flex-wrap:wrap;align-items:end}label{display:flex;flex-direction:column;gap:5px;font-size:13px}input,select,button{padding:9px;border:1px solid #c9d5e4;border-radius:6px;font:inherit;background:white}button{background:#183e65;color:white;cursor:pointer}table{width:100%;border-collapse:collapse}td,th{padding:10px 9px;text-align:left;border-bottom:1px solid #e4eaf0;vertical-align:top}th{font-size:12px;color:#5b6c82;text-transform:uppercase;letter-spacing:.04em}tr:hover td{background:#f6f9fc}.num{font-weight:700;font-variant-numeric:tabular-nums}.tag{display:inline-block;background:#e9f0f8;padding:3px 8px;border-radius:5px;margin:2px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}details{margin:8px 0}summary{cursor:pointer}.pages{display:flex;gap:20px;margin:15px 0}.warn{border-left:3px solid #be8a35;padding:10px;color:#735523;background:#fff9ee}</style><header><a href="/">SPORTBOT / DATA</a><span>Локальная исследовательская панель</span></header><main>'''+f'<h1>{esc(title)}</h1>'+body+'</main></html>')
def options(values,current,all_name='Все'):
    return '<option value="">'+esc(all_name)+'</option>'+''.join(f'<option value="{esc(k)}"'+(' selected' if k==current else '')+'>'+esc(v)+'</option>' for k,v in values.items())
def tab(headers,rows):
    return '<table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+str(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table>' if rows else '<p class="muted">Нет данных по выбранным условиям.</p>'
def title_for(r):return r.get('display_name') or 'Названия участников не получены'
# Current means last saved provider snapshot, not live.
CURRENT='''WITH latest AS (SELECT source,sport,event_id,MAX(observed_at) AS observed_at FROM odds_history GROUP BY source,sport,event_id), filtered AS (SELECT o.source,o.sport,o.event_id,COUNT(*) AS quotes,MIN(o.price) AS min_price,MAX(o.price) AS max_price FROM odds_history o JOIN latest l ON o.source=l.source AND o.sport=l.sport AND o.event_id=l.event_id AND o.observed_at=l.observed_at WHERE o.price>=:lo AND o.price<=:hi AND (:source='' OR o.source=:source) AND (:sport='' OR o.sport=:sport) AND (:active=0 OR o.active=true) GROUP BY o.source,o.sport,o.event_id), grouped AS (SELECT m.sport,m.match_id,SUM(f.quotes) AS quotes,COUNT(DISTINCT f.source) AS books,MIN(f.min_price) AS min_price,MAX(f.max_price) AS max_price FROM filtered f JOIN v_match_sources m ON m.source=f.source AND m.sport=f.sport AND m.event_id=f.event_id GROUP BY m.sport,m.match_id) '''
MATCH_NAMES='''COALESCE((SELECT string_agg(p.name, ' — ' ORDER BY CASE p.side WHEN 'home' THEN 0 WHEN 'away' THEN 1 ELSE 2 END,p.participant_id) FROM source_match_participants p WHERE p.source=m.source AND p.sport=m.sport AND p.event_id=m.event_id AND p.observed_at=m.observed_at), '')'''
def name_sql(c):
    if c.dialect.name=='sqlite':return MATCH_NAMES.replace("string_agg(p.name, ' — ' ORDER BY CASE p.side WHEN 'home' THEN 0 WHEN 'away' THEN 1 ELSE 2 END,p.participant_id)","group_concat(p.name, ' — ')")
    return MATCH_NAMES
@app.get('/',response_class=HTMLResponse)
def dashboard(sport:str='',source:str='',q:str='',lo:float=1.01,hi:float=1000,active:int=1,page_no:int=Query(1,ge=1),books:int=Query(1,ge=1,le=3)):
    if sport not in ('',*SPORTS) or source not in ('',*SOURCES[:3]) or not (0<lo<=hi<=1000000):raise HTTPException(400,'Некорректные фильтры')
    with engine().connect() as c:
        counts=query(c,"SELECT (SELECT COUNT(*) FROM v_matches) matches,(SELECT COUNT(*) FROM odds_history) quotes,(SELECT COUNT(*) FROM news_articles) news,(SELECT COUNT(*) FROM match_statistics) stats")[0]
        p=dict(lo=lo,hi=hi,source=source,sport=sport,active=active,books=books,q='%'+q.casefold()+'%',n=50,offset=(page_no-1)*50)
        names=name_sql(c)
        base=CURRENT+f'''SELECT m.sport,m.match_id,m.starts_at,g.quotes,g.books,g.min_price,g.max_price,{names} AS display_name,ce.name AS competition FROM grouped g JOIN v_matches m ON m.sport=g.sport AND m.match_id=g.match_id LEFT JOIN source_entities ce ON ce.source=m.source AND ce.sport=m.sport AND ce.kind='competitions' AND ce.external_id=m.competition_id WHERE g.books>=:books AND (LOWER({names}) LIKE :q OR LOWER(COALESCE(ce.name,'')) LIKE :q)'''
        total=query(c,'SELECT COUNT(*) AS n FROM ('+base+') q',**p)[0]['n'];rs=query(c,base+' ORDER BY m.starts_at,m.match_id LIMIT :n OFFSET :offset',**p)
    b='<div class="cards">'+''.join(f'<div class="metric">{esc(label)}<b>{counts[k]:,}</b></div>' for k,label in [('matches','Матчи в базе'),('quotes','Сохранённые котировки'),('news','Записи новостей'),('stats','Записи статистики')])+'</div>'
    b+='<section><form><label>Спорт<select name="sport">'+options(SPORT_NAMES,sport)+'</select></label><label>Букмекер<select name="source">'+options({k:NAMES[k] for k in SOURCES[:3]},source)+'</select></label>'
    b+=f'<label>Команда / турнир<input name="q" value="{esc(q)}"></label><label>Коэффициент от<input type="number" step=".01" name="lo" value="{lo}"></label><label>До<input type="number" step=".01" name="hi" value="{hi}"></label><label>Минимум букмекеров<select name="books">'+''.join(f'<option {"selected" if i==books else ""}>{i}</option>' for i in (1,2,3))+'</select></label><label>Доступность<select name="active"><option value="1" '+('selected' if active else '')+'>Только активные</option><option value="0" '+('' if active else 'selected')+'>Все сохранённые</option></select></label><button>Найти</button></form><p class="muted">Последние сохранённые снимки, не live. Число букмекеров означает наличие подходящих котировок на матч, не одинаковый исход.</p></section>'
    b+=f'<section><h2>Найдено матчей: {total}</h2>'+tab(['Матч','Турнир','Начало (Алматы)','Букмекеры','Котировки в диапазоне','Диапазон'],[[f'<a href="{href("/match",sport=r["sport"],match_id=r["match_id"],lo=lo,hi=hi,source=source,active=active)}">{esc(title_for(r))}</a>',esc(r['competition']),esc(fmt(r['starts_at'])),esc(r['books']),esc(r['quotes']),esc(money(r['min_price'])+' – '+money(r['max_price']))] for r in rs])
    args=dict(sport=sport,source=source,q=q,lo=lo,hi=hi,active=active,books=books)
    b+='<div class="pages">'+(f'<a href="{href("/",**args,page_no=page_no-1)}">← Назад</a>' if page_no>1 else '')+f'<span>Страница {page_no}</span>'+(f'<a href="{href("/",**args,page_no=page_no+1)}">Далее →</a>' if total>page_no*50 else '')+'</div></section>'
    return page('Поиск матчей и коэффициентов',b)

@lru_cache(maxsize=8)
def dictionaries(source,run_id):
    with engine().connect() as c: rows=query(c,"SELECT path,payload FROM source_dictionaries WHERE source=:s AND run_id=:r AND path LIKE 'dictionaries/%'",s=source,r=run_id)
    markets={};outcomes={}
    for row in rows:
        d=row['payload'];path=row['path']
        if not isinstance(d,dict):continue
        if source=='olimpbet' and path.endswith('/markets.json'):
            for m in d.get('items',[]):
                markets[str(m['id'])]=m.get('name');outcomes.update({(str(m['id']),str(o['id'])):o.get('shortName') or o.get('name') for o in m.get('orderedOutcomeTypes',[])})
        elif source=='winline' and '/outcomes-' in path:
            outcomes.update({str(o['id']):o.get('name') for o in d.get('rows',[])})
        elif source=='xbet' and '/part-' in path:
            for group in d.values():
                if not isinstance(group,dict):continue
                for k,m in group.items():
                    if not isinstance(m,dict):continue
                    markets[k]=m.get('N');outcomes.update({(k,o):v.get('N') for o,v in m.get('M',{}).items() if isinstance(v,dict)})
    return markets,outcomes

def quote_label(r):
    m,o=dictionaries(r['source'],r['run_id']);mid=str(r['market_id']);oid=str(r['outcome_id']);p=r.get('parameters') or {};name=m.get(mid) or 'Рынок без названия';out=o.get((mid,oid)) or o.get(oid) or 'Исход без названия'
    if r['source']=='olimpbet':param=', '.join(str(x.get('value')) for x in p.get('parameters') or [])
    elif r['source']=='winline':param=p.get('specifiers') or ''
    else:param=str((p.get('event_params') or {}).get('params') or (p.get('parameter') if p.get('parameter') is not None else ''))
    return name,out,param

@app.get('/match',response_class=HTMLResponse)
def match(sport:str,match_id:str,lo:float=1.01,hi:float=1000,source:str='',active:int=1,page_no:int=Query(1,ge=1)):
    if sport not in SPORTS or source not in ('',*SOURCES[:3]) or not (0<lo<=hi<=1000000):raise HTTPException(400,'Некорректные фильтры')
    p=dict(sport=sport,match_id=match_id,lo=lo,hi=hi,source=source,active=active,n=150,offset=(page_no-1)*150)
    with engine().connect() as c:
        rows=query(c,f'''SELECT m.source,m.event_id,m.observed_at,m.starts_at,m.home_score,m.away_score,{name_sql(c)} AS display_name,l.source_url,l.url_kind,ce.name AS competition FROM v_match_sources m LEFT JOIN source_event_links l ON l.source=m.source AND l.sport=m.sport AND l.event_id=m.event_id LEFT JOIN source_entities ce ON ce.source=m.source AND ce.sport=m.sport AND ce.kind='competitions' AND ce.external_id=m.competition_id WHERE m.sport=:sport AND m.match_id=:match_id ORDER BY CASE m.source WHEN 'flashscore' THEN 0 ELSE 1 END''',**p)
        if not rows:raise HTTPException(404,'Матч не найден')
        odds_sql='''FROM v_odds_current o WHERE o.sport=:sport AND o.match_id=:match_id AND o.price>=:lo AND o.price<=:hi AND (:source='' OR o.source=:source) AND (:active=0 OR o.active=true)'''
        total=query(c,'SELECT COUNT(*) AS n '+odds_sql,**p)[0]['n'];odds=query(c,'SELECT o.source,o.run_id,o.price,o.active,o.observed_at,o.market_id,o.outcome_id,o.parameters,o.period '+odds_sql+' ORDER BY o.source,o.market_id,o.outcome_id,o.price,o.quote_key LIMIT :n OFFSET :offset',**p)
        join=" JOIN v_match_sources m ON m.source=d.source AND m.sport=d.sport AND m.event_id=d.event_id WHERE m.sport=:sport AND m.match_id=:match_id"
        stats=query(c,'SELECT d.period,d.group_name,d.name,d.home_value,d.away_value,d.observed_at FROM match_statistics d'+join+' ORDER BY d.observed_at DESC,d.period,d.name LIMIT 200',**p)
        lineups=query(c,'SELECT d.side,d.name,d.kind,d.reason,d.observed_at FROM lineups d'+join+' ORDER BY d.observed_at DESC,d.kind,d.side,d.name LIMIT 200',**p)
        docs=query(c,'SELECT d.kind,d.payload,d.observed_at FROM match_documents d'+join+" AND d.kind IN ('history.json','h2h.txt','standings.txt','missing_players.json','predicted_lineups.json','lineups.json','summary.txt','player_statistics.raw','match_news.raw') ORDER BY d.observed_at DESC",**p)
        news=query(c,"""SELECT DISTINCT a.title,a.url,a.published_at FROM news_articles a JOIN news_entities n ON a.source=n.source AND a.sport=n.sport AND a.article_id=n.article_id AND a.observed_at=n.observed_at JOIN v_match_sources m ON m.source=n.source AND m.sport=n.sport AND m.event_id=n.external_id WHERE n.kind='matches' AND m.sport=:sport AND m.match_id=:match_id ORDER BY a.published_at DESC LIMIT 50""",**p)
    b=f'<p>{esc(rows[0]["competition"])} · {esc(SPORT_NAMES[sport])} · {esc(fmt(rows[0]["starts_at"]))}</p><section><h2>Источники</h2>'+tab(['Источник','Участники у источника','Время наблюдения','Ссылка'],[[esc(NAMES[r['source']]),esc(title_for(r)),esc(fmt(r['observed_at'])),link(r['source_url'],'Страница матча' if r['url_kind']=='derived_event' else 'Страница турнира') if r['source_url'] else 'Нет ссылки'] for r in rows])+'<small>Ссылки сформированы по маршрутам из HAR, открытие каждого адреса не проверялось.</small></section>'
    b+=f'<section><h2>Котировки: {total}</h2><form><input type="hidden" name="sport" value="{esc(sport)}"><input type="hidden" name="match_id" value="{esc(match_id)}"><label>Букмекер<select name="source">'+options({k:NAMES[k] for k in SOURCES[:3]},source)+f'</select></label><label>От<input type="number" step=".01" name="lo" value="{lo}"></label><label>До<input type="number" step=".01" name="hi" value="{hi}"></label><label>Доступность<select name="active"><option value="1" {"selected" if active else ""}>Активные</option><option value="0" {"" if active else "selected"}>Все</option></select></label><button>Фильтр</button></form>'
    qrows=[]
    for r in odds:
        m,o,param=quote_label(r);sub=(r.get('parameters') or {}).get('subgame_name') or r.get('period') or ''
        qrows.append([esc(NAMES[r['source']]),esc(m),esc(o),esc(param),esc(sub),f'<span class="num">{esc(money(r["price"]))}</span>',esc('Да' if r['active'] is True else 'Нет' if r['active'] is False else 'Неизвестно'),esc(fmt(r['observed_at']))])
    b+=tab(['Букмекер','Рынок','Исход','Параметр','Период','Коэф.','Активен','Снимок'],qrows)
    args=dict(sport=sport,match_id=match_id,lo=lo,hi=hi,source=source,active=active)
    b+='<div class="pages">'+(f'<a href="{href("/match",**args,page_no=page_no-1)}">← Назад</a>' if page_no>1 else '')+f'Страница {page_no}'+(f'<a href="{href("/match",**args,page_no=page_no+1)}">Далее →</a>' if total>page_no*150 else '')+'</div><small>Названия из словарей поставщиков. Несопоставленные рынки не считаются одинаковыми.</small></section>'
    b+='<section><h2>Статистика</h2>'+tab(['Период','Показатель','Хозяева','Гости','Наблюдение'],[[esc(r['period']),esc(r['name']),esc(r['home_value']),esc(r['away_value']),esc(fmt(r['observed_at']))] for r in stats])+'</section>'
    b+='<section><h2>Составы и отсутствующие</h2>'+tab(['Сторона','Игрок','Тип записи','Причина','Наблюдение'],[[esc(r['side']),esc(r['name']),esc(r['kind']),esc(r['reason']),esc(fmt(r['observed_at']))] for r in lineups])+'</section>'
    b+='<section><h2>Новости матча</h2>'+tab(['Публикация','Дата'],[[link(r['url'],r['title']),esc(fmt(r['published_at']))] for r in news])+'</section>'
    latest_docs={}
    for d in docs:latest_docs.setdefault(d['kind'],d)
    h2h=latest_docs.get('h2h.txt',{}).get('payload') or {}
    groups={};group='История встреч'
    if isinstance(h2h,dict):
        for rr in h2h.get('records',[]):
            x=dict(rr)
            if x.get('KB'):group=x['KB']
            if x.get('KP') and x.get('AC')=='3' and x.get('KU') is not None and x.get('KT') is not None:
                groups.setdefault(group,[]).append([esc(fmt(dt.datetime.fromtimestamp(int(x['KC']),dt.timezone.utc))) if str(x.get('KC','')).isdigit() else '—',esc(x.get('KF')),esc(x.get('FH')),esc(str(x['KU'])+' : '+str(x['KT'])),esc(x.get('FK'))])
    if groups:
        b+='<section><h2>История встреч · Flashscore</h2>'+''.join('<h3>'+esc(k)+'</h3>'+tab(['Дата','Турнир','Хозяева','Счёт','Гости'],v[:10]) for k,v in groups.items())+'</section>'
    standings=latest_docs.get('standings.txt',{}).get('payload') or {}
    ranks=[]
    if isinstance(standings,dict):
        for rr in standings.get('records',[]):
            x=dict(rr)
            if 'TN' in x and 'TR' in x:ranks.append([esc(x.get(k)) for k in ('TR','TN','TM','TW','TDR','TL','TG','TP')])
    if ranks:b+='<section><h2>Турнирная таблица · Flashscore</h2>'+tab(['Место','Участник','Игры','Победы','Ничьи','Поражения','Счёт','Очки'],ranks[:100])+'</section>'
    b+='<section><h2>Доступные материалы Flashscore</h2><small>Исходные сохранённые данные, не аналитические выводы.</small>' 
    seen=set()
    for d in docs:
        if d['kind'] in seen:continue
        seen.add(d['kind']);payload=json.dumps(d['payload'],ensure_ascii=False,indent=2,default=str);b+=f'<details><summary>{esc(d["kind"])} · {esc(fmt(d["observed_at"]))}</summary><pre>{esc(payload[:20000])}</pre>'+('<p>Показаны первые 20 000 символов; полный ответ хранится в БД.</p>' if len(payload)>20000 else '')+'</details>'
    b+=('</section>' if seen else '<p>Нет сохранённых материалов.</p></section>')
    return page(title_for(rows[0]),b)

if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=8000)
