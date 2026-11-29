#!/usr/bin/env python3
"""Inspect detailed API-Sports football coverage and export raw JSON.

Examples:
  python scripts/inspect_match.py --league 39 --season 2026
  python scripts/inspect_match.py --id 1492471
  python scripts/inspect_match.py --league 39 --season 2026 --extended

Uses 4 requests for --id (fixture, statistics, lineups, players);
league discovery adds 1 request. --extended adds up to 5 more requests.
Exports are local only: outputs/ is ignored by Git.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from probe_api_sports import load_local_env

BASE = "https://v3.football.api-sports.io"
FINISHED = {"FT", "AET", "PEN"}
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def request_json(endpoint: str, params: dict, key: str, timeout: int) -> dict:
    url = BASE + endpoint + "?" + urlencode(params)
    request = Request(url, headers={
        "x-apisports-key": key,
        "accept": "application/json",
        "user-agent": "SportBotResearch/0.1",
    })
    with urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise ValueError(f"{endpoint}: API errors: {payload['errors']}")
    return payload


def save_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def choose_finished_fixture(events: list) -> dict | None:
    completed = [
        item for item in events
        if ((item.get("fixture") or {}).get("status") or {}).get("short") in FINISHED
    ]
    return max(completed, key=lambda item: (item.get("fixture") or {}).get("timestamp") or 0, default=None)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and export a football match's detailed data")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--id", type=int, help="API-Sports fixture ID")
    selection.add_argument("--league", type=int, help="Find latest completed match in this league")
    parser.add_argument("--season", type=int, help="Required with --league (e.g. 2026)")
    parser.add_argument("--date", default=date.today().isoformat(), help="Discovery window end date, YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=21, help="Lookback days for league discovery")
    parser.add_argument("--extended", action="store_true", help="Also request injuries, team form, H2H, standings")
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "outputs"))
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()
    if args.league and not args.season:
        parser.error("--season is required with --league")
    try:
        end = date.fromisoformat(args.date)
    except ValueError:
        parser.error("--date must be YYYY-MM-DD")
    if args.days < 1 or args.days > 90:
        parser.error("--days must be between 1 and 90")
    load_local_env()
    key = os.environ.get("API_SPORTS_KEY")
    if not key:
        print("Missing API_SPORTS_KEY in .env", file=sys.stderr)
        return 2

    calls = 0
    errors: dict[str, str] = {}
    data: dict[str, dict] = {}

    def fetch(label: str, endpoint: str, params: dict) -> dict | None:
        nonlocal calls
        calls += 1
        print(f"[{calls}] {label}: {endpoint} {params}", flush=True)
        try:
            result = request_json(endpoint, params, key, args.timeout)
            data[label] = result
            return result
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            errors[label] = str(exc)
            print(f"  ERROR: {exc}", file=sys.stderr)
            return None

    fixture_id = args.id
    if args.league:
        discovery = fetch("discovery", "/fixtures", {
            "league": args.league,
            "season": args.season,
            "from": (end - timedelta(days=args.days)).isoformat(),
            "to": end.isoformat(),
        })
        selected = choose_finished_fixture(discovery.get("response") or []) if discovery else None
        if not selected:
            print("No finished match found. Try --days 45, a different season, or --id.", file=sys.stderr)
            return 1
        fixture_id = selected["fixture"]["id"]

    fixture_payload = fetch("fixture", "/fixtures", {"id": fixture_id})
    events = (fixture_payload or {}).get("response") or []
    if not events:
        print("Fixture unavailable; cannot inspect further.", file=sys.stderr)
        return 1
    fixture = events[0]
    teams = fixture.get("teams") or {}
    league = fixture.get("league") or {}
    home = (teams.get("home") or {}).get("name")
    away = (teams.get("away") or {}).get("name")
    print(f"Selected: {home} vs {away} | {league.get('name')} | ID {fixture_id}")

    fetch("statistics", "/fixtures/statistics", {"fixture": fixture_id})
    fetch("lineups", "/fixtures/lineups", {"fixture": fixture_id})
    fetch("players", "/fixtures/players", {"fixture": fixture_id})

    if args.extended:
        fetch("injuries", "/injuries", {"fixture": fixture_id})
        home_id = (teams.get("home") or {}).get("id")
        away_id = (teams.get("away") or {}).get("id")
        for label, team_id in (("home_last4", home_id), ("away_last4", away_id)):
            if team_id:
                fetch(label, "/fixtures", {"team": team_id, "last": 4})
        if home_id and away_id:
            fetch("head_to_head", "/fixtures/headtohead", {"h2h": f"{home_id}-{away_id}", "last": 5})
        if league.get("id") and league.get("season"):
            fetch("standings", "/standings", {"league": league["id"], "season": league["season"]})

    output = Path(args.output_dir) / f"football_{fixture_id}_{end.isoformat()}"
    output.mkdir(parents=True, exist_ok=True)
    for label, payload in data.items():
        save_json(output / f"{label}.json", payload)

    counts = {}
    for label, payload in data.items():
        response = payload.get("response")
        counts[label] = {
            "results": payload.get("results"),
            "items": len(response) if isinstance(response, list) else None,
            "nonempty": bool(response),
        }
    summary = {
        "fixture_id": fixture_id,
        "sport": "football",
        "league": {"id": league.get("id"), "name": league.get("name"), "season": league.get("season")},
        "teams": {"home": home, "away": away},
        "kickoff": (fixture.get("fixture") or {}).get("date"),
        "status": ((fixture.get("fixture") or {}).get("status") or {}).get("short"),
        "requests_used": calls,
        "datasets": counts,
        "errors": errors,
        "note": "Empty responses may reflect league coverage, timing, API plan limits, or missing data.",
    }
    save_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Exported {len(data)} raw response(s) and summary to: {output}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
