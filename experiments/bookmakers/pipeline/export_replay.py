from paths import ROOT, SNAPSHOTS
import json, sqlite3
from pathlib import Path
root = ROOT
with sqlite3.connect(root/'data/customer-coverage.sqlite3') as db:
    db.row_factory = sqlite3.Row
    def rows(query):
        return [dict(r) for r in db.execute(query)]

    bundle = {
        'olimpbet': rows("""SELECT e.url,e.tournament_url,c.sport,c.source_label AS league,
            e.participant_1,e.participant_2,e.kickoff_raw,e.observed_at_utc,e.odds_display_raw
            FROM events e JOIN catalog c ON c.url=e.tournament_url UNION
            SELECT e.url,e.tournament_url,c.sport,c.source_label,e.participant_1,e.participant_2,
            e.kickoff_raw,e.observed_at_utc,e.odds_display_raw
            FROM event_followup e JOIN catalog c ON c.url=e.tournament_url"""),
        'xbet': rows("""SELECT source_url AS url,source_league AS league,participant_1,participant_2,
            source_date,source_time,observed_at_utc,odds_json FROM xbet_cards ORDER BY source_url"""),
    }
    decisions = {}
    for r in rows("""SELECT source_url AS url, reference_url, evidence FROM xbet_reconciliation
                        WHERE status='matched'
                     UNION ALL SELECT xbet_url,olimp_url,matched_by FROM xbet_olimp_manual
                        WHERE olimp_url IS NOT NULL"""):
        assert r['url'] not in decisions
        decisions[r['url']] = dict(reference_url=r['reference_url'], evidence=r['evidence'])
    for x in bundle['xbet']:
        if x['url'] in decisions:
            for key in ('participant_1','participant_2','league','source_date','source_time'):
                decisions[x['url']][key] = x[key]
    for filename,value in [('replay-snapshots.json',bundle),('replay-reviewed-links.json',decisions)]:
        (root/'data'/filename).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
