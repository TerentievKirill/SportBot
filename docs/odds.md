# Bookmaker odds: collection and stored history

This guide describes the **implemented** `scripts/collect_odds.py` interface (as of 2026-12-01).
It is not evidence that all supported leagues, bookmakers or markets are available on a free plan. These must be verified with actual API responses. All commands below use Windows PowerShell from the repository root.

## What we collect and why

- A **match** is an event with a provider-specific ID (not interchangeable with our `canonical_matches.id`).
- A **bookmaker** offers a **market** (result, handicap, total, team total, period, etc.) with one or more **outcomes** and decimal **prices**.
- A **snapshot** is what the API returned **at the time of our request**. Repeated collection adds new snapshots; it does not erase old ones.
- We preserve the full original JSON even if some unusual market does not fit our normalized fields.
- A bookmaker's price is **not** the actual chance of winning; real stake volumes are **not** obtained by these collectors.

## Where bulk works

| Provider | Bulk mode | What it can return | Caveats / quota |
|---|---|---|---|
| **API-Sports** | Football by date, up to **10 matches per page**; other supported sports by `--league` + `--season` | All betting markets returned for those events | Every page is a request. Free-tier date/season and odds availability can be restricted; tennis is not integrated. |
| **The Odds API** | One request per league (`--league soccer_epl`) | All currently priced events in that league for featured markets: `h2h`, `spreads`, `totals`; optionally `outrights` | Extra markets require `--event-id` and per-event requests. **Credits depend on markets/regions**, not just HTTP calls. |
| **Odds-API.io** | Discover upcoming events with `/events`, then up to **10 events per `/odds/multi` request** | When `--markets` is omitted, all markets that the selected bookmakers and account actually expose | **New free keys are paused**. Optional paid provider; discovery is a separate request. |

The Odds API and Odds-API.io are **different services**, with different keys and pricing. No provider offers a guaranteed free full all-sports/all-bookmakers/all-markets download.

## Keys and first test

Copy `.env.example` to `.env` once and replace only the placeholders for services you actually use:

```powershell
Copy-Item .env.example .env
```

| Provider | `.env` variable | Key source |
|---|---|---|
| API-Sports | `API_SPORTS_KEY` | [API-Sports dashboard](https://dashboard.api-sports.io/) |
| The Odds API | `THE_ODDS_API_KEY` | [The Odds API](https://the-odds-api.com/) |
| Odds-API.io | `ODDS_API_IO_KEY` | [Odds-API.io](https://odds-api.io/) |

Leave `ODDS_API_IO_KEY=` empty unless you already have a working key or purchase a paid plan. An empty key or unchanged `your_...` placeholder makes the Odds-API.io collector print `SKIP` and exit successfully **without any HTTP calls or database writes**. Neither the Telegram bot nor the normal schedule/news synchronizers request Odds-API.io automatically.

**Never commit `.env` or paste secret values into documentation, screenshots or issue reports.** The developer's keys are for research only; the customer must obtain their own production keys.

Before spending a quota:

```powershell
python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --dry-run
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --dry-run
python scripts/collect_odds.py --provider odds-api-io --sport football --league england-premier-league --bookmakers Bet365,Unibet --dry-run
```

**`--dry-run` displays only the plan.** It does not authenticate, inspect remote market availability or validate account entitlements. It uses no HTTP calls, keys or database writes.

## Actual collection examples

### 1. API-Sports

```powershell
# Football: get the day's odds, automatically paginate (up to 10 matches/page).
python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --max-requests 5

# If output reports PAUSED: resume with --start-page N, replace N below.
python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --start-page 4 --max-requests 5

# Hockey / basketball / volleyball: league and season, or one game ID.
python scripts/collect_odds.py --provider api-sports --sport hockey --league 57 --season 2026 --max-requests 2
python scripts/collect_odds.py --provider api-sports --sport basketball --match 123456 --max-requests 1
```

For football, `--league ID --season YYYY` and `--match ID` are also available. The script saves **all markets that the response contains**; do not set `--markets` for API-Sports. Date bulk is currently implemented **only for football**. Dates and seasons in examples are illustrative; free plans may reject them.

### 2. The Odds API

```powershell
# One request returns the whole currently priced Premier League slate,
# but only the featured markets. Region eu; decimal prices.
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --regions eu --max-requests 1

# One event: explicit market selection (event ID from this provider).
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --event-id REPLACE_WITH_ID --markets h2h,spreads,totals

# One event: discover all currently available markets, then request them.
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --event-id REPLACE_WITH_ID --all-markets --max-requests 2
```

The last example makes up to **two HTTP calls**, but may consume **many credits** if the event exposes numerous markets. Stop and assess the per-request credit estimate in the console before running on a paid account. `--all-markets` is supported **only with** `--event-id` on The Odds API; it does not bulk-fetch all exotic markets for the whole league.

### 3. Odds-API.io

This provider is optional and requires an existing working key or a paid subscription. **New free keys are not being issued.** The following examples are for users with access only; with no configured key, collection is skipped safely.

```powershell
# One discovery request, then odds in batches of 10 matches.
python scripts/collect_odds.py --provider odds-api-io --sport football --league england-premier-league --bookmakers Bet365,Unibet --max-requests 5

# Known provider event IDs: skip discovery, suitable for resuming.
python scripts/collect_odds.py --provider odds-api-io --sport football --event-ids 123,456,789 --bookmakers Bet365 --max-requests 1

# Optionally restrict markets (omitting this is broader).
python scripts/collect_odds.py --provider odds-api-io --sport football --event-ids 123,456 --bookmakers Bet365 --markets Moneyline
```

`--bookmakers` is mandatory: use **names enabled for your subscription**. The league slug above is only an example; confirm the provider's actual value first. If the request budget ends mid-list, the script prints the remaining IDs for `--event-ids`.

## Viewing history and matching events to our database

```powershell
# Shows provider event IDs, canonical match IDs (if linked), snapshots and quotes.
python scripts/collect_odds.py list --sport football --limit 100

# Latest snapshot only, with normalized bookmaker/market/outcome/line/price.
python scripts/collect_odds.py quotes --provider api-sports --sport football --event-id 1649502 --limit 1000

# Link only after comparing names, sport AND kickoff with the canonical match.
python scripts/catalog.py matches --team Chelsea --sport football
python scripts/collect_odds.py link --provider the-odds-api --sport football --event-id REPLACE_WITH_ID --canonical-match-id 183
```

The `link` example's IDs must be replaced with **verified matching IDs**; merely having the same team name is not enough. Match mappings to other sports providers are never silently invented. `quotes` shows the **latest** snapshot, while all older snapshots and prices stay stored for later analysis.

The odds tables are created automatically on the first non-dry-run collection or read command. They are added to the existing SQLite database without resetting schedules or news.

## Full `collect_odds.py` options

Run `python scripts/collect_odds.py --help` to check the current interface.

| Argument | Default | Purpose / valid use |
|---|---|---|
| `collect` / `list` / `quotes` / `link` | `collect` | Action: fetch / list events / show latest event prices / manually link provider event to canonical match. |
| `--db PATH` | `data/sportbot.sqlite3` | SQLite file to read/write; creates tables on first use. |
| `--provider NAME` | — | `api-sports`, `the-odds-api`, `odds-api-io`; required for `collect`, `quotes`, `link`. |
| `--sport NAME` | inferred only for The Odds API by league prefix | `football`, `hockey`, `basketball`, `volleyball`, `tennis`; explicitly required for API-Sports / Odds-API.io collection and for `quotes` / `link`. |
| `--date YYYY-MM-DD` | — | API-Sports football date bulk. |
| `--league ID_OR_SLUG` | — | API-Sports numeric league ID or aggregator's provider league key. Mandatory for The Odds API. |
| `--season YYYY` | — | Required with API-Sports `--league`. |
| `--match ID` | — | API-Sports fixture ID (football) / game ID (other supported sports). |
| `--start-page N` | `1` | API-Sports football pagination resume page. |
| `--event-id ID` | — | The Odds API specific event for extra markets; also used for `quotes` and `link` for **any** provider. |
| `--all-markets` | off | The Odds API + `--event-id`: discover and fetch all available event markets; costs more credits. |
| `--event-ids CSV` | — | Odds-API.io comma-separated event IDs; skips discovery. |
| `--markets CSV` | The Odds API: `h2h,spreads,totals`; others: no filter | Select markets for The Odds API / Odds-API.io. API-Sports collector always requests all. |
| `--regions CSV` | `eu` | The Odds API bookie region(s), e.g. `eu`, `us`, `eu,us`; influences credits. |
| `--bookmakers CSV` | — | Required Odds-API.io bookmaker names, e.g. `Bet365,Unibet`. |
| `--max-requests N` | `100` | Max **HTTP calls in one execution** (not necessarily max provider credits). Must be at least 1. |
| `--delay SECONDS` | `7` | Delay between calls in one run; may be 0 but provider rate limits still apply. |
| `--timeout SECONDS` | `30` | Per-HTTP-call timeout. |
| `--limit N` | `30` | Max output records for `list` / `quotes`; increase to see more. |
| `--canonical-match-id ID` | — | Internal canonical match ID; used only with `link`. |
| `--dry-run` | off | Plan without network, keys or DB changes; relevant to `collect`. |

**Validation:** `collect` needs `--provider` and a sport (or an inferable The Odds API league); `quotes` requires `--provider`, `--sport`, `--event-id`; `link` requires those three plus `--canonical-match-id`. The `--max-requests` budget is a guard against accidental API usage, not a daily scheduler; calls from other scripts still count toward provider quotas.

## SQLite schema (odds only)

| Table | Stored facts | Important detail |
|---|---|---|
| `odds_events` | `provider`, `sport`, `external_id`, optional `match_id`, league, participants, kickoff, `last_seen_at` | Primary key is the provider's event ID **within its own provider/sport**. |
| `odds_snapshots` | Raw JSON (`raw_event`), `fetched_at`, provider event identity | Append-only; new collection adds a new row even when price is unchanged. |
| `odds_quotes` | `snapshot_id`, bookmaker/market/outcome names and IDs, `line`, decimal `price`, `source_updated_at` | Only recognized shapes become rows; all extra fields remain accessible in the raw snapshot. |

The raw snapshot is the audit trail. `source_updated_at` is the provider's own update field when present, while `fetched_at` is when **we** received the response. Different sports and bookmakers have different market coverage. A missing quote means **unknown/not returned**, not proof that a market or player is unavailable.

## Provider docs

- [API-Football odds](https://www.api-football.com/documentation-v3)
- [The Odds API v4 guide](https://the-odds-api.com/liveapi/guides/v4/)
- [Odds-API.io markets](https://odds-api.io/markets)
- [Odds-API.io bulk odds](https://odds-api.io/blog/compare-odds-multiple-bookmakers-api)
