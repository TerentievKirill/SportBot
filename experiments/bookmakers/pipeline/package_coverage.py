from paths import ROOT, SNAPSHOTS
import csv
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

shared = SNAPSHOTS
root = ROOT
data = root / 'data'
out = root / 'outputs' / 'customer-coverage'
out.mkdir(parents=True, exist_ok=True)
data.mkdir(exist_ok=True)
load = lambda name: json.loads((shared / f'olimp-{name}.json').read_text())
catalog, schedule, cards = (load(n) for n in ('catalog','schedule','cards'))
excluded = re.compile(r'Статистика|Товарищ|Благотвор|Итоги', re.I)
sport_for = {url: sport for sport, entries in catalog.items() for url, _ in entries}

with sqlite3.connect(data / 'customer-coverage.sqlite3') as db:
    db.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS catalog(url TEXT PRIMARY KEY, sport TEXT, source_label TEXT, site_count INTEGER, captured_rows INTEGER, status TEXT);
    CREATE TABLE IF NOT EXISTS events(url TEXT PRIMARY KEY, tournament_url TEXT REFERENCES catalog(url), source_event_id TEXT, participant_1 TEXT, participant_2 TEXT, kickoff_raw TEXT, observed_at_utc TEXT, odds_display_raw TEXT, source_cells_json TEXT);
    CREATE TABLE IF NOT EXISTS card_samples(url TEXT REFERENCES events(url), observed_at_utc TEXT, title TEXT, market_view TEXT, browser_snapshot TEXT, PRIMARY KEY(url, observed_at_utc));
    """)
    coverage = []
    for url, sport in sport_for.items():
        label, count = next(l for u,l in catalog[sport] if u==url).rsplit(' | ', 1)
        e = schedule.get(url)
        found = len(e['rows']) if e and not excluded.search(label) else None
        status = ('excluded' if excluded.search(label) else 'catalog_only' if found is None
                  else 'counter_gap' if found != int(count) else 'counter_matches')
        coverage.append((url, sport, label, int(count), found, status))
    db.executemany('INSERT OR REPLACE INTO catalog VALUES (?,?,?,?,?,?)', coverage)
    events = []
    for url, e in schedule.items():
        if excluded.search(e['label']):
            continue
        for row in e['rows']:
            cells = row['cells']
            first, second = cells[0].splitlines()
            kickoff = next((v for v in cells[1:-1] if re.search(r'\d\d:\d\d', v)), None)
            events.append((row['url'], url, row['url'].rsplit('/',1)[-1], first, second,
                           kickoff, e['at'], cells[-1], json.dumps(cells,ensure_ascii=False)))
    db.executemany('INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?)', events)
    db.executemany('INSERT OR REPLACE INTO card_samples VALUES (?,?,?,?,?)', (
        (c['url'],c['at'],c['title'],c['mode'],c['raw']) for c in cards
    ))
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert not db.execute('PRAGMA foreign_key_check').fetchall()
    export = {
        'events.csv': '''SELECT c.sport,c.source_label AS tournament,e.* FROM events e
                         JOIN catalog c ON e.tournament_url=c.url ORDER BY c.sport,c.source_label,e.url''',
        'coverage.csv': 'SELECT * FROM catalog ORDER BY sport, source_label',
    }
    for name, sql in export.items():
        result = db.execute(sql)
        with (out / name).open('w', newline='', encoding='utf-8-sig') as f:
            writer=csv.writer(f)
            writer.writerow([column[0] for column in result.description])
            writer.writerows(result)
    print(db.execute('''SELECT sport,count(DISTINCT tournament_url),count(*)
        FROM events JOIN catalog ON tournament_url=catalog.url GROUP BY sport''').fetchall())
    print('gap', db.execute("SELECT count(*) FROM catalog WHERE status='counter_gap'").fetchone()[0])
    print('links distinct',len(events),len({e[0] for e in events}), 'cards', len(cards))
(out / 'card-samples.json').write_text(json.dumps(cards,ensure_ascii=False,indent=2),encoding='utf-8')
