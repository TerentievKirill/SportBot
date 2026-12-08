"""Autonomous seven-day virtual betting worker."""
from __future__ import annotations

import csv
import json
import logging
import os
import sqlite3
import subprocess
import sys
from difflib import SequenceMatcher
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from replay import normalize
from schedule import SCHEMA as SCHEDULE_SCHEMA, load_week, refresh_result_date
from storage import (
    connect, create_bet, record_skip, pending_bets, settle_bet,
    get_state, set_state, summary,
)
from strategy import stake_for_probability
from telegram import Telegram, notify_bet, notify_settlement

ROOT = Path("/app")
PAGES_SOURCE = ROOT / "experiments/bookmakers/fixtures/periodic-pages.json"
PAGES_RUNTIME = ROOT / "data/virtual-football-pages.json"
BOOKMAKER_DB = ROOT / "experiments/bookmakers/data/periodic.sqlite3"
COLLECTOR_OUTPUT = ROOT / "outputs/bookmakers"
POLL_SECONDS = 60
RESULT_FINAL = {"FT", "AET", "PEN"}

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))

CYRILLIC_TO_LATIN = str.maketrans({
    "а":"a","б":"b","в":"v","г":"g","д":"d","е":"e","ё":"e","ж":"zh",
    "з":"z","и":"i","й":"y","к":"k","л":"l","м":"m","н":"n","о":"o",
    "п":"p","р":"r","с":"s","т":"t","у":"u","ф":"f","х":"h","ц":"ts",
    "ч":"ch","ш":"sh","щ":"shch","ъ":"","ы":"y","ь":"","э":"e","ю":"yu","я":"ya",
})


def comparable_name(value: str) -> str:
    return normalize(value).translate(CYRILLIC_TO_LATIN)


def same_team(left: str, right: str) -> bool:
    a, b = comparable_name(left), comparable_name(right)
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.76


def prepare_pages() -> None:
    pages = json.loads(PAGES_SOURCE.read_text(encoding="utf-8"))
    football = [
        url for url in pages
        if "/line/football-" in url
        or "/ru/line/football/" in url
        or "/sport/149/" in url
    ]
    if not football:
        raise RuntimeError("No football bookmaker pages found")
    PAGES_RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    PAGES_RUNTIME.write_text(json.dumps(football, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.info("Prepared %d football league pages for bookmaker collection", len(football))


def collect_odds() -> tuple[int, datetime]:
    command = [
        sys.executable, str(ROOT / "experiments/bookmakers/periodic.py"),
        "--pages", str(PAGES_RUNTIME), "--output", str(COLLECTOR_OUTPUT),
    ]
    started_at = utcnow()
    logging.info("Starting bookmaker collection")
    result = subprocess.run(command, cwd=ROOT, check=False)
    logging.info("Bookmaker collector exit code: %s", result.returncode)
    return result.returncode, started_at


def latest_quotes(
    db: sqlite3.Connection, match: sqlite3.Row, not_before: datetime
) -> dict[str, dict]:
    if not BOOKMAKER_DB.exists():
        return {}
    source_names = {"Olimpbet", "1xBet", "Winline"}
    home_key, away_key = normalize(match["home"]), normalize(match["away"])
    kickoff_key = match["kickoff_local"][:16]
    bookmaker_db = sqlite3.connect(BOOKMAKER_DB)
    bookmaker_db.row_factory = sqlite3.Row
    try:
        rows = bookmaker_db.execute("""
            SELECT o.* FROM observations o
            JOIN (
              SELECT source,url,MAX(observed_utc) AS newest
              FROM observations
              WHERE sport='Футбол' AND match_status='matched'
              GROUP BY source,url
            ) latest
            ON latest.source=o.source AND latest.url=o.url AND latest.newest=o.observed_utc
            WHERE o.sport='Футбол' AND o.match_status='matched'
        """).fetchall()
    finally:
        bookmaker_db.close()

    found: dict[str, dict] = {}
    for row in rows:
        if row["source"] not in source_names:
            continue
        if not same_team(row["home"], match["home"]) or not same_team(row["away"], match["away"]):
            continue
        observed_at = parse_dt(row["observed_utc"])
        if observed_at < not_before or (utcnow() - observed_at).total_seconds() > 1800:
            continue
        observed_kickoff = row["kickoff_local"] or ""
        if observed_kickoff[:16] != kickoff_key:
            continue
        try:
            markets = json.loads(row["markets_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        odds = {}
        for item in markets:
            if item.get("market") == "1x2" and item.get("period") == "regular_time":
                selection = item.get("selection")
                try:
                    price = float(item.get("price"))
                except (TypeError, ValueError):
                    continue
                if selection in {"home", "draw", "away"} and price > 1:
                    odds[selection] = price
        if set(odds) == {"home", "draw", "away"}:
            found[row["source"]] = {
                "odds": odds, "observed_utc": row["observed_utc"],
                "event_url": row["event_url"],
            }
    return found


def consensus(quotes: dict[str, dict]) -> tuple[dict[str, float], dict[str, tuple[float, str]]] | None:
    # One valid bookmaker is enough; average only sources with fresh, matched,
    # complete 1X2 markets for this exact fixture.
    if not quotes:
        return None
    totals = {"home": 0.0, "draw": 0.0, "away": 0.0}
    best = {"home": (0.0, ""), "draw": (0.0, ""), "away": (0.0, "")}
    for bookmaker, data in quotes.items():
        odds = data["odds"]
        implied = {key: 1.0 / odds[key] for key in totals}
        margin = sum(implied.values())
        if margin <= 0:
            return None
        for key in totals:
            totals[key] += implied[key] / margin
            if odds[key] > best[key][0]:
                best[key] = (odds[key], bookmaker)
    probabilities = {key: value / len(quotes) for key, value in totals.items()}
    return probabilities, best


def maybe_notify_bet(db: sqlite3.Connection, bet_id: int) -> None:
    chats = [row["chat_id"] for row in db.execute("SELECT chat_id FROM telegram_subscribers")]
    if not chats:
        return
    row = db.execute("SELECT * FROM virtual_bets WHERE id=?", (bet_id,)).fetchone()
    if row:
        for chat_id in chats:
            try:
                notify_bet(chat_id, dict(row))
            except Exception:
                logging.exception("Telegram bet notification failed for chat %s", chat_id)


_ACTIVE_DB: sqlite3.Connection | None = None


def maybe_notify_settlement(settlement: dict) -> None:
    if _ACTIVE_DB is None:
        return
    chats = [row["chat_id"] for row in _ACTIVE_DB.execute("SELECT chat_id FROM telegram_subscribers")]
    for chat_id in chats:
        try:
            notify_settlement(chat_id, settlement)
        except Exception:
            logging.exception("Telegram settlement notification failed for chat %s", chat_id)


def process_due_odds(db: sqlite3.Connection) -> None:
    now = utcnow()
    due = db.execute("""
        SELECT * FROM experiment_matches
        WHERE odds_status='waiting'
          AND odds_checked_at IS NULL
          AND kickoff_utc <= ? AND kickoff_utc > ?
        ORDER BY kickoff_utc
    """, (
        (now + timedelta(minutes=25)).isoformat(),
        (now + timedelta(minutes=5)).isoformat(),
    )).fetchall()
    if not due:
        return
    try:
        exit_code, collection_started = collect_odds()
    except Exception:
        logging.exception("Single bookmaker collection attempt failed")
        exit_code, collection_started = -1, utcnow()
    checked = utcnow().isoformat(timespec="seconds")
    for match in due:
        if parse_dt(match["kickoff_utc"]) <= utcnow() + timedelta(minutes=5):
            record_skip(db, match_key=match["match_key"], match_name=f'{match["home"]} — {match["away"]}', kickoff_utc=match["kickoff_utc"], probability=None, reason="collection_finished_too_close_to_kickoff")
            with db:
                db.execute("UPDATE experiment_matches SET odds_status='skipped',odds_checked_at=? WHERE fixture_id=?", (utcnow().isoformat(timespec="seconds"), match["fixture_id"]))
            continue
        quotes = latest_quotes(db, match, collection_started)
        result = consensus(quotes)
        if result is None:
            record_skip(
                db, match_key=match["match_key"],
                match_name=f'{match["home"]} — {match["away"]}',
                kickoff_utc=match["kickoff_utc"], probability=None,
                reason="no_bookmaker_quotes_available",
            )
            with db:
                db.execute(
                    "UPDATE experiment_matches SET odds_checked_at=?,odds_status='skipped' WHERE fixture_id=?",
                    (checked, match["fixture_id"]),
                )
            logging.info("Match %s skipped: no fresh complete 1X2 quotes", match["fixture_id"])
            continue
        probabilities, best = result
        selection = "home" if probabilities["home"] >= probabilities["away"] else "away"
        probability = probabilities[selection]
        odds, bookmaker = best[selection]
        stake = stake_for_probability(probability)
        quote_dump = [
            {"bookmaker": name, "odds": value["odds"], "observed_utc": value["observed_utc"]}
            for name, value in quotes.items()
        ]
        if stake <= 0:
            record_skip(
                db, match_key=match["match_key"],
                match_name=f'{match["home"]} — {match["away"]}',
                kickoff_utc=match["kickoff_utc"], probability=probability,
                reason="probability_below_50_percent", quotes=quote_dump,
            )
            status = "skipped"
        else:
            bet_id = create_bet(
                db, match_key=match["match_key"],
                match_name=f'{match["home"]} — {match["away"]}',
                kickoff_utc=match["kickoff_utc"],
                selection="П1" if selection == "home" else "П2",
                probability=probability, odds=odds, bookmaker=bookmaker,
                stake=stake, quotes=quote_dump,
            )
            if bet_id is None:
                record_skip(
                    db, match_key=match["match_key"],
                    match_name=f'{match["home"]} — {match["away"]}',
                    kickoff_utc=match["kickoff_utc"], probability=probability,
                    reason="insufficient_balance_or_duplicate", quotes=quote_dump,
                )
                status = "skipped"
            else:
                maybe_notify_bet(db, bet_id)
                status = "bet_placed"
        with db:
            db.execute(
                "UPDATE experiment_matches SET odds_checked_at=?,odds_status=? WHERE fixture_id=?",
                (checked, status, match["fixture_id"]),
            )
        logging.info(
            "Match %s: %s p=%.3f stake=%s collector_exit=%s",
            match["fixture_id"], status, probability, stake, exit_code,
        )

    # A match that reached T-5 without its single collection attempt is a skip.
    expired = db.execute("""
        SELECT * FROM experiment_matches
        WHERE odds_status='waiting' AND odds_checked_at IS NULL AND kickoff_utc <= ?
    """, ((now + timedelta(minutes=5)).isoformat(),)).fetchall()
    for match in expired:
        record_skip(
            db, match_key=match["match_key"],
            match_name=f'{match["home"]} — {match["away"]}',
            kickoff_utc=match["kickoff_utc"], probability=None,
            reason="no_bookmaker_quotes_available",
        )
        with db:
            db.execute(
                "UPDATE experiment_matches SET odds_status='skipped',odds_checked_at=? WHERE fixture_id=?",
                (now.isoformat(timespec="seconds"), match["fixture_id"]),
            )


def process_due_results(db: sqlite3.Connection) -> None:
    now = utcnow()
    due = db.execute("""
        SELECT DISTINCT substr(kickoff_utc,1,10) AS match_day
        FROM experiment_matches
        WHERE result_status='waiting' AND next_result_check_utc <= ?
    """, (now.isoformat(),)).fetchall()
    for index, row in enumerate(due):
        if index:
            time.sleep(2)
        try:
            refreshed = refresh_result_date(db, row["match_day"])
            logging.info("Result refresh %s: %d fixtures", row["match_day"], refreshed)
        except Exception:
            logging.exception("Result refresh failed for %s; next attempt in four hours", row["match_day"])
            retry_at = (utcnow() + timedelta(hours=4)).isoformat(timespec="seconds")
            with db:
                db.execute("UPDATE experiment_matches SET next_result_check_utc=? WHERE substr(kickoff_utc,1,10)=? AND result_status='waiting'", (retry_at, row["match_day"]))
            continue

    for match in db.execute("""
        SELECT * FROM experiment_matches WHERE result_status='finished'
    """).fetchall():
        bet = db.execute(
            "SELECT * FROM virtual_bets WHERE match_key=? AND status='pending'",
            (match["match_key"],),
        ).fetchone()
        if not bet:
            continue
        if match["home_score"] is None or match["away_score"] is None:
            continue
        score = str(match["home_score"]) + ":" + str(match["away_score"])
        if bet["selection"] == "П1":
            won = match["home_score"] > match["away_score"]
        else:
            won = match["away_score"] > match["home_score"]
        settlement = settle_bet(db, bet["id"], won=won, result=score)
        if settlement:
            maybe_notify_settlement(settlement)
            logging.info("Settled bet %s: %s %s", bet["id"], "won" if won else "lost", score)


def write_report(db: sqlite3.Connection) -> None:
    output = ROOT / "outputs/virtual-betting"
    output.mkdir(parents=True, exist_ok=True)
    rows = db.execute("SELECT * FROM virtual_bets ORDER BY id").fetchall()
    csv_path = output / "virtual-bets.csv"
    fields = list(rows[0].keys()) if rows else ["id","match_key","match_name","kickoff_utc","selection","probability","odds","bookmaker","stake","status","result","profit","reason","quotes_json","created_at","settled_at"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows([dict(row) for row in rows])
    data = summary(db)
    closed = db.execute("SELECT stake,odds,profit,status FROM virtual_bets WHERE status IN ('won','lost')").fetchall()
    total_staked = sum(row["stake"] for row in closed)
    wins = sum(row["status"] == "won" for row in closed)
    data["closed_bets"] = len(closed)
    data["total_bets"] = len(closed) + data["pending"]
    data["total_staked"] = total_staked
    data["roi_percent"] = round(data["net_profit"] / total_staked * 100, 2) if total_staked else 0.0
    data["win_rate_percent"] = round(wins / len(closed) * 100, 2) if closed else 0.0
    data["average_odds"] = round(sum(row["odds"] for row in closed if row["odds"]) / len(closed), 3) if closed else None
    history = db.execute("SELECT balance_after FROM bankroll_history ORDER BY id").fetchall()
    peak = data["initial"]
    max_drawdown = 0
    for point in history:
        peak = max(peak, point["balance_after"])
        max_drawdown = max(max_drawdown, peak - point["balance_after"])
    data["max_drawdown"] = max_drawdown
    data["skips_by_reason"] = {
        row["reason"] or "unspecified": row["count"]
        for row in db.execute("SELECT reason,COUNT(*) AS count FROM virtual_bets WHERE status='skipped' GROUP BY reason")
    }
    data["by_league"] = [
        dict(row) for row in db.execute("""
            SELECT COALESCE(m.league_name,'Unknown') AS league,
                   COUNT(*) AS bets,
                   SUM(CASE WHEN b.status='won' THEN 1 ELSE 0 END) AS wins,
                   SUM(CASE WHEN b.status='lost' THEN 1 ELSE 0 END) AS losses,
                   SUM(b.profit) AS profit
            FROM virtual_bets b LEFT JOIN experiment_matches m ON m.match_key=b.match_key
            WHERE b.status IN ('won','lost') GROUP BY m.league_name ORDER BY bets DESC
        """)
    ]
    data["matches"] = db.execute("SELECT COUNT(*) FROM experiment_matches").fetchone()[0]
    data["finished_matches"] = db.execute(
        "SELECT COUNT(*) FROM experiment_matches WHERE result_status='finished'"
    ).fetchone()[0]
    data["pending_matches"] = db.execute(
        "SELECT COUNT(*) FROM experiment_matches WHERE result_status='waiting'"
    ).fetchone()[0]
    (output / "report.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logging.info("Experiment report written to %s", output)


def refresh_schedule_if_due(db: sqlite3.Connection) -> None:
    """Refresh today's and tomorrow's fixtures once per UTC calendar day."""
    now = utcnow()
    today = now.date().isoformat()
    if get_state(db, "schedule_last_loaded_date") == today:
        return

    retry_after = get_state(db, "schedule_retry_after_utc")
    if retry_after and now < parse_dt(retry_after):
        return

    try:
        loaded = load_week(db, now.date(), 2)
    except Exception:
        retry_at = (utcnow() + timedelta(hours=4)).isoformat(timespec="seconds")
        set_state(db, "schedule_retry_after_utc", retry_at)
        logging.exception("Daily schedule refresh failed; retry after %s", retry_at)
        return

    set_state(db, "schedule_last_loaded_date", today)
    set_state(db, "schedule_retry_after_utc", "")
    total = db.execute("SELECT COUNT(*) FROM experiment_matches").fetchone()[0]
    logging.info(
        "Daily schedule refresh complete: %s fixtures loaded/updated; %s total",
        loaded, total,
    )


def main() -> None:
    db = connect()
    global _ACTIVE_DB
    _ACTIVE_DB = db
    db.executescript(SCHEDULE_SCHEMA)
    refresh_schedule_if_due(db)
    prepare_pages()
    started = get_state(db, "experiment_started_utc")
    ends = get_state(db, "experiment_ends_utc")
    if not started:
        started_dt = utcnow()
        ends_dt = started_dt + timedelta(days=7)
        set_state(db, "experiment_started_utc", started_dt.isoformat(timespec="seconds"))
        set_state(db, "experiment_ends_utc", ends_dt.isoformat(timespec="seconds"))
        logging.info("Seven-day experiment started; ends at %s", ends_dt.isoformat())
    else:
        ends_dt = parse_dt(ends)
        logging.info("Resuming experiment; ends at %s", ends_dt.isoformat())

    while utcnow() < ends_dt:
        try:
            refresh_schedule_if_due(db)
            process_due_odds(db)
            process_due_results(db)
        except Exception:
            logging.exception("Worker cycle failed; will retry")
        time.sleep(POLL_SECONDS)

    write_report(db)
    set_state(db, "experiment_finished", utcnow().isoformat(timespec="seconds"))
    logging.info("Seven-day experiment finished")


if __name__ == "__main__":
    main()
