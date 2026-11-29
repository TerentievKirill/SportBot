#!/usr/bin/env python3
"""Small read-only API-Sports fixture availability probe.

Usage (Windows PowerShell or CMD):
  Copy .env.example to .env, paste your API key, then run:
  python scripts/probe_api_sports.py --date 2026-11-29

No credentials or raw responses are written to disk.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SPORTS = {
    "football": ("https://v3.football.api-sports.io", "/fixtures"),
    "hockey": ("https://v1.hockey.api-sports.io", "/games"),
    "basketball": ("https://v1.basketball.api-sports.io", "/games"),
    "volleyball": ("https://v1.volleyball.api-sports.io", "/games"),
}


def load_local_env() -> None:
    """Read simple KEY=value entries from project-root .env without dependencies."""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#") or "=" not in entry:
            continue
        name, value = entry.split("=", 1)
        name = name.strip()
        value = value.strip().strip("\\\"").strip("\'")
        if name and name not in os.environ:
            os.environ[name] = value


def probe(sport: str, day: str, api_key: str, timeout: int) -> dict:
    base, path = SPORTS[sport]
    url = f"{base}{path}?{urlencode({'date': day})}"
    request = Request(
        url,
        headers={"x-apisports-key": api_key, "accept": "application/json", "user-agent": "SportBotResearch/0.1"},
    )
    with urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    events = payload.get("response", [])
    if not isinstance(events, list):
        events = []
    return {
        "sport": sport,
        "date": day,
        "reported_results": payload.get("results"),
        "sample_count": len(events),
        "first_events": [
            {
                "id": event.get("fixture", {}).get("id") if sport == "football" else event.get("id"),
                "league": (event.get("league") or {}).get("name"),
                "teams": [
                    (event.get("teams") or {}).get("home", {}).get("name"),
                    (event.get("teams") or {}).get("away", {}).get("name"),
                ],
            }
            for event in events[:3]
        ],
        "api_errors": payload.get("errors"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=date.today().isoformat(), help="YYYY-MM-DD (UTC)")
    parser.add_argument("--sport", choices=[*SPORTS, "all"], default="all")
    parser.add_argument("--timeout", type=int, default=15)
    args = parser.parse_args()

    try:
        date.fromisoformat(args.date)
    except ValueError:
        parser.error("--date must be in YYYY-MM-DD format")

    load_local_env()
    key = os.environ.get("API_SPORTS_KEY")
    if not key:
        print("Missing API_SPORTS_KEY environment variable", file=sys.stderr)
        return 2

    failed = False
    for sport in (SPORTS if args.sport == "all" else [args.sport]):
        try:
            result = probe(sport, args.date, key, args.timeout)
            if result["api_errors"]:
                failed = True
            print(json.dumps(result, ensure_ascii=False, indent=2))
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            failed = True
            print(json.dumps({"sport": sport, "error": str(exc)}, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
