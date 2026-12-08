"""Telegram Bot API helpers; no third-party Telegram SDK required."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

class Telegram:
    def __init__(self, token: str | None = None):
        token = (token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        if not token or token == "your_botfather_token_here":
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, payload: dict, timeout: int = 45):
        request = urllib.request.Request(
            self.base + method,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Telegram API HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError("Telegram network error") from None
        if not data.get("ok"):
            raise RuntimeError(str(data.get("description", "Telegram API error"))[:160])
        return data.get("result")

    def send(self, chat_id: int, text: str):
        return self.call("sendMessage", {
            "chat_id": chat_id, "text": text, "disable_web_page_preview": True,
        })

def allowed_ids() -> set[int]:
    raw = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
    return {int(value.strip()) for value in raw.split(",") if value.strip().isdigit()}

def notify_bet(chat_id: int, bet: dict, api: Telegram | None = None):
    api = api or Telegram()
    pct = round(float(bet["probability"]) * 100, 1)
    api.send(chat_id, (
        f"🎯 Виртуальная ставка №{bet['id']}\n"
        f"{bet['match_name']}\n"
        f"Выбор: {bet['selection']} — {pct}%\n"
        f"Сумма: {bet['stake']:,} ₸\n"
        f"Коэффициент: {bet['odds']:.2f} ({bet['bookmaker']})"
    ).replace(",", " "))

def notify_settlement(chat_id: int, settlement: dict, api: Telegram | None = None):
    api = api or Telegram()
    bet = settlement["bet"]
    status = "ВЫИГРАЛА" if settlement["won"] else "ПРОИГРАЛА"
    profit = settlement["profit"]
    sign = "+" if profit > 0 else ""
    api.send(chat_id, (
        f"{'✅' if settlement['won'] else '❌'} Ставка №{bet['id']} {status}\n"
        f"{bet['match_name']}\n"
        f"Результат: {settlement.get('result') or '—'}\n"
        f"Изменение баланса: {sign}{profit:,} ₸\n"
        f"Баланс: {settlement['balance']:,} ₸"
    ).replace(",", " "))
