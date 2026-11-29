# Sports data API research

Initial shortlist (2026-11-29). This is **not** a verified coverage matrix: we still need to test responses for the exact leagues, seasons and markets.

| Provider | Sports | Candidate data | Trial / entry price | Main question | Status |
|---|---|---|---|---|---|
| [API-Sports](https://api-sports.io/) | Football, hockey, basketball, volleyball | Fixtures, results, standings; detailed statistics vary by sport/league | Free: 100 requests/day **per API**; Pro: football $19/mo, other three $15/mo each | Which requested leagues have lineups, player-level stats and historical fixtures? | **Probe first**; developer account for research → customer's own account before production |
| [SportAPI.ai](https://sportapi.ai/docs) | Football, basketball, hockey | Calendars beyond API-Sports free three-day window; results and statistics | Free key: 1,000 requests/day, 7,000/month from Dec 2026 | Real coverage and date horizon for client's leagues; reconcile IDs with API-Sports | **Integration added**; developer key for research → customer key before release |\n| [SportsEvents24](https://sportsevents24.com/api) | Football, hockey, basketball, volleyball | Future fixtures up to 30 days, tournament catalog | Free beta: 100 requests/day/IP and 5,000 returned records/month/IP | Country/sport scoped pages; team IDs absent; UTC time confidence varies | **Importer added**; evaluate coverage and record quota |\n| [API-Tennis](https://api-tennis.com/) | Tennis (ATP/WTA, doubles) | Fixtures, players, H2H, rankings, odds | 14-day trial; Starter $40/mo | Can we join singles/doubles participation reliably by player ID? | To probe |
| [The Odds API](https://the-odds-api.com/) | Multiple sports | Pre-match odds, bookmakers, markets, historical snapshots (paid) | Free: 500 credits/mo; paid from $30/mo | Exact requested competitions, period markets and bookmaker coverage? | To probe |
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

## First experiments

1. Run `python scripts/discover_leagues.py --sport all` to get one `/leagues` catalog per sport. Results are cached locally: repeating the command spends **zero** API calls unless `--refresh` is used. Review candidates manually; these are not confirmed league IDs.\n2. Run the four-sport API-Sports fixture probe in `scripts/probe_api_sports.py` with a test API key and a chosen match date.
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

## Multi-provider fixture and ID registry

- `scripts/collect_sportapi.py` downloads future football/basketball/hockey calendars using `SPORTAPI_KEY` from `.env`.
- `scripts/collect_sportsevents24.py` downloads selected country/sport or tournament calendars without a key; it respects pagination and local cache.
- Both sources store their own event IDs in `external_matches`, **never** in the API-Sports `matches` table.
- `scripts/reconcile_ids.py sync` builds `id_registry` for match, team and league source IDs. The `canonical_id` starts provider-specific.
- `scripts/reconcile_ids.py suggest --sport football` creates pending match candidates by teams/time; no automatic merging.
- `scripts/reconcile_ids.py link ...` requires explicit confirmation before two source IDs share a canonical ID.
- `scripts/reconcile_ids.py export` writes `outputs/id_mapping.csv` locally (ignored by git).
- SportsEvents24's public event response has tournament IDs and match IDs, **but no team IDs**. Do not fabricate such IDs.

