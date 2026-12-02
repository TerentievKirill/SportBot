"""Minimal Telegram demo: league menu and stored bookmaker lines only."""
import hashlib
import html
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

DB = Path(__file__).resolve().parent / "experiments/bookmakers/data/periodic.sqlite3"
ZONE = ZoneInfo("Asia/Almaty")
SPORTS = {"Футбол": "⚽", "Хоккей": "🏒", "Волейбол": "🏐",
          "Баскетбол": "🏀", "Теннис": "🎾"}
SOURCES = ("Olimpbet", "1xBet", "Winline")
HOSTS = dict(zip(SOURCES, ("olimpbet.kz", "1xbet.kz", "winline.kz")))
PAGE_SIZE = 5
LATEST = """
WITH ranked AS (
    SELECT o.*, DENSE_RANK() OVER (
        PARTITION BY o.source ORDER BY r.started_utc DESC, o.run_id DESC
    ) AS rn
    FROM observations o JOIN runs r ON r.id=o.run_id
    WHERE r.finished_utc IS NOT NULL
)
SELECT * FROM ranked WHERE rn=1
"""


def esc(value):
    return html.escape(str(value or ""), quote=True)


def key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:20]


def catalog(path=DB, now=None):
    if not path.is_file():
        return {}
    now = now or datetime.now(ZONE)
    try:
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute(LATEST)]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        raise
    finally:
        if "db" in locals():
            db.close()
    groups = defaultdict(list)
    for row in rows:
        if row["sport"] not in SPORTS or not row["league"] or row["source"] not in SOURCES:
            continue
        start = row["kickoff_local"]
        if start:
            try:
                when = datetime.fromisoformat(start)
                when = when.replace(tzinfo=ZONE) if when.tzinfo is None else when.astimezone(ZONE)
                if when < now:
                    continue
            except ValueError:
                pass
        identity = (row["event_url"] if row["match_status"] == "matched"
                    and row["event_url"] else row["url"])
        groups[(row["sport"], row["league"], identity)].append(row)
    leagues = defaultdict(list)
    for (sport, league, identity), entries in groups.items():
        entries.sort(key=lambda row: SOURCES.index(row["source"]))
        # Do not collapse ambiguous or conflicting source identities.
        if len({r["source"] for r in entries}) != len(entries):
            for row in entries:
                leagues[sport, league].append([row])
        else:
            leagues[sport, league].append(entries)
    for matches in leagues.values():
        matches.sort(key=lambda rs: (rs[0]["kickoff_local"] or "9999", rs[0]["home"], rs[0]["away"]))
    return dict(leagues)


def button(label, callback):
    return {"text": label[:64], "callback_data": callback}


def keyboard(rows):
    return {"inline_keyboard": rows}


def league_name(name):
    return name.replace(". Регулярный сезон", "").replace(". Регулярный чемпионат", "").rstrip(".")


def main_menu(leagues):
    if not leagues:
        return ("🏟 <b>SportBot</b>\n\nМатчей пока нет. Первый сбор букмекерской линии ещё не завершён "
                "или нет предстоящих событий. Открой /start позднее.", keyboard([]))
    lines = ["🏟 <b>SportBot — линия букмекеров</b>",
             "Olimpbet • 1xBet • Winline", "", "Выбери чемпионат."]
    buttons = []
    # Keep country grouping in the text and one button per league.
    for sport, emoji in SPORTS.items():
        items = sorted((league, len(matches)) for (s, league), matches in leagues.items() if s == sport)
        if not items:
            continue
        lines.append(f"\n{emoji} <b>{sport}</b>")
        countries = defaultdict(list)
        for league, count in items:
            short = league_name(league)
            if sport == "Футбол" and "UEFA" in short:
                country, title = "УЕФА", short.split(" UEFA")[0]
            elif sport == "Футбол" and ". " in short:
                country, title = short.split(". ", 1)
            else:
                country, title = "", short
            countries[country].append(f"{title} ({count})")
            buttons.append([button(f"{emoji} {short} ({count})", "l:" + key(sport, league) + ":0")])
        for country, labels in countries.items():
            if country:
                lines.append(f"• {esc(country)} — {esc(', '.join(labels))}")
            else:
                lines.append("• " + esc(", ".join(labels)))
    # The requested tournament list fits one Telegram message and keyboard.
    return "\n".join(lines), keyboard(buttons)


def source_link(row):
    url = row["url"]
    parsed = urlsplit(url)
    label = esc(row["source"])
    if parsed.scheme == "https" and parsed.netloc == HOSTS[row["source"]]:
        return f'<a href="{esc(url)}">{label}</a>'
    return label


def prices(row):
    markets = json.loads(row["markets_json"])
    if markets:
        main = {m["selection"]: m["price"] for m in markets
                if m["market"] == "1x2" and m.get("period") == "regular_time"}
        parts = []
        if main:
            parts.append("П1 " + main.get("home", "—") + " · Х " + main.get("draw", "—")
                         + " · П2 " + main.get("away", "—"))
        names = {"home": "Ф1", "away": "Ф2", "over": "ТБ", "under": "ТМ"}
        for m in markets:
            if m["market"] in ("handicap", "total") and m["selection"] in names:
                parts.append(f"{names[m['selection']]} ({m.get('line', '—')}) {m['price']}")
        if parts:
            return " | ".join(parts)
    raw = json.loads(row["raw_json"])
    values = raw.get("odds")
    if values is None:
        cells = raw.get("cells") or []
        values = cells[-1].splitlines() if cells else []
    return "Линия: " + " / ".join(str(v) for v in values[:25]) if values else "Коэффициенты не сохранены"


def match_text(rows):
    first = rows[0]
    start = first["kickoff_local"]
    try:
        start = datetime.fromisoformat(start).strftime("%d.%m %H:%M")
    except (TypeError, ValueError):
        start = first["kickoff_display"] or "Время неизвестно"
    lines = [f"<b>{esc(first['home'])} — {esc(first['away'])}</b>", f"🕒 {esc(start)}"]
    present = {r["source"]: r for r in rows}
    for source in SOURCES:
        row = present.get(source)
        if not row:
            lines.append(f"{source}: —")
            continue
        lines.append(f"{source_link(row)}: {esc(prices(row))}")
    if any(r["match_status"] != "matched" for r in rows):
        lines.append("<i>Соответствие другим БК не подтверждено.</i>")
    return "\n".join(lines)


def league_page(leagues, token, page):
    found = next(((s, l, matches) for (s, l), matches in leagues.items()
                  if key(s, l) == token), None)
    if found is None:
        return "Чемпионат больше не представлен в текущем срезе.", keyboard([[button("← Чемпионаты", "home")]])
    sport, league, matches = found
    pages = max(1, (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    selected = matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    header = (f"{SPORTS[sport]} <b>{esc(league_name(league))}</b>\n"
              f"Матчей: {len(matches)} · Страница {page + 1}/{pages}\n"
              "Время Алматы. Коэффициенты из сохранённого среза; не обновляются при просмотре.")
    if sport != "Футбол":
        header += "\n<i>Линия в исходном порядке БК, назначение рынков пока не проверено.</i>"
    stamps = sorted({r["observed_utc"] for rs in selected for r in rs if r["observed_utc"]})
    if stamps:
        try:
            stamp = datetime.fromisoformat(stamps[-1]).astimezone(ZONE).strftime("%d.%m %H:%M")
            header += f"\nПоследнее получение на странице: {stamp}"
        except ValueError:
            pass
    nav = []
    if page:
        nav.append(button("‹ Назад", f"l:{token}:{page-1}"))
    if page + 1 < pages:
        nav.append(button("Далее ›", f"l:{token}:{page+1}"))
    markup = keyboard(([nav] if nav else []) + [[button("← Чемпионаты", "home")]])
    return header + "\n\n" + "\n\n".join(match_text(rs) for rs in selected), markup


class Telegram:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot" + token + "/"

    def call(self, method, **payload):
        req = urllib.request.Request(self.base + method,
              data=json.dumps(payload, ensure_ascii=False).encode(),
              headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("description", "")
            except (ValueError, OSError):
                detail = ""
            if method == "editMessageText" and "message is not modified" in detail:
                return None
            raise RuntimeError(f"Telegram HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError("Telegram network error") from None
        if not result.get("ok"):
            raise RuntimeError("Telegram request failed")
        return result.get("result")


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token.startswith("your_"):
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env")
    api = Telegram(token)
    offset = 0
    print("Telegram bookmaker demo started; no user allowlist.", flush=True)
    while True:
        try:
            updates = api.call("getUpdates", offset=offset, timeout=25,
                               allowed_updates=["message", "callback_query"])
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    query = update.get("callback_query")
                    if query:
                        api.call("answerCallbackQuery", callback_query_id=query["id"])
                        msg = query.get("message")
                        if not msg:
                            continue
                        data = query.get("data", "")
                        leagues = catalog()
                        if data == "home":
                            text, markup = main_menu(leagues)
                        elif data.startswith("l:"):
                            _, league, page = data.split(":")
                            text, markup = league_page(leagues, league, int(page))
                        else:
                            continue
                        api.call("editMessageText", chat_id=msg["chat"]["id"],
                                 message_id=msg["message_id"], text=text,
                                 parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)
                    elif msg := update.get("message"):
                        if "text" not in msg:
                            continue
                        text, markup = main_menu(catalog())
                        api.call("sendMessage", chat_id=msg["chat"]["id"], text=text,
                                 parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)
                except (ValueError, RuntimeError, sqlite3.Error, OSError) as exc:
                    print(f"Update failed: {type(exc).__name__}: {exc}", flush=True)
        except (RuntimeError, OSError, ValueError) as exc:
            print(f"Polling failed: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main()
