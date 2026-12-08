"""Minimal long-polling Telegram bot for the virtual betting ledger."""
from __future__ import annotations

import logging
import os
import time

from storage import connect, summary, money, get_state, set_state
from telegram import Telegram, allowed_ids

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")


def render_balance(db) -> str:
    data = summary(db)
    return (
        "💰 <b>Виртуальный баланс SportBot</b>\n\n"
        f"Доступно: <b>{money(data['balance'])}</b>\n"
        f"Начальный баланс: {money(data['initial'])}\n"
        f"В игре: {data['pending']}\n"
        f"Выиграно: {data['won']} · Проиграно: {data['lost']}\n"
        f"Пропущено: {data['skipped']}\n"
        f"Чистый результат закрытых ставок: {money(data['net_profit'])}"
    )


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
                user_id = sender.get("id")
                raw_text = (message.get("text") or "").strip()
                if not chat_id or not raw_text.startswith("/"):
                    set_state(db, "telegram_update_offset", str(offset))
                    continue
                command = raw_text.split()[0].split("@", 1)[0].lower()
                allowed = allowed_ids()
                if command == "/start":
                    api.send(chat_id,
                        f"SportBot: виртуальный эксперимент. Ваш Telegram ID: {user_id}.\n"
                        "Добавьте этот ID в TELEGRAM_ALLOWED_USER_IDS в .env и перезапустите контейнер."
                    )
                    set_state(db, "telegram_update_offset", str(offset))
                    continue
                if not allowed or user_id not in allowed:
                    api.send(chat_id, "Доступ не настроен. Сначала выполните /start и добавьте свой ID в .env.")
                    set_state(db, "telegram_update_offset", str(offset))
                    continue
                if command == "/balance":
                    api.call("sendMessage", {
                        "chat_id": chat_id, "text": render_balance(db), "parse_mode": "HTML",
                    })
                elif command == "/help":
                    api.send(chat_id, "Команды:\n/balance — виртуальный баланс\n/help — помощь")
                else:
                    api.send(chat_id, "Неизвестная команда. Используйте /help.")
                set_state(db, "telegram_update_offset", str(offset))
        except KeyboardInterrupt:
            raise
        except Exception:
            logging.exception("Telegram polling failed")
            time.sleep(5)


if __name__ == "__main__":
    main()
