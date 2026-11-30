# SportBot v2: data flow

This is the canonical SQLite model. Experimental API caches and `external_matches` are not used.

## Canonical objects

- `sports`, `teams`, `players`, `competitions`, `seasons`
- `canonical_matches`, `match_participants`
- `team_external_ids`, `player_external_ids`, `competition_external_ids`, `match_external_ids`
- `provider_payloads`: original API responses keyed by provider, endpoint and request parameters
- `match_snapshots`: provider evidence for a canonical fixture (details, statistics)
- `news_sources`, `news_articles`, `news_article_sources`, `news_article_teams`

One entity can have IDs from several providers. Entities with equal names are **not** merged automatically. Use an explicitly verified merge after inspecting both identities.

News links are technical **mentions** and do not establish that a claim about injury or availability is true.

## Clean start (Windows PowerShell)

Close all running SportBot processes before reset.

```powershell
git pull
python -m unittest discover -s tests -p "test_data_model.py"
python scripts/reset_database.py --yes
python scripts/sync_data.py --provider sportapi day --date 2026-12-05 --sports football
python scripts/news_collector.py sync --max-pages 20
python scripts/catalog.py stats
python scripts/match_card.py search --team Chelsea --sport football
python scripts/match_card.py card --source sportapi --sport football --id 18862626
```

`reset_database.py` replaces only the configured SQLite file and saves a recoverable copy in `data/backups/`. All API calls are made by the separate sync commands.

Optional sources:

```powershell
python scripts/sync_data.py --provider api-sports day --date 2026-11-30 --sports football hockey basketball volleyball
python scripts/sync_data.py --provider sportapi detail --sport football --id 18862626 --extended
python scripts/sync_data.py --provider sportapi history --sport football --id 18862626 --last 4
python scripts/catalog.py teams --name Chelsea
```

All commands take `--db` to select a different SQLite file. `--provider` and other global options precede the subcommand.

## Current limitations

- SportAPI and API-Sports free tier calendars and details may be unavailable for some dates or leagues.
- Tennis schedules need another source. The data model supports tennis players.
- SportsEvents24 often omits stable team IDs; such match participants are not fabricated.
- Provider matches are kept separate until equivalence is explicitly checked.
- The archive stores publisher RSS data and article text, but does not validate all journalistic claims.
