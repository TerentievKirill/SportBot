"""Persistent virtual bankroll and bet ledger.

Amounts are integer tenge. A stake is reserved from the available balance when
placed; a winning settlement credits stake * odds, while a losing settlement
credits nothing. All balance changes and bet transitions are transactional.
"""
from __future__ import annotations

from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json
import os
import sqlite3
from datetime import datetime, timezone

DB_PATH = Path(os.getenv("VIRTUAL_BETTING_DB", "/app/data/virtual_betting.sqlite3"))
INITIAL_BALANCE = 100_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    initial_balance INTEGER NOT NULL,
    balance INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS virtual_bets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_key TEXT NOT NULL UNIQUE,
    match_name TEXT NOT NULL,
    kickoff_utc TEXT,
    selection TEXT,
    probability REAL,
    odds REAL,
    bookmaker TEXT,
    stake INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('pending','won','lost','skipped')),
    result TEXT,
    profit INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    quotes_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    settled_at TEXT
);
CREATE INDEX IF NOT EXISTS virtual_bets_status_idx ON virtual_bets(status);
CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_subscribers (
    chat_id INTEGER PRIMARY KEY,
    subscribed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bankroll_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bet_id INTEGER REFERENCES virtual_bets(id),
    delta INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    with db:
        db.execute(
            "INSERT OR IGNORE INTO account(id,initial_balance,balance,created_at) VALUES(1,?,?,?)",
            (INITIAL_BALANCE, INITIAL_BALANCE, now_utc()),
        )
    return db

def money(value: int) -> str:
    return f"{value:,.0f}".replace(",", " ") + " ₸"

def summary(db: sqlite3.Connection) -> dict:
    account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
    counts = db.execute("""
        SELECT
          SUM(status='pending') AS pending,
          SUM(status='won') AS won,
          SUM(status='lost') AS lost,
          SUM(status='skipped') AS skipped,
          COALESCE(SUM(CASE WHEN status IN ('won','lost') THEN profit ELSE 0 END),0) AS net_profit
        FROM virtual_bets
    """).fetchone()
    return {
        "initial": account["initial_balance"],
        "balance": account["balance"],
        "pending": counts["pending"] or 0,
        "won": counts["won"] or 0,
        "lost": counts["lost"] or 0,
        "skipped": counts["skipped"] or 0,
        "net_profit": counts["net_profit"] or 0,
    }

def create_bet(
    db: sqlite3.Connection, *, match_key: str, match_name: str,
    kickoff_utc: str | None, selection: str, probability: float,
    odds: float, bookmaker: str, stake: int, quotes: list[dict] | None = None,
) -> int | None:
    if stake <= 0 or odds <= 1 or not 0 <= probability <= 1:
        raise ValueError("Invalid stake, odds or probability")
    with db:
        account = db.execute("SELECT balance FROM account WHERE id=1").fetchone()
        if not account or stake > account["balance"]:
            return None
        cur = db.execute("""
            INSERT OR IGNORE INTO virtual_bets(
              match_key,match_name,kickoff_utc,selection,probability,odds,bookmaker,
              stake,status,quotes_json,created_at
            ) VALUES(?,?,?,?,?,?,?,?, 'pending',?,?)
        """, (
            match_key, match_name, kickoff_utc, selection, probability, odds,
            bookmaker, stake, json.dumps(quotes or [], ensure_ascii=False), now_utc(),
        ))
        if cur.rowcount != 1:
            return None
        bet_id = cur.lastrowid
        db.execute("UPDATE account SET balance=balance-? WHERE id=1", (stake,))
        balance = db.execute("SELECT balance FROM account WHERE id=1").fetchone()[0]
        db.execute("""
            INSERT INTO bankroll_history(bet_id,delta,balance_after,reason,created_at)
            VALUES(?,?,?,?,?)
        """, (bet_id, -stake, balance, "stake_reserved", now_utc()))
        return bet_id

def record_skip(
    db: sqlite3.Connection, *, match_key: str, match_name: str,
    kickoff_utc: str | None, probability: float | None, reason: str,
    quotes: list[dict] | None = None,
) -> bool:
    with db:
        cur = db.execute("""
            INSERT OR IGNORE INTO virtual_bets(
              match_key,match_name,kickoff_utc,probability,stake,status,reason,
              quotes_json,created_at
            ) VALUES(?,?,?,?,0,'skipped',?,?,?)
        """, (match_key, match_name, kickoff_utc, probability, reason,
              json.dumps(quotes or [], ensure_ascii=False), now_utc()))
        return cur.rowcount == 1

def settle_bet(db: sqlite3.Connection, bet_id: int, *, won: bool, result: str) -> dict | None:
    with db:
        bet = db.execute("SELECT * FROM virtual_bets WHERE id=?", (bet_id,)).fetchone()
        if not bet or bet["status"] != "pending":
            return None
        payout = int((Decimal(bet["stake"]) * Decimal(str(bet["odds"]))).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )) if won else 0
        profit = payout - bet["stake"] if won else -bet["stake"]
        db.execute("""
            UPDATE virtual_bets SET status=?,result=?,profit=?,settled_at=? WHERE id=?
        """, ("won" if won else "lost", result, profit, now_utc(), bet_id))
        if payout:
            db.execute("UPDATE account SET balance=balance+? WHERE id=1", (payout,))
        balance = db.execute("SELECT balance FROM account WHERE id=1").fetchone()[0]
        db.execute("""
            INSERT INTO bankroll_history(bet_id,delta,balance_after,reason,created_at)
            VALUES(?,?,?,?,?)
        """, (bet_id, payout, balance, "payout" if won else "loss_closed", now_utc()))
        return {"bet": dict(bet), "won": won, "payout": payout,
                "profit": profit, "balance": balance}

def pending_bets(db: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT * FROM virtual_bets WHERE status='pending' ORDER BY kickoff_utc"
    )]


def get_state(db: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = db.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(db: sqlite3.Connection, key: str, value: str) -> None:
    with db:
        db.execute("INSERT INTO app_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
