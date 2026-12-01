# Telegram demo: four sports, teams, news and odds

Prototype interface (as of 2026-12-01) built on the existing canonical SQLite catalog. This is a **personal demonstration** rather than the final sports prediction engine: no automatic parlay creation, sportsbook transactions or accuracy guarantees.

## What the user sees

1. `/start` → four buttons: ⚽ Football / 🏒 Hockey / 🏀 Basketball / 🏐 Volleyball. Tennis is **not** in this prototype (it searches players rather than teams).
2. Tap sport → type the team's name as it appears in the canonical DB. Case-insensitive literal substring search; **no translation, no Cyrillic aliases, no spelling correction**. For example, `Chelsea`, not `челси` unless such a team actually exists in the database.
3. Tap a team from the returned candidates → its next games within 45 days. These are **stored schedule records**, not a new schedule API call; absence means our sources may be incomplete.
4. Tap a match → readable card (teams, competition, time, source, status) and **Load odds** button.
5. Tap **Get news (Groq)** on the team → one **new Groq API request** to screen the archived article titles from the last 14 days. The model also proposes concise **Russian headlines** and marks multiple articles about the same specific event. Telegram displays up to 8 grouped events, each with links to **all** its original publisher articles; source headlines are kept unchanged in the archive. Each tap re-runs screening (`--force`) and stores decisions, translations and event groups in `news_ai_screenings`.
6. Tap **Load odds** on the match → a **fresh odds API request**, if we have an official API-Sports match ID, or a supported The Odds API league mapping. All returned markets are archived in SQLite. The UI shows **every stored outcome** in long, consecutive messages (split only to fit Telegram's message-length limit). No pagination buttons; a new refresh requires an explicit button click.

No action silently translates **team names**, invents injuries, equates provider IDs, or guarantees complete markets. Russian **news headline wording** and article grouping are AI-generated **from English titles only**; translations are not independent fact checks. Odds are bookmaker prices, not calculated win probabilities or betting volumes.

## Create and secure the Telegram bot

1. In Telegram, ask [@BotFather](https://t.me/BotFather) for `/newbot`; copy the resulting token **privately**.
2. Copy `.env.example` to `.env` if you have not already done so. Fill `TELEGRAM_BOT_TOKEN` in your **local** `.env`.
3. Start the bot and send it `/start`. With an empty allowlist, it will reply with **your numeric Telegram user ID** and refuse paid API requests.
4. Add your ID to `TELEGRAM_ALLOWED_USER_IDS` in `.env`, e.g. `TELEGRAM_ALLOWED_USER_IDS=123456789`. For the customer, add their numeric ID after a comma. Restart the bot.

This access restriction is deliberate: without it, any stranger who finds the public bot username could consume Groq and bookmaker API quotas. Never commit `.env`, the Telegram token, or other provider keys to the public repository.

For the two on-demand actions, configure `GROQ_API_KEY` and/or `API_SPORTS_KEY`, `THE_ODDS_API_KEY` using your existing keys. **Groq** and **Grok** are different services; this implementation uses Groq.

## Run on Windows with Docker

From the repository root in PowerShell:

```powershell
git pull
docker compose build

# Checks local SQLite and environment presence; no Telegram, Groq or odds API calls.
docker compose run --rm sportbot python scripts/telegram_bot.py --check

# Start the persistent bot.
docker compose up -d bot
docker compose logs -f bot

# After setting TELEGRAM_ALLOWED_USER_IDS in .env:
docker compose up -d --force-recreate bot

# Stop it without touching data or outputs.
docker compose stop bot
```

Alternatively, install Python requirements with `python -m pip install -r requirements.txt`, then run `python scripts/telegram_bot.py` on the host. Do **not** run the container bot and a local bot process concurrently with the **same token**: Telegram long polling allows only one active consumer.

All SQLite data stays in `data/sportbot.sqlite3` on the host, and reports/AI files in `outputs/`. The bot does **not** perform an expensive initial sync when started. Populate data separately if needed:

```powershell
docker compose run --rm sportbot python scripts/fill_database.py --max-requests 30 --reserve-requests 5
docker compose run --rm sportbot python scripts/news_collector.py sync --days 14 --max-pages 50
```

The second command is optional if `fill_database.py` has just populated your RSS archive. Check your API quotas before either command.

## What happens on each button

| Button | External calls | Saved data | Limitations |
|---|---|---|---|
| Sport selection, team search, upcoming matches, match detail | **None** | Last selected sport and team per user (`bot_sessions`) | Only what we have already imported. |
| **Get news (Groq)** | New request to one selected Groq model; article titles sent, not bodies | `news_ai_screenings` (decisions, `title_ru`, `event_id`), model report in `outputs/news_ai` | AI groups articles into events based only on titles; needs populated news archive, `GROQ_API_KEY` and quota. Existing DB tables are migrated without clearing data. |
| **Load odds** | If verified provider ID exists: one `/odds` request to API-Sports. Otherwise, for mapped league only: one The Odds API featured-markets request | Raw `odds_snapshots`, normalized `odds_quotes`, and verified event-to-match link | API-Sports free plans may reject odds. The Odds API costs credits and the fallback covers only known league names. |
| Previously sent odds-page buttons ◀️/▶️ | **None** | Nothing new | Old buttons remain valid and now show the entire stored snapshot without a new provider request. |

Currently the fallback map includes `Premier League` (football), `NHL` (hockey), `NBA` (basketball). For other competitions, the odds button is honest when a provider match ID is not available; extending reliable ID matching is a later task. This prevents incorrect odds from being attached to similarly named teams.

## CLI options and troubleshooting

```powershell
python scripts/telegram_bot.py --help
python scripts/telegram_bot.py --db data/sportbot.sqlite3 --check
python scripts/telegram_bot.py --news-model openai/gpt-oss-120b --news-days 14 --timezone Asia/Almaty
```

| Flag | Default | Description |
|---|---|---|
| `--db PATH` | `data/sportbot.sqlite3` | SQLite containing teams, matches, news and odds; creates bot-only state tables if missing. |
| `--poll-timeout N` | `25` | Telegram long-poll duration in seconds (1–50). |
| `--news-days N` | `14` | News lookback in days (1–90). |
| `--news-model NAME` | `openai/gpt-oss-20b` | `openai/gpt-oss-20b` or `openai/gpt-oss-120b`; **one model per press**. |
| `--timezone NAME` | `Asia/Almaty` | Display kickoff in this IANA timezone; falls back to UTC if unavailable. |
| `--check` | off | Verify DB and presence of token/allowed-user config, **no network calls**. May create missing bot state tables. |

**Common problems:**

- `/start` only displays your numeric ID: add it to `TELEGRAM_ALLOWED_USER_IDS` and restart.
- No team found: use the exact spelling from `python scripts/catalog.py teams --name ...`. No transliteration is implemented.
- No games: check the imported calendar and 45-day horizon; missing data is not a claim that the team has no games.
- Groq error: check `GROQ_API_KEY`, subscription/rate limits and `docker compose logs bot`; the bot never fabricates news to replace failed calls.
- Odds unavailable: missing provider ID, unsupported league, expired odds, restricted API plan or a provider outage. Previously saved data remains in SQLite and is clearly labeled with a retrieval timestamp.
- Bot doesn't reply with valid token: verify network, privacy ID and that **no other process or webhook** is receiving updates from the same Telegram bot.

The bot uses [Telegram Bot API long polling](https://core.telegram.org/bots/api) directly; no public web server, HTTPS certificate or webhook is needed.
