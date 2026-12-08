# SportBot — seven-day virtual betting experiment

A separate Docker worker uses its own SQLite ledger and its own seven-day football schedule. It does not read the main SportBot database.

## What it does

- Loads today's and tomorrow's football fixtures from API-Sports into `data/virtual_betting.sqlite3`; refreshes the rolling two-day schedule once per UTC day. This stays inside the API-Sports Free plan's available date window. If a refresh fails, it waits four hours before retrying.
- At T-25, the worker makes one collection pass over the configured football league pages, then accepts only fresh quotes matching the exact fixture and kickoff. No bookmaker retry or recurring scan. The 60-second worker sleep only checks the local schedule; it does not contact bookmakers or sports APIs.
- Uses fresh, time-matched 1X2 quotes from whichever bookmakers returned them. One bookmaker is enough for a match; if two or three return valid quotes, all available sources are included. A quote must come from the current collection cycle, not an old saved observation.
- Removes each available bookmaker's 1X2 margin, averages the normalized probabilities across the sources that worked for that match, and chooses P1 or P2 with the higher probability.
- If the collection attempt returns no complete fresh 1X2 market for a match, that match is skipped immediately.
- Chooses the best available price for that selection.
- Uses the deliberately simple stake ladder: below 50% = skip; 50–55% = 500 ₸; 55–60% = 1,000 ₸; 60–65% = 1,200 ₸; above 65% = +200 ₸ for every next five percentage points.
- Makes the first result request at kickoff +4 hours. If the fixture is not final, the next request is scheduled four hours later.
- Treats a draw as a loss for a P1/P2 selection.
- Stops after seven days and writes `outputs/virtual-betting/virtual-bets.csv` and `report.json`.

The database stores the schedule, next result-check time, ledger, balance history and Telegram polling offset. Restarting either container does not reset the experiment or its virtual balance.

## Configure

Set these values in the repository-root `.env`:

- `API_SPORTS_KEY` — used for the daily two-day schedule refresh and result checks.
- `TELEGRAM_BOT_TOKEN` — token from BotFather. The bot is open: anyone who finds it can use `/balance`. Sending `/start` subscribes that chat to bet and result notifications. No user-ID allowlist or restart is required.

The existing collector source configuration is in `experiments/bookmakers/sources.toml`. It is enabled for the three public prematch pages. The collector records access restrictions and stops rather than trying to bypass them. Confirm that your intended collection and reuse are permitted by each provider before starting.

## Start

From the repository root, prepare persistent directories for the non-root container user:

```bash
mkdir -p data/virtual-betting data/bookmakers outputs/virtual-betting outputs/bookmakers
sudo chown -R 10001:10001 data/virtual-betting data/bookmakers outputs/virtual-betting outputs/bookmakers
```

Then:

1. Build and start the Telegram bot:
   ```bash
   docker compose -f experiments/virtual_betting/compose.yaml up -d --build virtual-betting-bot
   ```
2. Start the autonomous experiment:
   ```bash
   docker compose -f experiments/virtual_betting/compose.yaml up -d virtual-betting-worker
   ```

Useful commands:

```bash
docker compose -f experiments/virtual_betting/compose.yaml logs -f virtual-betting-worker
docker compose -f experiments/virtual_betting/compose.yaml logs -f virtual-betting-bot
docker compose -f experiments/virtual_betting/compose.yaml stop
```

The main SportBot container may remain stopped. The experiment uses its own database and persistent bookmaker data volume.
