# SportBot: developer setup and command reference

Documentation for the research prototype, updated 2026-12-01. These commands are intended for **Windows PowerShell**, from the `SportBot` repository directory. This is not the user-facing Telegram interface.

Prefer a consistent environment instead of installing Python locally? See [Docker Compose quickstart](docker.md).
For the four-sport Telegram interface and on-demand Groq/odds behavior see [Telegram demo](telegram.md).

## Start here

```powershell
git pull
python --version
Copy-Item .env.example .env
# Open .env in an editor and replace only the placeholders for your providers.
python scripts/catalog.py stats
python scripts/match_card.py search --team Chelsea --sport football
python scripts/collect_odds.py --help
```

Python 3 is required; the basic collectors use the standard library. For the Groq experiment, install the client library separately: `python -m pip install groq`. On Windows, `python` means the Python interpreter available in your PATH. Scripts that use credentials load the repository-root `.env` automatically; setting PowerShell environment variables is **not** required. An already-set process environment variable takes precedence over the same name in `.env`.

**Secrets:** `.env` belongs only on your computer/server; `.env.example` contains placeholders, never working tokens. Do not commit `.env`, print keys in logs, or transfer development credentials to the customer's installation. Keys are unrelated: even similar names may represent different providers.

## Remember these six key names

| `.env` variable | Service | Used by | What it is for |
|---|---|---|---|
| `API_SPORTS_KEY` | [API-Sports](https://api-sports.io/) | `sync_data.py`, `collect_odds.py`, API probes | Football/hockey/basketball/volleyball schedules, stats and offered odds. |
| `SPORTAPI_KEY` | [SportAPI.ai](https://sportapi.ai/) | `sync_data.py` | Calendars and match details for football, hockey, basketball. |
| `SPORTSAPI_APP_KEY` | [SportsAPI.app](https://sportsapi.app/) | `collect_sportsapi_app.py`, `fill_database.py` | Broader schedule backfill and team/player search for five sports. **Not** the same as SportAPI.ai. |
| `GROQ_API_KEY` | [GroqCloud](https://console.groq.com/) | `screen_news_titles_groq.py`, `probe_news_groq.py`, `analyze_match.py` | LLM requests; Groq is **not** Grok (xAI). |
| `THE_ODDS_API_KEY` | [The Odds API](https://the-odds-api.com/) | `collect_odds.py` | Bulk main betting markets by league; extra markets per event. |
| `ODDS_API_IO_KEY` | [Odds-API.io](https://odds-api.io/) | `collect_odds.py` | Optional paid provider (new free keys paused). Leave empty: collector skips it without network calls. |

See [.env.example](../.env.example) for exact variable spellings. **Actual key values are not stored in documentation.** No new registration is needed for keys you already own. Configure keys for only the provider being used; there is no requirement to register with all services.

## Which command should I run?

| Goal | Command | Uses external requests? |
|---|---|---|
| Show what's in the database | `python scripts/catalog.py stats` | No |
| Find a team | `python scripts/catalog.py teams --name Chelsea` | No |
| Find a tennis player | `python scripts/catalog.py players --name Alcaraz` | No |
| Search next/local matches | `python scripts/match_card.py search --team Chelsea --sport football` | No |
| Create a match card | `python scripts/match_card.py card --source canonical --sport football --id 183` | No; ID must exist in your DB |
| Preview the 14-day database refill | `python scripts/fill_database.py --dry-run` | No |
| Refill requested tournaments and RSS news | `python scripts/fill_database.py --max-requests 90 --reserve-requests 5` | **Yes**: SportAPI.ai, SportsAPI.app, API-Sports, publisher RSS/pages |
| Preview twice-daily calendar update | `python scripts/refresh_schedules.py --dry-run` | No |
| Run calendar update once | `python scripts/auto_update.py schedules --once` | **Yes**: requested sports providers |
| Run half-hour news update once | `python scripts/auto_update.py news --once` | **Yes**: publisher feeds and article pages |
| Discard experimental DB and create an empty one | `python scripts/reset_database.py --yes --discard` | No; **permanently deletes selected DB** |
| Refresh one date from SportAPI.ai | `python scripts/sync_data.py --provider sportapi day --date 2026-12-05 --sports football hockey basketball` | Yes, unless cached |
| Refresh one date from API-Sports | `python scripts/sync_data.py --provider api-sports day --date 2026-12-01 --sports football hockey basketball volleyball` | Yes, unless cached; free date limits |
| News, all configured feeds | `python scripts/news_collector.py sync --days 14 --max-pages 80` | Yes, unless cached |
| News search, locally | `python scripts/news_collector.py search --team Arsenal --days 14 --limit 15` | No |
| Compare AI news-title decisions | `python scripts/screen_news_titles_groq.py --team Arsenal --days 14 --dry-run` | No in dry-run; normally **Groq credits** |
| Get bookmaker odds | `python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --max-requests 5` | **Yes**; see [odds guide](odds.md) |
| Inspect saved bookmaker odds | `python scripts/collect_odds.py list --sport football` | No |

`--help` is available for every script and for subcommands, e.g. `python scripts/sync_data.py range --help` or `python scripts/news_collector.py sync --help`. Options before an action word are **global**; for `sync_data.py`, `news_collector.py`, `catalog.py` and `collect_sportsapi_app.py`, put them **before** `day`, `sync`, `teams`, `backfill`, etc.

## 1. Schedules: `sync_data.py`

```powershell
python scripts/sync_data.py --provider sportapi --max-requests 20 --delay 7 range --from-date 2026-12-01 --days 7 --sports football hockey basketball
python scripts/sync_data.py --provider sportapi detail --sport football --id 18862626 --extended
python scripts/sync_data.py --provider sportapi history --sport football --id 18862626 --last 4
```

Global options: `--db PATH` (default `data/sportbot.sqlite3`), `--provider api-sports|sportapi` (default `sportapi`), `--max-requests N` (default 20), `--delay SECONDS` (default 2), `--timeout SECONDS` (default 20).

| Action | Options / defaults | Notes |
|---|---|---|
| `init` | None | Creates canonical schema, no sports API call. |
| `day` | `--date YYYY-MM-DD` (today), `--sports ...` (all supported), `--refresh` | One date; both providers. |
| `range` | `--from-date YYYY-MM-DD` (today), `--days N` (7, allowed 1–31), `--sports ...`, `--refresh` | SportAPI.ai: football/hockey/basketball; API-Sports: plus volleyball. |
| `month` | `--month YYYY-MM` (required), `--sports ...`, `--refresh` | Only SportAPI.ai. Could use many requests. |
| `detail` | `--sport`, `--id` (both required); `--extended`, `--refresh` | Only SportAPI.ai; optional squads/team information. |
| `history` | `--sport`, `--id` (required); `--last N` (4), `--refresh` | Only SportAPI.ai; previous matches. |

`--refresh` bypasses the cached provider payload; without it, a repeat call within the cache lifetime can cost **zero** API requests. For up-to-date odds use `collect_odds.py` separately; a calendar refresh is not an odds refresh.

## 2. Broader five-sport schedule: SportsAPI.app

Prefer the **bulk** collector for a broad 14-day schedule, rather than searching every known team.

```powershell
python scripts/collect_sportsapi_app.py --max-requests 90 backfill --from-date 2026-12-01 --days 14 --reserve-requests 5
python scripts/collect_sportsapi_app.py gaps --days 14 --max-teams 10 --dry-run
python scripts/collect_sportsapi_app.py --max-requests 6 gaps --team-id 358 --days 14
python scripts/collect_sportsapi_app.py --max-requests 1 seed --sport tennis --date 2026-12-05 --max-pages 1
```

Global options: `--db PATH`, `--max-requests N` (20), `--delay SECONDS` (7; code requires **at least 6.1**), `--timeout SECONDS` (20), `--force` (bypass checks/cache).

| Action | Options / defaults | Notes |
|---|---|---|
| `backfill` | `--from-date` (today), `--days` (14; 1–31), `--sports` (all 5), `--max-pages-per-day` (8), `--reserve-requests` (5), `--dry-run` | Compact summary pages; **partial** coverage possible if budget ends. |
| `gaps` | `--days` (14), `--max-teams` (10), `--sports`, `--team-id`, `--player-id`, `--team`, `--dry-run` | Discover only known participants with no fixtures in the requested window. Tennis participants are **players**. |
| `seed` | `--sport` (required), `--date` (today), `--max-pages` (1; 1–10) | One-day discovery, e.g. tennis. Does not guarantee ATP/WTA filtering. |

**`gaps --dry-run` is a candidate preview**, not a full proof of the remote matches. `SPORTSAPI_APP_KEY` is required for actual requests. The older SportsEvents24 collector is **not** a good broad default: its measured free account had 500 rows/month/IP and the quota was exhausted during research.

### All-in-one collection

```powershell
python scripts/fill_database.py --dry-run
python scripts/fill_database.py --from-date 2026-12-01 --days 14 --max-requests 90 --reserve-requests 5 --max-pages-per-day 8 --news-days 14 --news-pages 500
```

`fill_database.py` runs SportAPI.ai (`--sportapi-requests`, default 45), SportsAPI.app bulk `backfill` (`--max-requests`, default 90), API-Sports current-day schedule (`--api-sports-requests`, default 4), publisher news sync, then catalog stats. Coverage/random samples are optional with `--report`. `--skip-sportapi` and `--skip-api-sports` omit their respective stages. Only competitions in `config/target_competitions.json` are inserted as canonical fixtures. `--max-requests` caps SportsAPI.app calls **only**, not the other providers or publisher pages. `--news-pages` is the maximum count of article pages attempted. `--dry-run` makes no requests or DB changes.

For regular incremental updates use `refresh_schedules.py` (initial 14-day
backfill remains `fill_database.py`). The old duplicate `sync_all.py` and the
exhausted SportsEvents24 experiment were removed.

To enable background updates under Docker Compose: `docker compose up -d
news-updater schedule-updater`. News is refreshed every 30 minutes; schedules
at 07:00 and 19:00 local time by default. See [Docker automation](docker.md)
for budgets, cache TTL, configuration and log commands.

## 3. News archive: `news_collector.py`

```powershell
python scripts/news_collector.py sync --days 14 --max-pages 80
python scripts/news_collector.py refresh --team Arsenal --days 14 --max-pages 20
python scripts/news_collector.py search --team Arsenal --days 14 --limit 15
python scripts/news_collector.py stats
```

Global: `--db PATH` (default canonical DB), `--feeds PATH` (default `config/news_feeds.json`). `sync` and `refresh` options: `--timeout SECONDS` (15), `--max-pages N` (40), `--min-hours HOURS` (20, cooldown), `--days N` (no date filter by default), `--force` (ignore cooldown). `refresh` also requires `--team NAME`. `search`: `--team NAME` (required), `--days N` (30), `--limit N` (30). `stats` has no action-specific options.

RSS discovery stores article metadata; downloading text depends on publisher access. A string match may bring unrelated teams, women's teams, video pages or a feed with broad topics. **A stored news link is not a verified injury fact.** News ingestion never drops an article merely because AI considers it irrelevant.

### Groq (not Grok): experiments

```powershell
python scripts/screen_news_titles_groq.py --team Arsenal --days 14 --dry-run
python scripts/screen_news_titles_groq.py --team Arsenal --days 14 --models openai/gpt-oss-120b
python scripts/analyze_match.py list --team Chelsea
python scripts/analyze_match.py preview --team Chelsea
```

`screen_news_titles_groq.py` options: `--team` (Arsenal), `--days` (14), `--db PATH`, `--models NAME [NAME...]` (supported models depend on script), `--outdir PATH` (default `outputs/news_ai`), `--force` (repeat cached API calls), `--dry-run` (no LLM calls and no output). Without `--models`, the comparison script uses its configured **default model list**, potentially sending more than one request; for the single-model experiment pass it explicitly. Only titles+IDs go to this screener, **not** entire article bodies. LLM judgments need manual validation.

`analyze_match.py` supports `list`, `preview` (no API call) and `analyze` (Groq API request, results cached). It is a **separate older match-level experiment**, not the same as news-title screening. For details run `python scripts/analyze_match.py analyze --help`. Test Groq browser-search support separately; a Groq key alone does not guarantee the provider supports that feature.

## 4. Canonical catalog and checks

```powershell
python scripts/catalog.py stats
python scripts/catalog.py teams --name Chelsea --sport football --limit 50
python scripts/catalog.py players --name Alcaraz --sport tennis --limit 50
python scripts/catalog.py matches --team Chelsea --sport football --limit 30
python scripts/catalog.py mappings --provider sportsapi_app --limit 30
python scripts/catalog.py match --provider sportapi --sport football --id 18862626
python scripts/coverage_report.py --from-date 2026-12-01 --days 14 --news-days 14
python scripts/sample_schedule.py --from-date 2026-12-01 --days 14 --per-sport 2
```

`catalog.py` has a global `--db PATH`, and actions `init`, `stats`, `teams`, `players`, `matches`, `mappings`, `match`. Advanced manual corrections: `merge-teams`, `merge-players`, `merge-matches` with `--keep ID --remove ID --yes`. **Merging canonical entities changes relationships:** make a database backup, verify every mapping and do not run these as part of routine sync.

`match_card.py` supports `search --team NAME [--sport NAME] [--limit N]` and `card --source canonical|sportapi|sportsapi_app|api-sports|sportsevents24 --sport NAME --id ID [--output-dir PATH]`; global `--db PATH`. `card` is an **offline view**: missing injuries, detailed statistics or odds remain reported as unavailable until collected separately.

## 5. Storage and safe operation

- Default SQLite: `data/sportbot.sqlite3`; raw API cache in `provider_payloads`; snapshots of match details in `match_snapshots`; news in `news_*`; bookmaker history in `odds_*` (see [odds documentation](odds.md)).
- Provider IDs remain separate until a verifiable cross-provider match exists. A name alone is insufficient; search outputs may include unrelated/duplicate entities.
- Local outputs (reports, cards, model results) go under `outputs/`. **Do not treat a successful JSON write as proof that source data is current or correct.**
- `--max-requests` typically counts **this invocation only**. It is not a quota reset and not equivalent to the provider's billing units. Check official responses and dashboard usage.
- API-Sports free plans can reject dates/seasons despite returning a result for the same event ID. A missing odds/lineup/tennis response is a **coverage limitation**, not proof of absence.
- For the full `collect_odds.py` interface, resume instructions and SQLite schema see [docs/odds.md](odds.md).

**Clean rebuilding after the experimental catalog:** stop the bot, run `python scripts/reset_database.py --yes --discard`, then `python scripts/fill_database.py --days 14`. This deliberately does **not** preserve the old database. Without `--discard`, reset saves a backup under `data/backups/`. Routine sync, odds collection, news collection and queries do **not** require repeated resets. The legacy ID reconciler is no longer shipped.
