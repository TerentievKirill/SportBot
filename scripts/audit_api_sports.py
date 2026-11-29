#!/usr/bin/env python3
"""Broad API-Sports coverage audit with a hard request budget and JSON exports.

  python scripts/audit_api_sports.py --date 2026-11-29
  python scripts/audit_api_sports.py --date 2026-11-29 --sports football --fixture-id 1492471
  python scripts/audit_api_sports.py --date 2026-11-29 --max-requests 35

API access is read-only. All responses (including API errors) go to ignored outputs/.
No calls happen without the user's explicit execution of this script.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from probe_api_sports import SPORTS, load_local_env

ROOT = Path(__file__).resolve().parent.parent
FINISHED = {"FT", "AET", "PEN"}


def dump(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    p = argparse.ArgumentParser(description="Audit API-Sports coverage and export all raw responses")
    p.add_argument("--date", default=date.today().isoformat(), help="YYYY-MM-DD, date of available fixtures")
    p.add_argument("--sports", nargs="+", choices=list(SPORTS), default=list(SPORTS))
    p.add_argument("--fixture-id", type=int, help="Use this football fixture instead of selecting from day")
    p.add_argument("--max-requests", type=int, default=35, help="Hard limit including failed API requests (default 35)")
    p.add_argument("--output-dir", default=str(ROOT / "outputs"))
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--delay", type=float, default=7.0, help="Minimum seconds between requests to the same sport (default 7)")
    p.add_argument("--match-status", choices=["finished", "upcoming", "any"], default="finished",
                   help="Prefer completed games or future games (default finished)")
    p.add_argument("--skip-odds", action="store_true", help="Skip odds to save requests")
    args = p.parse_args()
    try:
        date.fromisoformat(args.date)
    except ValueError:
        p.error("--date must be YYYY-MM-DD")
    if not 1 <= args.max_requests <= 100:
        p.error("--max-requests must be 1..100")
    if args.delay < 0:
        p.error("--delay must be non-negative")
    load_local_env()
    key = os.environ.get("API_SPORTS_KEY")
    if not key:
        print("Missing API_SPORTS_KEY in project .env", file=sys.stderr)
        return 2

    config_path = ROOT / "config" / "target_competitions.json"
    target_ids: dict[str, set[int]] = {}
    if config_path.exists():
        config = json.loads(config_path.read_text(encoding="utf-8"))
        for sport, entries in config.get("sports", {}).items():
            target_ids[sport] = {
                entry["api_sports_id"] for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("api_sports_id"), int)
            }

    run_dir = Path(args.output_dir) / f"audit_{args.date}"
    # Keep previous audit intact; repeated runs use different suffixes.
    n = 2
    base_dir = run_dir
    while run_dir.exists():
        run_dir = Path(str(base_dir) + f"_{n}")
        n += 1
    run_dir.mkdir(parents=True)
    report: dict = {
        "date": args.date, "budget": args.max_requests, "requests_used": 0,
        "match_status": args.match_status, "delay": args.delay,
        "sports": {}, "calls": [], "comparisons": {}, "rate_limits": {},
    }
    last_request_at: dict[str, float] = {}
    blocked_sports: set[str] = set()
    saved_responses: dict[str, dict[str, dict]] = {}

    def call(sport: str, label: str, endpoint: str, params: dict) -> dict | None:
        if report["requests_used"] >= args.max_requests:
            print("Budget reached: skipping remaining requests")
            return None
        if sport in blocked_sports:
            print(f"  Skipping {sport}/{label} after HTTP 429; retry in a later run")
            return None
        elapsed = time.monotonic() - last_request_at.get(sport, -1e10)
        if elapsed < args.delay:
            time.sleep(args.delay - elapsed)
        last_request_at[sport] = time.monotonic()
        report["requests_used"] += 1
        count = report["requests_used"]
        base, _ = SPORTS[sport]
        url = base + endpoint + "?" + urlencode(params)
        entry = {"number": count, "sport": sport, "name": label, "endpoint": endpoint, "params": params}
        print(f"[{count}/{args.max_requests}] {sport}/{label}", flush=True)
        try:
            req = Request(url, headers={
                "x-apisports-key": key,
                "accept": "application/json",
                "user-agent": "SportBotResearch/0.1",
            })
            with urlopen(req, timeout=args.timeout) as resp:
                payload = json.load(resp)
                headers = resp.headers
                report["rate_limits"][sport] = {
                    "daily_limit": headers.get("x-ratelimit-requests-limit"),
                    "daily_remaining": headers.get("x-ratelimit-requests-remaining"),
                    "minute_limit": headers.get("x-ratelimit-limit"),
                    "minute_remaining": headers.get("x-ratelimit-remaining"),
                }
            saved_responses.setdefault(sport, {})[label] = payload
            entry["results"] = payload.get("results")
            entry["errors"] = payload.get("errors") or None
            response = payload.get("response")
            entry["items"] = len(response) if isinstance(response, list) else None
            entry["nonempty"] = bool(response)
            dump(run_dir / sport / f"{count:02d}_{label}.json", payload)
            if payload.get("errors"):
                entry["status"] = "api_error"
            elif response:
                entry["status"] = "data"
            else:
                entry["status"] = "empty"
            return payload if not payload.get("errors") else None
        except HTTPError as exc:
            entry["status"] = "rate_limited" if exc.code == 429 else "http_error"
            entry["errors"] = f"HTTP {exc.code}: {exc.reason}"
            if exc.code == 429:
                blocked_sports.add(sport)
                entry["retry_after"] = exc.headers.get("Retry-After")
                print(f"  Rate limit reached for {sport}; stopping its requests to avoid a ban")
            dump(run_dir / sport / f"{count:02d}_{label}_error.json", entry)
            return None
        except (URLError, TimeoutError, ValueError, OSError) as exc:
            entry["status"] = "http_error"
            entry["errors"] = str(exc)
            dump(run_dir / sport / f"{count:02d}_{label}_error.json", entry)
            return None
        finally:
            report["calls"].append(entry)
            dump(run_dir / "report.json", report)

    def first_match(sport: str) -> dict | None:
        _, path = SPORTS[sport]
        payload = call(sport, "day_schedule", path, {"date": args.date})
        if not payload:
            return None
        events = payload.get("response") or []
        acceptable = [
            e for e in events if (e.get("league") or {}).get("id") in target_ids.get(sport, set())
        ]
        if not acceptable:
            print(f"  No target league match; using an arbitrary {sport} fixture for endpoint coverage")
        options = acceptable or events
        def is_finished(event: dict) -> bool:
            if sport == "football":
                short = ((event.get("fixture") or {}).get("status") or {}).get("short")
            else:
                short = (event.get("status") or {}).get("short")
            return short in FINISHED
        if args.match_status != "any":
            filtered = [e for e in options if is_finished(e) == (args.match_status == "finished")]
            if filtered:
                options = filtered
            else:
                print(f"  No {args.match_status} match among candidates; using first available")
        return options[0] if options else None

    for sport in args.sports:
        if report["requests_used"] >= args.max_requests:
            break
        print(f"=== {sport.upper()} ===")
        selected = None if sport == "football" and args.fixture_id else first_match(sport)
        if sport == "football":
            fixture_id = args.fixture_id or ((selected or {}).get("fixture") or {}).get("id")
            if not fixture_id:
                print("  No football fixture to inspect")
                continue
            fixture_result = call(sport, "fixture", "/fixtures", {"id": fixture_id})
            fixture = (fixture_result or {}).get("response") or []
            fixture = fixture[0] if fixture else selected or {}
            teams = fixture.get("teams") or {}
            league = fixture.get("league") or {}
            home_id = (teams.get("home") or {}).get("id")
            away_id = (teams.get("away") or {}).get("id")
            league_id = league.get("id")
            season = league.get("season")
            report["sports"][sport] = {
                "fixture_id": fixture_id,
                "league": league.get("name"),
                "season": season,
                "home": (teams.get("home") or {}).get("name"),
                "away": (teams.get("away") or {}).get("name"),
            }
            steps = [
                ("statistics", "/fixtures/statistics", {"fixture": fixture_id}),
                ("statistics_halves", "/fixtures/statistics", {"fixture": fixture_id, "half": "true"}),
                ("events", "/fixtures/events", {"fixture": fixture_id}),
                ("lineups", "/fixtures/lineups", {"fixture": fixture_id}),
                ("players", "/fixtures/players", {"fixture": fixture_id}),
                ("injuries", "/injuries", {"fixture": fixture_id}),
                ("predictions", "/predictions", {"fixture": fixture_id}),
                ("odds", "/odds", {"fixture": fixture_id}),
            ]
            if home_id and away_id:
                steps.append(("head_to_head", "/fixtures/headtohead", {"h2h": f"{home_id}-{away_id}"}))
            if league_id and season:
                steps.append(("standings", "/standings", {"league": league_id, "season": season}))
                if home_id:
                    steps.append(("home_team_stats", "/teams/statistics", {"league": league_id, "season": season, "team": home_id}))
                if away_id:
                    steps.append(("away_team_stats", "/teams/statistics", {"league": league_id, "season": season, "team": away_id}))
            if home_id:
                steps.append(("home_squad", "/players/squads", {"team": home_id}))
            if away_id:
                steps.append(("away_squad", "/players/squads", {"team": away_id}))
            for label, endpoint, params in steps:
                if report["requests_used"] >= args.max_requests:
                    break
                if args.skip_odds and label == "odds":
                    continue
                call(sport, label, endpoint, params)
            main_fixture = ((fixture_result or {}).get("response") or [{}])[0]
            nested_map = {
                "events": "events", "lineups": "lineups",
                "statistics": "statistics", "players": "players",
            }
            comparisons = {}
            for label, field in nested_map.items():
                embedded = main_fixture.get(field)
                separate = (saved_responses.get("football", {}).get(label) or {}).get("response")
                if embedded is not None and separate is not None:
                    comparisons[label] = {
                        "same": embedded == separate,
                        "embedded_items": len(embedded) if isinstance(embedded, list) else None,
                        "separate_items": len(separate) if isinstance(separate, list) else None,
                    }
            report["comparisons"]["football_fixture_embedded_vs_separate"] = comparisons
        else:
            if not selected:
                print(f"  No {sport} fixture found")
                continue
            game_id = selected.get("id")
            league = selected.get("league") or {}
            season = selected.get("season")
            if isinstance(season, dict):
                season = season.get("year")
            teams = selected.get("teams") or {}
            home = teams.get("home") or {}
            away = teams.get("away") or {}
            report["sports"][sport] = {
                "game_id": game_id, "league": league.get("name"), "season": season,
                "home": home.get("name"), "away": away.get("name"),
            }
            if not game_id:
                continue
            steps = [("game", "/games", {"id": game_id})]
            if sport == "basketball":
                steps += [
                    ("game_team_stats", "/games/statistics/teams", {"id": game_id}),
                    ("game_player_stats", "/games/statistics/players", {"id": game_id}),
                ]
            if league.get("id") and season:
                steps.append(("standings", "/standings", {"league": league["id"], "season": season}))
            steps.append(("odds", "/odds", {"game": game_id}))
            for label, endpoint, params in steps:
                if report["requests_used"] >= args.max_requests:
                    break
                if args.skip_odds and label == "odds":
                    continue
                call(sport, label, endpoint, params)

    report["finished"] = True
    dump(run_dir / "report.json", report)
    print("\nSummary:")
    for item in report["calls"]:
        print(f"  {item['number']:02d} {item['sport']:10} {item['name']:20} "
              f"{item['status']:10} items={item.get('items')} "
              f"{str(item.get('errors') or '')[:110]}")
    print("API limits from response headers:")
    print(json.dumps(report["rate_limits"], ensure_ascii=False, indent=2))
    if report["comparisons"]:
        print("Embedded fixture data comparison:")
        print(json.dumps(report["comparisons"], ensure_ascii=False, indent=2))
    print(f"Requests used: {report['requests_used']} / {args.max_requests}")
    print(f"Everything exported to: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
