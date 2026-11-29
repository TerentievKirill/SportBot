#!/usr/bin/env python3
"""Discover league IDs using ONE /leagues call per selected sport.

Run:
  python scripts/discover_leagues.py --sport all
  python scripts/discover_leagues.py --sport football --refresh

The first run caches responses locally in data/raw/ (gitignored).
Subsequent runs reuse cache until --refresh is specified.
This script proposes matches; always verify ambiguous league names before using IDs.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from probe_api_sports import SPORTS, load_local_env
import os

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "raw"
# Key words are intentionally broad. Inspect country + league name before approval.
TARGETS = {
    "football": {
        "England": ["premier league", "championship", "league one", "league 1"],
        "Germany": ["bundesliga", "2. bundesliga"],
        "Spain": ["la liga", "primera", "segunda"],
        "Italy": ["serie a", "serie b"],
        "Netherlands": ["eredivisie"],
        "France": ["ligue 1", "ligue 2"],
        "Portugal": ["primeira liga"],
        "Turkey": ["süper lig", "super lig"],
        "Saudi-Arabia": ["pro league", "premier league"],
        "Russia": ["premier league"],
        "Switzerland": ["super league"],
        "USA": ["major league soccer", "mls"],
        "*": ["uefa champions league", "uefa europa league", "uefa europa conference league",
              "uefa nations league", "world cup", "euro championship", "asian cup", "africa cup",
              "copa america"],
    },
    "hockey": {
        "USA": ["nhl", "ahl"],
        "Canada": ["nhl", "ahl"],
        "Russia": ["khl"],
        "*": ["world championship", "olympic", "euro hockey"],
    },
    "basketball": {
        "USA": ["nba"],
        "Spain": ["acb", "liga endesa"],
        "Italy": ["lega a", "serie a"],
        "Russia": ["vtb", "super league"],
        "Turkey": ["super lig", "basketbol super"],
        "France": ["betclic", "pro a", "elite"],
        "Australia": ["nbl"],
        "*": ["euroleague", "eurocup", "champions league", "world cup", "olympic", "eurobasket",
              "afrobasket", "asiacup"],
    },
    "volleyball": {
        "Russia": ["superliga", "super league"],
        "Poland": ["plusliga", "tauron liga"],
        "Germany": ["bundesliga"],
        "Turkey": ["sultanlar", "efeler"],
        "Brazil": ["superliga"],
        "Argentina": ["lva", "liga argentina"],
        "Japan": ["sv.league", "v.league"],
        "South-Korea": ["v-league"],
        "France": ["ligue a", "ligue am", "ligue af"],
        "Spain": ["superliga"],
        "*": ["nations league", "world championship", "olympic", "european championship",
              "asian championship", "challenger cup", "cev cup", "champions league"],
    },
}


def normalize(value: str) -> str:
    return " ".join(value.casefold().replace("-", " ").replace("_", " ").split())


def league_info(sport: str, item: dict) -> dict:
    # Football: {"league": {...}, "country": {...}, "seasons": [...]}
    # Other sports: flat objects with name/country and possibly seasons/coverage.
    obj = item.get("league", item)
    country_obj = item.get("country", obj.get("country", ""))
    if isinstance(country_obj, dict):
        country = country_obj.get("name", "")
    else:
        country = str(country_obj or "")
    name = str(obj.get("name", ""))
    seasons = item.get("seasons", obj.get("seasons", []))
    if isinstance(seasons, dict):
        seasons = list(seasons)
    return {"id": obj.get("id"), "name": name, "country": country, "seasons": seasons}


def candidates(sport: str, entries: list[dict]) -> list[dict]:
    result = []
    for raw in entries:
        item = league_info(sport, raw)
        name, country = normalize(item["name"]), normalize(item["country"])
        for expected_country, words in TARGETS[sport].items():
            country_match = expected_country == "*" or normalize(expected_country) == country
            if not country_match:
                continue
            if any(normalize(word) in name for word in words):
                result.append(item)
                break
    return sorted(result, key=lambda x: (x["country"], x["name"]))


def get_catalog(sport: str, key: str, refresh: bool) -> tuple[list[dict], bool]:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"leagues_{sport}.json"
    if path.exists() and not refresh:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload["response"], True
    url = f"{SPORTS[sport][0]}/leagues"
    req = Request(url, headers={"x-apisports-key": key, "accept": "application/json"})
    with urlopen(req, timeout=30) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise RuntimeError(f"API errors: {payload['errors']}")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload.get("response", []), False


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--sport", choices=["all", *SPORTS], default="all")
    p.add_argument("--refresh", action="store_true", help="Ignore local cache: spend 1 API call per sport")
    args = p.parse_args()
    load_local_env()
    key = os.environ.get("API_SPORTS_KEY")
    if not key:
        p.error("Put API_SPORTS_KEY in project-root .env")
    sports = list(SPORTS) if args.sport == "all" else [args.sport]
    failed = False
    for sport in sports:
        try:
            leagues, cached = get_catalog(sport, key, args.refresh)
            found = candidates(sport, leagues)
            print(f"\n{sport.upper()}: {len(leagues)} leagues, {len(found)} candidates "
                  f"({'CACHE, 0 requests' if cached else 'API, 1 request'})")
            for item in found:
                print(f"  [{item['id']}] {item['country']} / {item['name']}")
        except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
            failed = True
            print(f"{sport}: ERROR {exc}")
    print("\nReview candidate names and country manually. This is not a verified allowlist.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
