# SportBot v2: data flow

This is the canonical SQLite model. Experimental API caches and `external_matches` are not used.

## Canonical objects

- `sports`, `teams`, `players`, `competitions`, `seasons`
- `canonical_matches`, `match_participants`
- `target_scope_competitions`: one canonical competition ID per customer-requested sport/country/league, independent of provider IDs
- `team_external_ids`, `player_external_ids`, `competition_external_ids`, `match_external_ids`
- `provider_payloads`: original API responses keyed by provider, endpoint and request parameters
- `match_snapshots`: provider evidence for a canonical fixture (details, statistics)
- `odds_events`: external bookmaker-API event IDs; `match_id` is optional until verified
- `odds_snapshots`: append-only raw odds JSON per provider/event/time
- `odds_quotes`: searchable bookmaker/market/outcome/price rows tied to one snapshot
- `news_sources`, `news_articles`, `news_article_sources`, `news_article_teams`
- `news_ai_screenings`: selected/uncertain/rejected headline IDs per team and Groq model, optional Russian AI headline (`title_ru`) and shared event ID (`event_id`) for grouping reports of the same event; schema upgrades in place
- `bot_sessions`: selected sport and team for each authorized Telegram user
- `bot_metadata`: Telegram long-polling update offset so restarts resume safely

**Clean-import invariant:** `scripts/scoped_ingest.py` checks `config/target_competitions.json` before creating canonical objects. Unrequested, ambiguous, friendly and youth competitions are excluded, as are women's football/hockey and non-singles tennis. An API-Sports league ID is matched only in the API-Sports namespace; other provider league IDs do not inherit its meaning. `target_scope_competitions` represents the approved tournament across providers.

One entity can have IDs from several providers. Equal names are **not** enough to merge entities. A cross-provider fixture links IDs only when the canonical competition, both participants in order and kickoff (within 15 minutes) agree uniquely. All other identities remain isolated until better evidence exists. This favors a missing match/duplicate over silently joining unrelated teams.

To audit existing duplicate team candidates and conflicting schedules **without changing the catalog**, run `python scripts/audit_teams.py`. To experiment with iterative identity inference from already-linked opponents and fixture evidence, run `python scripts/reconcile_teams.py`. Explicit women's team labels can be reviewed with `python scripts/mark_team_genders.py` and optionally persisted with `--apply`; this does not merge any identities. See [team identity audit](team_identity_audit.md) and [read-only reconciliation](team_reconciliation.md) for options, report semantics and safety warnings.

News links are technical **mentions** and do not establish that a claim about injury or availability is true.
The Telegram news button re-runs title screening on demand; its saved decisions are **not** verified medical or transfer facts. See [Telegram demo](telegram.md).

Odd quotes are observed bookmaker *prices*, not win probabilities calculated by SportBot, and do not represent stake volume. Missing markets do not imply a bookmaker offers no bets at all.

For all odds collector options, provider-specific bulk limits, repeat snapshots and verified manual links see [docs/odds.md](odds.md).

## Clean start (Windows PowerShell)

Close all running SportBot processes before reset.

```powershell
git pull
python -m unittest discover -s tests -p "test_data_model.py"
python scripts/reset_database.py --yes --discard
python scripts/fill_database.py --days 14 --news-days 14 --news-pages 300
python scripts/catalog.py stats
python scripts/match_card.py search --team Chelsea --sport football
```

`reset_database.py --yes --discard` removes the selected DB and its SQLite sidecars **without a backup**. Run with the bot and collectors stopped. The `.env` file remains. Without `--discard`, reset still makes an online backup. All API calls are made by the separate fill command. For Docker/VPS instructions see [Docker quickstart](docker.md).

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
- SportsAPI.app bulk backfill covers five sports, but only client-scope competitions enter the new catalog. Actual API allowances and ATP/WTA singles coverage require live verification.
- SportsEvents24 often omits stable team IDs; such match participants are not fabricated.
- Provider matches are kept separate until equivalence is verified, automatically by unique fixture evidence or explicitly by the developer.
- `python scripts/catalog.py mappings --provider sportsapi_app` lists currently verified cross-provider mappings. The SportsAPI.app search candidate IDs are tracked separately until confirmed.
- The archive stores publisher RSS data and article text, but does not validate all journalistic claims.
