#!/usr/bin/env python3
"""One-match experimental analysis: SQLite -> concise facts -> Groq web search -> report.

No sports API requests are made. Groq is called exactly once by 'analyze'.
Run 'preview' first to see what the model will receive.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from match_card import (
    DB_DEFAULT, ROOT, attach_sportapi_history_stats, open_db,
    sportapi_detail, sportapi_last4, team_matches,
)

TRUSTED_DOMAINS = (
    "chelseafc.com", "liverpoolfc.com", "premierleague.com",
    "uefa.com", "fifa.com", "thefa.com", "bbc.com",
    "reuters.com", "apnews.com", "skysports.com",
    "espn.com", "theathletic.com", "theguardian.com",
)
SUPPORTED_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b")


def load_env() -> None:
    """Allow local Windows .env without installing third-party packages."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


def slim_stats(item: object) -> object:
    """Keep historical statistical evidence, but limit context size."""
    if item is None:
        return None
    if isinstance(item, dict):
        result = {}
        for key, value in item.items():
            if key in ("players", "events", "lineups", "raw", "raw_json", "logo", "image"):
                continue
            result[str(key)] = slim_stats(value)
            if len(result) >= 35:
                break
        return result
    if isinstance(item, list):
        return [slim_stats(value) for value in item[:12]]
    if isinstance(item, (str, int, float, bool)):
        return item[:160] if isinstance(item, str) else item
    return None


def summarize_games(games: list[dict], team_name: str) -> list[dict]:
    result = []
    for game in games:
        result.append({
            "id": game.get("id"), "date": game.get("date") or game.get("date_utc"),
            "home": game.get("home_name") or game.get("home"),
            "away": game.get("away_name") or game.get("away"),
            "score": game.get("score") or {
                "home": game.get("home_score"), "away": game.get("away_score")
            },
            "statistics_available": game.get("statistics_available", False),
            "statistics": slim_stats(game.get("statistics")),
        })
    return result


def find_match(db: sqlite3.Connection, fixture_id: str | None, team: str | None) -> dict:
    available = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_matches'"
    ).fetchone()
    if not available:
        raise ValueError("No external_matches table. First collect SportAPI match schedule.")
    if fixture_id:
        row = db.execute(
            "SELECT * FROM external_matches WHERE source='sportapi' "
            "AND sport='football' AND source_id=?", (fixture_id,)
        ).fetchone()
        if not row:
            raise ValueError("SportAPI football fixture not found in SQLite: " + fixture_id)
        return dict(row)
    rows = db.execute(
        "SELECT * FROM external_matches WHERE source='sportapi' AND sport='football' "
        "ORDER BY date_utc DESC LIMIT 3000"
    ).fetchall()
    matches = [dict(r) for r in rows if not team or
               team_matches(r["home_name"] or "", team) or
               team_matches(r["away_name"] or "", team)]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    matches.sort(key=lambda r: (r["date_utc"] or "") < now)
    if not matches:
        raise ValueError("No matching match in local schedule; sync SportAPI first.")
    return matches[0]


def list_matches(db: sqlite3.Connection, team: str, limit: int) -> list[dict]:
    rows = db.execute(
        "SELECT source_id, date_utc, league_name, home_name, away_name, status "
        "FROM external_matches WHERE source='sportapi' AND sport='football' "
        "ORDER BY date_utc DESC LIMIT 5000"
    ).fetchall()
    found = [dict(r) for r in rows if
             team_matches(r["home_name"] or "", team) or
             team_matches(r["away_name"] or "", team)]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    upcoming = sorted((r for r in found if (r["date_utc"] or "") >= now),
                      key=lambda r: r["date_utc"])
    past = sorted((r for r in found if (r["date_utc"] or "") < now),
                  key=lambda r: r["date_utc"], reverse=True)
    return (upcoming + past)[:limit]


def compact_match(db: sqlite3.Connection, row: dict) -> dict:
    fixture_id = int(row["source_id"])
    detail = sportapi_detail(db, fixture_id, row["home_source_id"],
                             row["away_source_id"], row["league_source_id"])
    home = (detail.get("home_team") or {}).get("data")
    away = (detail.get("away_team") or {}).get("data")
    home_games = sportapi_last4(home, row["date_utc"])
    away_games = sportapi_last4(away, row["date_utc"])
    home_count = attach_sportapi_history_stats(db, home_games)
    away_count = attach_sportapi_history_stats(db, away_games)
    standings = (detail.get("standings") or {}).get("data")
    # Cap standing context; table may be nested under 'data' or 'groups'.
    table = None
    if isinstance(standings, dict):
        table = slim_stats(standings.get("data") or standings.get("groups"))
    result = {
        "source": "SportAPI.ai", "sport": "football",
        "fixture_id": fixture_id, "competition": row["league_name"],
        "kickoff_utc": row["date_utc"], "status": row["status"],
        "home": row["home_name"], "away": row["away_name"],
        "home_last4": summarize_games(home_games, row["home_name"]),
        "away_last4": summarize_games(away_games, row["away_name"]),
        "standings": table,
        "coverage": {
            "fixture_details_cached": "fixture" in detail,
            "home_last4_games": len(home_games),
            "away_last4_games": len(away_games),
            "home_games_with_statistics": home_count,
            "away_games_with_statistics": away_count,
            "standings_cached": bool(standings),
            "injuries_verified": False,
            "odds_verified": False,
        },
        "data_note": "Historical information is from the local cache. "
                     "Missing statistics and injuries must not be invented.",
    }
    return result


def prompt_for_match(match: dict) -> list[dict]:
    system = (
        "Ты спортивный исследователь, а не букмекер и не инсайдер. "
        "Отвечай по-русски, кратко и предметно. Используй браузерный поиск. "
        "Ищи новости за 30 дней перед датой анализа, приоритетно на официальных сайтах клубов, "
        "лиг, федераций и в крупных редакциях: " + ", ".join(TRUSTED_DOMAINS) + ". "
        "Никаких слухов о личной жизни, социальных сетях без подтверждения и выдуманных фактов. "
        "Каждый факт о травме/дисквалификации/возвращении/тренере подтверждай точным URL, "
        "датой публикации и статусом 'подтверждено' или 'сообщается'. "
        "Если достоверных данных нет, так и напиши. Не делай выводов о доступности "
        "игрока из состава клуба, если нет отдельного подтверждения. "
        "Не выдумывай перелёты: различай известные города матчей и оценку маршрута. "
        "Не считай прогноз гарантией и не предлагай ставки как факт."
    )
    instruction = (
        "Проведи ОДНО исследование предстоящего матча. "
        "Нужны разделы: (1) проверенные новости за месяц по каждой команде "
        "(травмы, дисквалификации, возвращения, тренер, расписание); "
        "(2) отдых, календарь и перелёты, только когда подтверждаются; "
        "(3) выводы по приложенной статистике последних игр и её ограничения; "
        "(4) факторы, способные изменить ожидания, с оценкой уверенности; "
        "(5) неизвестные данные и что проверить за 30 минут до матча; "
        "(6) краткий НЕгарантированный аналитический вывод без экспресса. "
        "В конце таблица ссылок с названием источника, датой и URL. "
        "Не цитируй материалы вне списка проверенных доменов, кроме первоисточника "
        "официального клуба/федерации. Не утверждай, что статистика свежая, если это кеш.\n\n"
        "Данные из локальной базы (JSON):\n" +
        json.dumps(match, ensure_ascii=False, separators=(",", ":"))
    )
    return [{"role": "system", "content": system},
            {"role": "user", "content": instruction}]


def groq_request(key: str, model: str, messages: list[dict],
                 max_tokens: int, timeout: int) -> dict:
    payload = {
        "model": model, "messages": messages, "temperature": 0.2,
        "max_completion_tokens": max_tokens,
        "tools": [{"type": "browser_search"}], "tool_choice": "required",
        "reasoning_effort": "low",
    }
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read(1500).decode("utf-8", errors="replace")
        raise RuntimeError("Groq HTTP " + str(exc.code) + ": " + body) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("Groq connection failed: " + str(exc.reason)) from exc


def source_check(text: str) -> list[dict]:
    urls = sorted(set(re.findall(r"https?://[^\s<>\]\)\"']+", text)))
    result = []
    for link in urls:
        domain = (urlparse(link.rstrip(".,;")).hostname or "").lower()
        trusted = any(domain == d or domain.endswith("." + d) for d in TRUSTED_DOMAINS)
        result.append({"url": link.rstrip(".,;"), "domain": domain,
                       "domain_in_allowlist": trusted})
    return result


def main() -> int:
    p = argparse.ArgumentParser(description="Manual SportBot -> Groq research experiment")
    p.add_argument("--db", default=str(DB_DEFAULT))
    sub = p.add_subparsers(dest="action", required=True)
    listing = sub.add_parser("list", help="Choose a match from local SQLite; no API calls")
    listing.add_argument("--team", default="Chelsea")
    listing.add_argument("--limit", type=int, default=10)
    for command in ("preview", "analyze"):
        cmd = sub.add_parser(command, help="Preview cached data or analyze via Groq")
        cmd.add_argument("--id", help="SportAPI fixture ID from 'list'")
        cmd.add_argument("--team", default="Chelsea", help="Fallback when no --id")
        cmd.add_argument("--output-dir", default=str(ROOT / "outputs" / "analysis"))
        if command == "analyze":
            cmd.add_argument("--model", choices=SUPPORTED_MODELS,
                             default="openai/gpt-oss-20b")
            cmd.add_argument("--max-tokens", type=int, default=1500)
            cmd.add_argument("--timeout", type=int, default=120)
            cmd.add_argument("--force", action="store_true",
                             help="Re-run even if a result file exists")
    args = p.parse_args()
    try:
        db = open_db(Path(args.db))
        if args.action == "list":
            print(json.dumps(list_matches(db, args.team, args.limit),
                             ensure_ascii=False, indent=2))
            return 0
        row = find_match(db, args.id, args.team)
        facts = compact_match(db, row)
        db.close()
        if args.action == "preview":
            print(json.dumps(facts, ensure_ascii=False, indent=2))
            print("\nNo API requests used. Next: python scripts/analyze_match.py "
                  "analyze --id " + str(facts["fixture_id"]))
            return 0
        load_env()
        key = os.environ.get("GROQ_API_KEY", "")
        if not key or key.lower().startswith("your_"):
            raise ValueError("Set GROQ_API_KEY in .env (the Groq key starts with gsk_).")
        outdir = Path(args.output_dir)
        outdir.mkdir(parents=True, exist_ok=True)
        out = outdir / ("sportapi_football_" + str(facts["fixture_id"]) + "_groq.json")
        if out.exists() and not args.force:
            print("Cached analysis exists; no Groq request sent: " + str(out))
            print("Add --force to refresh.")
            return 0
        print("Groq: 1 request with browser_search, " + args.model, flush=True)
        response = groq_request(key, args.model, prompt_for_match(facts),
                                args.max_tokens, args.timeout)
        choices = response.get("choices") or []
        answer = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "match": facts, "model": args.model,
            "report": answer, "source_url_checks": source_check(answer),
            "usage": response.get("usage", {}),
            "finish_reason": choices[0].get("finish_reason") if choices else None,
            "raw_groq_response": response,
            "notes": [
                "Domain whitelist is guidance, not a browser-level restriction.",
                "A domain match does not prove an article's claim is true.",
                "Validate source dates, citations and status of injuries manually.",
                "No independent betting probabilities have been calculated.",
            ],
        }
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print("\n" + answer + "\n")
        print("Usage: " + json.dumps(report["usage"], ensure_ascii=False))
        print("Cited URLs: " + str(len(report["source_url_checks"])))
        print("Untrusted domains: " + str(sum(
            not x["domain_in_allowlist"] for x in report["source_url_checks"])))
        print("Saved: " + str(out))
        return 0
    except (ValueError, FileNotFoundError, sqlite3.Error, RuntimeError,
            TimeoutError, OSError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
