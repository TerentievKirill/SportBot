# SportBot — seven-day virtual betting experiment

A separate Docker worker uses its own SQLite ledger and its own seven-day football schedule. It does not read the main SportBot database.

## What it does

- Loads the next seven days of football fixtures once from API-Sports into `data/virtual_betting.sqlite3`.
- About 25 minutes before kickoff, runs the existing Olimpbet, 1xBet and Winline collectors for the configured football league pages.
- Uses only fresh, time-matched 1X2 quotes present for all three bookmakers.
- Removes each bookmaker's 1X2 margin, averages the three normalized probability sets, and chooses P1 or P2 with the higher probability.
- Chooses the best available price for that selection.
- Uses the deliberately simple stake ladder: 50–55% = 500 ₸, then +500 ₸ per five percentage points, capped at 4,000 ₸. Below 50% is a skip.
- Schedules the first result check for kickoff +4 hours. If the fixture is not final, the next check is scheduled four hours later.
- Treats a draw as a loss for a P1/P2 selection.
- Stops after seven days and writes `outputs/virtual-betting/virtual-bets.csv` and `report.json`.

The database stores the schedule, next result-check time, ledger, balance history and Telegram polling offset. Restarting either container does not reset the experiment or its virtual balance.

## Configure

Set these values in the repository-root `.env`:

- `API_SPORTS_KEY` — used for the one-time weekly schedule import and result checks.
- `TELEGRAM_BOT_TOKEN` — token from BotFather.
- `TELEGRAM_ALLOWED_USER_IDS` — your numeric Telegram user ID.

The existing collector source configuration is in `experiments/bookmakers/sources.toml`. It is enabled for the three public prematch pages. The collector records access restrictions and stops rather than trying to bypass them. Confirm that your intended collection and reuse are permitted by each provider before starting.

## Start

From the repository root, prepare persistent directories for the non-root container user:

```bash
mkdir -p data/virtual-betting data/bookmakers outputs/virtual-betting outputs/bookmakers
sudo chown -R 10001:10001 data/virtual-betting data/bookmakers outputs/virtual-betting outputs/bookmakers
```

Then:

1. Build and start only the Telegram bot:
   ```bash
   docker compose -f experiments/virtual_betting/compose.yaml up -d --build virtual-betting-bot
   ```
2. Send `/start` to the bot, copy the numeric ID into `.env` as `TELEGRAM_ALLOWED_USER_IDS`, then restart the bot:
   ```bash
   docker compose -f experiments/virtual_betting/compose.yaml up -d --force-recreate virtual-betting-bot
   ```
3. Start the autonomous experiment:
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

## Local tests

From the repository root:

```bash
PYTHONPATH=experiments/virtual_betting:experiments/bookmakers python -m unittest discover -s experiments/virtual_betting/tests -v
```

A successful unit-test run does not replace a live smoke test of the three bookmaker sources and API-Sports key. Do not treat the experiment as ready until that live smoke test confirms fresh 1X2 observations for one upcoming match.
