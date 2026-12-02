from paths import ROOT, SNAPSHOTS
import csv
import json
import re
import sqlite3
from pathlib import Path

root = ROOT
out = root / 'outputs/customer-coverage'
old = json.loads((SNAPSHOTS / 'olimp-schedule.json').read_text())
new = json.loads((SNAPSHOTS / 'olimp-schedule-pass2.json').read_text())
assert len(new) == 9
assert all(p['reached_end'] and len(p['rows']) == int(p['label'].rsplit(' | ', 1)[1]) for p in new.values())
database = root / 'data/customer-coverage.sqlite3'
with sqlite3.connect(database) as db:
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('''CREATE TABLE IF NOT EXISTS event_followup (
        url TEXT PRIMARY KEY, tournament_url TEXT NOT NULL REFERENCES catalog(url),
        participant_1 TEXT NOT NULL, participant_2 TEXT NOT NULL, kickoff_raw TEXT,
        observed_at_utc TEXT NOT NULL, odds_display_raw TEXT NOT NULL, source_cells_json TEXT NOT NULL
    )''')
    rows = []
    counts = []
    changed = 0
    for url, current in new.items():
        previous = {r['url']:r for r in old[url]['rows']}
        latest = {r['url']:r for r in current['rows']}
        delta = sum(previous[u]['cells'][-1].splitlines()[:-1] != latest[u]['cells'][-1].splitlines()[:-1]
                    for u in previous.keys() & latest.keys())
        changed += delta
        counts.append([current['label'].rsplit(' | ',1)[0],len(previous),len(latest),
                       len(latest.keys()-previous.keys()),len(previous.keys()-latest.keys()),delta])
        for row in latest.values():
            cells = row['cells']
            first, second = cells[0].splitlines()
            kickoff = next((v for v in cells[1:-1] if re.search(r'\d\d:\d\d',v)),None)
            rows.append((row['url'],url,first,second,kickoff,row['at'],cells[-1],
                         json.dumps(cells,ensure_ascii=False)))
    db.executemany('INSERT OR REPLACE INTO event_followup VALUES (?,?,?,?,?,?,?,?)',rows)
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert not db.execute('PRAGMA foreign_key_check').fetchall()
    print('base, followup, unique overall', *(db.execute(sql).fetchone()[0] for sql in (
        'SELECT count(*) FROM events','SELECT count(*) FROM event_followup',
        'SELECT count(*) FROM (SELECT url FROM events UNION SELECT url FROM event_followup)')))
    for name, query in {
        'events-pass2.csv': 'SELECT * FROM event_followup ORDER BY tournament_url,url',
        'events-combined.csv': '''SELECT c.sport,c.source_label AS tournament,f.url,f.tournament_url,
            f.participant_1,f.participant_2,f.kickoff_raw,f.observed_at_utc,f.odds_display_raw
            FROM event_followup f JOIN catalog c ON c.url=f.tournament_url
            UNION ALL
            SELECT c.sport,c.source_label,e.url,e.tournament_url,e.participant_1,e.participant_2,
            e.kickoff_raw,e.observed_at_utc,e.odds_display_raw
            FROM events e JOIN catalog c ON c.url=e.tournament_url
            WHERE NOT EXISTS (SELECT 1 FROM event_followup f WHERE f.url=e.url)
            ORDER BY 1,2,3'''
    }.items():
        result=db.execute(query)
        with (out/name).open('w', newline='', encoding='utf-8-sig') as f:
            writer=csv.writer(f)
            writer.writerow([col[0] for col in result.description])
            writer.writerows(result)
with (out/'coverage-pass2.csv').open('w', newline='', encoding='utf-8-sig') as f:
    writer=csv.writer(f)
    writer.writerow(['tournament','first_pass','followup','new_urls','missing_urls','line_cells_changed'])
    writer.writerows(counts)
print('pages', counts)
print('changed', changed)
