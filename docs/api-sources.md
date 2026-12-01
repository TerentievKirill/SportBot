# Sports data API research

Updated 2026-11-30. Provider coverage, accuracy and free quotas must be checked against real responses for the required competitions.

| Provider | Sports | Candidate data | Trial / entry price | Main question | Status |
|---|---|---|---|---|---|
| [API-Sports](https://api-sports.io/) | Football, hockey, basketball, volleyball | Fixtures, results, standings; detailed statistics vary by sport/league | Free: 100 requests/day **per API**; Pro: football $19/mo, other three $15/mo each | Which requested leagues have lineups, player-level stats and historical fixtures? | **Probe first**; developer account for research → customer's own account before production |
| [SportAPI.ai](https://sportapi.ai/docs) | Football, basketball, hockey | Calendars beyond API-Sports free three-day window; results and statistics | Free key: reported 1,000 requests/day, 7,000/month | Real coverage and date horizon for client's leagues; reconcile IDs with API-Sports | **Integration added**; developer key for research → customer key before release |
| [SportsAPI.app](https://sportsapi.app/) | Football, hockey, basketball, volleyball, tennis | Search teams/players, upcoming events per team, single-date fixtures | Free quota: confirm in account and response headers | Fill 14-day gaps only for known participants; verify identity by matching actual matches | **New on-demand importer** (`SPORTSAPI_APP_KEY`); separate from SportAPI.ai |
| [SportsEvents24](https://sportsevents24.com/api) | Football, hockey, basketball, volleyball | Fixtures up to 30 days, tournament catalog | **Observed via `/account`: 500 rows/month/IP**, 100 requests/day/IP; monthly remaining 0 on 2026-11-30 | Country/sport scoped pages; no team IDs; real quota differs from public advertising | **Paused by default**; enable only after quota is available |
| [API-Tennis](https://api-tennis.com/) | Tennis (ATP/WTA, doubles) | Fixtures, players, H2H, rankings, odds | Trial and prices require current confirmation | Can we join singles/doubles participation reliably by player ID? | Alternative source, not yet integrated |
| [The Odds API](https://the-odds-api.com/) | Multiple sports | Bulk current-round odds for h2h/spreads/totals; extra markets per event, paid history | Free: 500 credits/mo; paid from $30/mo | Exact requested competitions, period markets and bookmaker coverage? | **Collector added**; actual prices untested without key |
| [Odds-API.io](https://odds-api.io/) | All five requested sports | Up to 10 events per odds request, full bookmaker line when available | Paid Solo from €59/mo (2 bookmakers) | Is paid coverage worth it for target leagues? | **Collector added**; requires paid key |
| [Sportmonks](https://www.sportmonks.com/football-api/) | Football | Fixtures, xG, lineups, injuries, statistics, odds | Published plans from €29/mo | Is its football depth materially better than API-Sports for our leagues? | Compare |
| [Sportradar](https://developer.sportradar.com/) | Multiple sports, including tennis/hockey | Deep professional data feeds | Trials; production licensing varies | What is available in a trial and at what production price? | Optional |
| [Opta / Stats Perform](https://www.statsperform.com/products/opta-data-feeds/) | Multiple sports | Detailed professional event/player data | Custom sales quote | Practical for a small personal project? | Reference / unlikely MVP |
| [Flashscore](https://www.flashscore.com/) | All five | Useful manual comparison of scores, standings, match statistics | Consumer website, not a licensed developer feed | Which data fields are actually needed? | **Manual benchmark only** |

Flashscore/Livesport terms restrict automated scraping and aggregation without permission. Do not build an automated extractor against the consumer site.

## API account ownership

- **Research / development:** use Kirill's own API-Sports account and free quota for experiments.
- **Before production release:** the customer registers their own API-Sports account, selects and pays for any required plan, and supplies the production key through a secure channel.
- Do not reuse the developer's API key for the released bot. Never commit API keys to this public repository.
- Apply the same ownership rule to other paid API/AI providers selected later.

## Data quality checklist

For each sampled league and match, record:

- competition and season; event/team/player IDs;
- schedule and timezone; last 4 matches; H2H; standings;
- match stats, player stats, lineups, absences;
- odds market, bookmaker, update timestamp, history availability;
- missing fields, update delay, pricing/quota and source URL.

Do not equate “league listed” with “full statistics available.” Report unavailable data explicitly rather than treating missing injuries/lineups as none.

## Bookmaker odds bulk experiments

`scripts/collect_odds.py` saves an **append-only history** in `odds_events`, `odds_snapshots` (complete raw JSON), and `odds_quotes` (searchable prices). It creates these tables in the existing database without deleting sports/news data. Missing/unrecognized market shapes remain in `raw_event`; provider odds IDs are only linked to canonical matches when already known or when manually verified.

Try a dry run without spending credits:

```powershell
python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --dry-run
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --dry-run
python scripts/collect_odds.py --provider odds-api-io --sport football --league england-premier-league --bookmakers Bet365,Unibet --dry-run
```

For real collection, remove `--dry-run` after configuring the matching key in `.env`. Then inspect `python scripts/collect_odds.py list --sport football`. To view the latest snapshot's individual prices:

```powershell
python scripts/collect_odds.py quotes --provider api-sports --sport football --event-id 1649502 --limit 1000
python scripts/collect_odds.py --provider the-odds-api --league soccer_epl --event-id REPLACE_WITH_EVENT_ID --all-markets
```

- **API-Sports:** football `GET /odds?date=YYYY-MM-DD&page=N` retrieves up to 10 fixtures per page; pagination is automatic. The remaining integrated sports (hockey/basketball/volleyball) support `--league <provider league ID> --season <provider season>`, or any supported sport via `--match <ID>`. There is no API-Sports tennis key here. Do not pass `--markets` to receive all offered bets. Football pre-match prices refresh approximately every 3 hours; other sports less frequently.
- **The Odds API:** one `--league soccer_epl` call gets *all currently priced matches* in that competition for the featured `h2h,spreads,totals` markets. Other types need a separate `--event-id <provider ID>`; add `--all-markets` to discover all currently offered markets and request them, but **each market/region consumes additional credits**. No free all-sports/all-markets bulk dump exists.
- **Odds-API.io:** `GET /v3/events` discovers upcoming fixtures, followed by `/v3/odds/multi` in batches of **up to 10 events per request**. `--bookmakers` is required and must be chosen from those allowed by the account. Omitting `--markets` asks for the full available line. `--event-ids 123,456` skips discovery. API key needed for odds; current price starts at €59/mo.
- `--max-requests` controls HTTP requests in this run, **not the credit cost** billed by The Odds API. `--delay` spaces them out. The list can contain unlinked odds events; verify the team names and kickoff before manually linking `python scripts/collect_odds.py link --provider ... --sport football --event-id ... --canonical-match-id ...`.
- If football API-Sports runs out of the local request budget during pagination, the console prints `--start-page N` to continue from the next page. Odds-API.io prints the remaining IDs to pass to `--event-ids`; this avoids re-requesting completed batches.

Primary documentation: [API-Football odds](https://www.api-football.com/documentation-v3), [The Odds API v4](https://the-odds-api.com/liveapi/guides/v4/), [Odds-API.io markets](https://odds-api.io/markets), [Odds-API.io bulk](https://odds-api.io/blog/compare-odds-multiple-bookmakers-api).

## First experiments

1. Run `python scripts/discover_leagues.py --sport all` to get one `/leagues` catalog per sport. Results are cached locally: repeating the command spends **zero** API calls unless `--refresh` is used. Review candidates manually; these are not confirmed league IDs.
2. Run the four-sport API-Sports fixture probe in `scripts/probe_api_sports.py` with a test API key and a chosen match date.
3. Pick one event from each response; inspect its statistics and lineup endpoints according to each sport's API docs.
4. Compare five sample reports manually against Flashscore.
5. Separately probe tennis and odds once test keys are issued.
6. Save a small **sanitized** coverage table here; keep raw responses and API credentials out of git.

### Sources

- [API-Sports](https://api-sports.io/)
- [API-Tennis](https://api-tennis.com/)
- [The Odds API](https://the-odds-api.com/)
- [Sportmonks plans](https://www.sportmonks.com/football-api/plans-pricing/)
- [Sportradar Marketplace](https://marketplace.sportradar.com/products/categories/sports-api?domain=media-tech)
- [Stats Perform pricing FAQ](https://www.statsperform.com/faqs/stats-perform-faqs-pricing-licensing/)
- [Livesport terms](https://www.livesport.eu/terms-of-use/en)

## Canonical database, IDs and schedules

The live database schema is `docs/data_model_v2.md`. The older `scripts/reconcile_ids.py`
describes an **obsolete schema** and should not be used on the current clean database.

- `scripts/sync_data.py --provider sportapi` imports football, hockey and basketball calendars with `SPORTAPI_KEY` from `.env`.
- `scripts/sync_data.py --provider api-sports` imports eligible API-Sports fixtures with `API_SPORTS_KEY`.
- `scripts/collect_sportsevents24.py` imports SportsEvents24 data with provider IDs isolated; **default `sync_all.py` now skips this source** because the real free record quota is exhausted.
- `scripts/collect_sportsapi_app.py` uses a **different provider**, SportsAPI.app, with `SPORTSAPI_APP_KEY` in the private `.env` file.
- All provider IDs are in separate `*_external_ids` tables; canonical records use our own IDs (`teams`, `players`, `competitions`, `canonical_matches`). Raw API evidence is cached in `provider_payloads`.
- SportsAPI.app only requests upcoming matches for **known teams/tennis players missing a fixture in the next 14 days**. It does not scan every team every day. The candidate list is limited to 10 entities per run and 20 HTTP calls by default; checks are cached for 12 hours.
- An exact search result is **not** enough to merge teams: a unique existing match with the same sport, same named participants in the same order, and kickoff within 15 minutes is required. When confirmed, IDs for match, teams/players and identically named competition are attached to the original canonical entities. Otherwise the new record stays separate, marked as a candidate for review.
- Tennis players have canonical IDs in `players`, not `teams`. A small one-day seed can discover initial tennis entrants; it does **not** guarantee ATP/WTA singles-only filtering or complete competition coverage.

### Full 14-day schedule and news sweep

To fill the database broadly instead of asking each team separately, use the compact SportsAPI.app endpoint `GET /v2/fixtures/summary`. One page includes up to **50 leagues** and enough fields for our schedule catalog. Pagination can require several pages per sport/date; one page is **not** necessarily a complete calendar. The collector fetches page 0 for every sport/date first, then uses remaining quota for subsequent pages. Results, including page-level `complete` flags, are exported to `outputs/sportsapi_backfill_report.json`.

```powershell
python scripts/fill_database.py --dry-run
python scripts/fill_database.py --max-requests 90 --reserve-requests 5
```

This sequence does **not** reset or delete database data. It:

1. Uses at most 90 SportsAPI.app calls to cover 14 days across football, hockey, basketball, volleyball and tennis, leaving at least 5 requests if the remaining quota header permits. API requests are spaced seven seconds apart.
2. Collects configured publisher RSS feeds and downloads up to 500 pending article pages from the last 14 days (separate HTTP requests, not counted in the sports API quota). Blocked publishers remain explicitly unavailable.
3. Writes `outputs/coverage_report.json` and ten reproducible random fixtures (up to two per sport) to `outputs/schedule_samples.json` for independent comparison.
4. Prints canonical database statistics.

Repeat runs reuse cached API responses; when cache expires, fresh calls may be consumed. For the current 95-request allowance, avoid running separate `gaps`/`seed` calls before the bulk sweep. The run can take over ten minutes; it streams progress for each sport/day and each publisher article. Incomplete day/sport combinations remain marked **partial**, not falsely reported as fully covered.

Start with dry-run (no external calls), then a small live run:

```powershell
python scripts/collect_sportsapi_app.py gaps --days 14 --dry-run --max-teams 5
python scripts/collect_sportsapi_app.py --max-requests 6 gaps --days 14 --max-teams 3
python scripts/catalog.py mappings --provider sportsapi_app
python scripts/catalog.py teams --name Chelsea
```

For one known canonical team ID:

```powershell
python scripts/collect_sportsapi_app.py --max-requests 4 gaps --team-id 358 --days 14
```

When the catalog has no tennis players, optionally bootstrap a **small** date page:

```powershell
python scripts/collect_sportsapi_app.py --max-requests 1 seed --sport tennis --date 2026-12-05 --max-pages 1
```

The new source has not yet been tested with the user's live key in this environment. Verify real response shape, permissions, limits and team coverage on the first small run. After release, API accounts and keys should belong to the customer; no production key in Git.

