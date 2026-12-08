"""Minimal long-polling Telegram bot for the virtual betting ledger."""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

from schedule import refresh_result_date
from storage import (
    connect, summary, money, get_state, set_state, pending_bets, settle_bet,
)
from telegram import Telegram, notify_settlement

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")

BALANCE_BUTTON = "💰 Баланс"
REPLY_KEYBOARD = {
    "keyboard": [[{"text": BALANCE_BUTTON}]],
    "resize_keyboard": True,
    "is_persistent": True,
}


def render_balance(db, result_note: str = "") -> str:
    data = summary(db)
    note = f"{result_note}\n\n" if result_note else ""
    return (
        f"{note}"
        "💰 <b>Виртуальный баланс SportBot</b>\n\n"
        f"Доступно: <b>{money(data['balance'])}</b>\n"
        f"Начальный баланс: {money(data['initial'])}\n"
        f"В игре: {data['pending']}\n"
        f"Выиграно: {data['won']} · Проиграно: {data['lost']}\n"
        f"Пропущено: {data['skipped']}\n"
        f"Чистый результат закрытых ставок: {money(data['net_profit'])}"
    )


def refresh_pending_results(db) -> tuple[int, int, list[str]]:
    """Force-check dates containing pending bets, then settle any finished ones."""
    bets = pending_bets(db)
    days = sorted({
        bet["kickoff_utc"][:10]
        for bet in bets
        if bet.get("kickoff_utc")
    })
    refreshed = 0
    errors = []
    for day in days:
        try:
            refreshed += refresh_result_date(db, day)
        except Exception as exc:
            logging.exception("Manual result refresh failed for %s", day)
            errors.append(day)

    settled = 0
    for match in db.execute(
        "SELECT * FROM experiment_matches WHERE result_status='finished'"
    ).fetchall():
        bet = db.execute(
            "SELECT * FROM virtual_bets WHERE match_key=? AND status='pending'",
            (match["match_key"],),
        ).fetchone()
        if not bet or match["home_score"] is None or match["away_score"] is None:
            continue
        score = f"{match['home_score']}:{match['away_score']}"
        won = (
            match["home_score"] > match["away_score"]
            if bet["selection"] == "П1"
            else match["away_score"] > match["home_score"]
        )
        settlement = settle_bet(db, bet["id"], won=won, result=score)
        if settlement:
            settled += 1
            chats = [
                row["chat_id"]
                for row in db.execute("SELECT chat_id FROM telegram_subscribers")
            ]
            for chat_id in chats:
                try:
                    notify_settlement(chat_id, settlement)
                except Exception:
                    logging.exception("Settlement notification failed for chat %s", chat_id)
    return refreshed, settled, errors


def send_balance(api: Telegram, db, chat_id: int) -> None:
    refreshed, settled, errors = refresh_pending_results(db)
    note = f"Проверка результатов: обновлено матчей {refreshed}, закрыто ставок {settled}."
    if errors:
        note += "\nНе удалось проверить даты: " + ", ".join(errors)
    api.call("sendMessage", {
        "chat_id": chat_id,
        "text": render_balance(db, note),
        "parse_mode": "HTML",
        "reply_markup": REPLY_KEYBOARD,
    })


def main():
    api = Telegram()
    db = connect()
    offset = int(get_state(db, "telegram_update_offset", "0"))
    logging.info("Virtual betting Telegram bot started")
    while True:
        try:
            updates = api.call("getUpdates", {
                "offset": offset, "timeout": 30,
                "allowed_updates": ["message"],
            }, timeout=40) or []
            for update in updates:
                offset = max(offset, int(update["update_id"]) + 1)
                message = update.get("message") or {}
                chat = message.get("chat") or {}
                sender = message.get("from") or {}
                chat_id = chat.get("id")
                raw_text = (message.get("text") or "").strip()
                if not chat_id:
                    set_state(db, "telegram_update_offset", str(offset))
                    continue
                command = raw_text.split()[0].split("@", 1)[0].lower() if raw_text.startswith("/") else ""
                if command == "/start":
                    with db:
                        db.execute(
                            "INSERT OR IGNORE INTO telegram_subscribers(chat_id,subscribed_at) VALUES(?,?)",
                            (chat_id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                        )
                    api.call("sendMessage", {
                        "chat_id": chat_id,
                        "text": "SportBot: виртуальный эксперимент. Вы подписаны на уведомления о ставках и результатах.\nНажмите «💰 Баланс», чтобы посмотреть счёт и принудительно проверить результаты ожидающих матчей.",
                        "reply_markup": REPLY_KEYBOARD,
                    })
                elif command == "/balance" or raw_text == BALANCE_BUTTON:
                    send_balance(api, db, chat_id)
                elif command == "/help":
                    api.call("sendMessage", {
                        "chat_id": chat_id,
                        "text": "Команды:\n/balance или кнопка 💰 Баланс — баланс и проверка результатов\n/help — помощь",
                        "reply_markup": REPLY_KEYBOARD,
                    })
                elif raw_text.startswith("/"):
                    api.send(chat_id, "Неизвестная команда. Используйте /help.")
                set_state(db, "telegram_update_offset", str(offset))
        except KeyboardInterrupt:
            raise
        except Exception:
            logging.exception("Telegram polling failed")
            time.sleep(5)


if __name__ == "__main__":
    main()
