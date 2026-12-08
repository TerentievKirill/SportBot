# SportBot — virtual betting Telegram / Docker

This directory contains the persistent virtual bankroll, bet ledger, Telegram
notifications and a dedicated Docker image for the experiment.

## Current status

The Telegram bot and SQLite ledger are implemented independently of the
existing bookmaker collector. The autonomous scheduler/worker is **not yet
wired in**: the existing `experiments/bookmakers/periodic.py` performs one
collection pass and exits; it is not a 25-minute-per-match scheduler.

The live bookmaker sources are disabled by default. The repository's
`experiments/bookmakers/reports/periodic-assessment.md` records that automated
access/reuse permission was not confirmed for Olimpbet, 1xBet or Winline.
Do not enable live collection until that is resolved and a live run is checked.

## Configure Telegram

From the repository root:

```bash
cp .env.example .env
# Set TELEGRAM_BOT_TOKEN. Start once, send /start to the bot,
# add the returned numeric Telegram ID to TELEGRAM_ALLOWED_USER_IDS.
docker compose -f experiments/virtual_betting/compose.yaml up -d --build
docker compose -f experiments/virtual_betting/compose.yaml logs -f
```

The bot supports `/start`, `/help` and `/balance`. The database is stored
at `data/virtual_betting.sqlite3` on the host and survives container rebuilds.

## Ledger rules

The starting balance is 100,000 KZT. Amounts are integer tenge. A stake is
reserved when the bet is created. On a win, the account receives stake × odds;
on a loss, no payout is credited. Thus the balance reflects currently
available funds while a bet is pending. A unique match key prevents duplicate
bets. Bet creation and settlement are transactional and safe to retry.

The worker should call `storage.create_bet()`, `storage.record_skip()`,
`storage.settle_bet()` and `telegram.notify_bet()` /
`telegram.notify_settlement()` after the corresponding database transaction.
