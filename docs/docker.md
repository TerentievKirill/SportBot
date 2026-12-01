# SportBot in Docker (Windows PowerShell)

SportBot has two Compose services: **`sportbot`** is a one-shot CLI collector, and **`bot`** is the Telegram demonstration interface (continuous long polling). No ports are exposed. Full bot setup: [Telegram demo](telegram.md).

## First run

Requirements: Docker Desktop with Docker Compose v2 (Linux containers enabled). Run these from the root of the SportBot repository:

```powershell
# Do this only once, if your personal .env does not exist yet:
Copy-Item .env.example .env

# Paste your private provider keys into .env (not into .env.example).
New-Item -ItemType Directory -Force data, outputs | Out-Null
docker compose build
docker compose run --rm sportbot python scripts/catalog.py stats
```

## Throw away the experimental database and rebuild (VPS)

The old catalog containing unrelated leagues/duplicate clubs is deliberately **not** reused. Run from `/opt/SportBot` after pulling the updated code:

```bash
git pull --ff-only origin main
docker compose stop bot
docker compose build
docker compose run --rm sportbot python scripts/reset_database.py --yes --discard
docker compose run --rm sportbot python scripts/fill_database.py --days 14 --news-days 14 --news-pages 300
docker compose up -d bot
```

`--discard` removes **only** `data/sportbot.sqlite3` and its SQLite `-wal`/`-shm` files, **without a backup**. The bot must be stopped first. `.env` credentials and other files remain untouched. This is an explicit one-time clean restart, not a routine maintenance command.

The new import checks `config/target_competitions.json` **before** inserting any teams, players or matches. Generic league names require a verified country or provider league ID. Men's football/hockey excludes women and youth; tennis is singles-only; volleyball and basketball distinguish men's/women's tournaments. Two providers' IDs are linked only when the same competition, both opponents and kickoff align uniquely. Unsupported or ambiguous entries remain outside the canonical catalog, so some desired matches can be absent until the provider's league identity is confirmed.

The collection takes time: SportsAPI.app throttles requests, and each provider has its own daily allowance. API failures and missing subscription access will leave gaps rather than create invented matches. News is collected independently; its links are not validated sporting facts.

The base image is Python 3.12; `groq==1.7.0` is installed for AI-news experiments and `tzdata` provides local timezones. All other collectors use Python's standard library. **No secret keys or local SQLite files are baked into the image.** Compose reads `.env` at runtime and supplies these variables to the container:

| Env variable | Provider |
|---|---|
| `API_SPORTS_KEY` | API-Sports |
| `SPORTAPI_KEY` | SportAPI.ai |
| `SPORTSAPI_APP_KEY` | SportsAPI.app |
| `GROQ_API_KEY` | GroqCloud (not Grok) |
| `THE_ODDS_API_KEY` | The Odds API |
| `ODDS_API_IO_KEY` | Odds-API.io (optional; leave empty to disable) |
| `TELEGRAM_BOT_TOKEN` | Telegram @BotFather token |
| `TELEGRAM_ALLOWED_USER_IDS` | Comma-separated user IDs authorized for the paid API buttons |

Only the key(s) for the command being run need real values. See [complete CLI reference](cli-reference.md) and [bookmaker-odds options](odds.md).

## Common commands

```powershell
# Read-only checks: no external API consumption.
docker compose run --rm sportbot python scripts/catalog.py stats
docker compose run --rm sportbot python scripts/match_card.py search --team Chelsea --sport football
docker compose run --rm sportbot python scripts/news_collector.py search --team Arsenal --days 14

# Preview collection without spending API calls.
docker compose run --rm sportbot python scripts/fill_database.py --dry-run
docker compose run --rm sportbot python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --dry-run

# Real collection: includes SportAPI.ai, SportsAPI.app, API-Sports and publisher news.
docker compose run --rm sportbot python scripts/fill_database.py --max-requests 90 --reserve-requests 5
docker compose run --rm sportbot python scripts/collect_odds.py --provider api-sports --sport football --date 2026-12-01 --max-requests 5

# Inspect stored odds; collection is not required a second time.
docker compose run --rm sportbot python scripts/collect_odds.py list --sport football

# Tests in the same environment as the collectors.
docker compose run --rm sportbot python -m unittest discover -s tests -q

# Telegram demo (requires token/allowlist; see docs/telegram.md).
docker compose run --rm sportbot python scripts/telegram_bot.py --check
docker compose up -d bot
docker compose logs -f bot
# To stop without touching database or downloaded files:
docker compose stop bot
```

For other sports, provider IDs, bookmarks and Groq models, replace only the portion after `sportbot python` using the commands in the other documentation. The `bot` service uses on-demand requests only, when an authorized user taps news/odds. No automatic collection is scheduled by this setup.

## Where are the data?

| On the Windows machine | Inside container | Contents |
|---|---|---|
| `./data` | `/app/data` | Canonical SQLite DB (`sportbot.sqlite3`), SQLite WAL/SHM, database backups. |
| `./outputs` | `/app/outputs` | News exports, reports, match cards, model results. |

These folders use **bind mounts**. `docker compose run --rm` removes the temporary container, **not** your DB or saved reports. Restarting/rebuilding the image preserves both directories. The container does not mount the repository source for editing: source code changes require `docker compose build` again.

If you also run scripts directly with Windows Python, never have both a Windows collector and a container collector **writing to the same SQLite DB simultaneously**. Keep one writer at a time, and back up the database before large or destructive maintenance.

### Troubleshooting

- **`env file ... not found`**: copy `.env.example` to `.env` in the repository root. The filled file is deliberately ignored by Git.
- **`Missing ... KEY`**: fill the corresponding variable in `.env`; service keys are different and aren't interchangeable.
- **`Permission denied` when writing `data` or `outputs`**: on Linux hosts, ensure the bind-mounted directories are writable by container UID/GID `10001:10001`. Docker Desktop on Windows typically handles bind-mounted directory permissions automatically.
- **`no such table` or empty catalog**: an empty database is expected on the first run; run the required schedule/news sync once. A database on the host and one in a container should not be different if the bind mount is active.
- **`API 403/429` or plan error**: this is a provider subscription/rate-limit issue, not a Docker problem. Consult the provider's quota response before retrying.
- **Changed code doesn't appear**: run `docker compose build` after pulling changes from Git.
- **Want automatic daily collection later?** Add a scheduler in a separate phase with an explicit request budget. The current `bot` service handles user requests only, while scheduled sports/news sync remains manual.

The container runs under a dedicated unprivileged `sportbot` user (UID 10001); the image contains no code or credential mount from your home directory.
