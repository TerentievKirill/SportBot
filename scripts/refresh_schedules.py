#!/usr/bin/env python3
"""Refresh the near-term calendar without refilling all fourteen days.

SportsAPI.app has a small daily quota.  Each run refreshes today/tomorrow,
rotates one middle date, and extends the far edge of the two-week window.
The initial full load is still handled by fill_database.py.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from probe_api_sports import load_local_env

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Step:
    label: str
    key: str
    command: tuple[str, ...]


def dates_to_refresh(now: datetime) -> tuple[date, date, date]:
    """Return start, rotating middle date and last date in a 14-day horizon."""
    today = now.astimezone(timezone.utc).date()
    # Different middle dates in the morning/evening, across UTC date changes.
    slot = 0 if now.astimezone(timezone.utc).hour < 12 else 1
    middle_offset = 3 + ((today.toordinal() * 2 + slot) % 10)
    return today, today + timedelta(days=middle_offset), today + timedelta(days=13)


def build_steps(now: datetime, *, near_budget: int = 20,
                middle_budget: int = 5, edge_budget: int = 5,
                sportapi_budget: int = 6, api_sports_budget: int = 4,
                reserve: int = 10) -> list[Step]:
    today, middle, edge = dates_to_refresh(now)
    steps = []

    if near_budget:
        steps.append(Step("SportsAPI.app: refresh today and tomorrow", "SPORTSAPI_APP_KEY", (
            "scripts/collect_sportsapi_app.py", "--max-requests", str(near_budget),
            "--force", "backfill", "--from-date", today.isoformat(),
            "--days", "2", "--max-pages-per-day", "2",
            "--reserve-requests", str(min(reserve, near_budget)),
            "--report-path", "outputs/refresh_schedule_near.json")))
    for label, day, budget, report in (
        ("middle", middle, middle_budget, "outputs/refresh_schedule_middle.json"),
        ("edge", edge, edge_budget, "outputs/refresh_schedule_edge.json"),
    ):
        if budget:
            steps.append(Step(f"SportsAPI.app: {label} date {day}", "SPORTSAPI_APP_KEY", (
                "scripts/collect_sportsapi_app.py", "--max-requests", str(budget),
                "backfill", "--from-date", day.isoformat(),
                "--days", "1", "--max-pages-per-day", "1",
                "--reserve-requests", str(min(reserve, budget)),
                "--report-path", report)))
    if sportapi_budget:
        steps.append(Step("SportAPI.ai: refresh today and tomorrow", "SPORTAPI_KEY", (
            "scripts/sync_data.py", "--provider", "sportapi",
            "--max-requests", str(sportapi_budget), "--delay", "7",
            "range", "--from-date", today.isoformat(), "--days", "2",
            "--sports", "football", "hockey", "basketball", "--refresh")))
    if api_sports_budget:
        steps.append(Step("API-Sports: refresh today's fixtures", "API_SPORTS_KEY", (
            "scripts/sync_data.py", "--provider", "api-sports",
            "--max-requests", str(api_sports_budget), "--delay", "7",
            "day", "--date", today.isoformat(), "--sports",
            "football", "hockey", "basketball", "volleyball", "--refresh")))
    return steps


def main() -> int:
    parser = argparse.ArgumentParser(description="Quota-aware twice-daily schedule update")
    parser.add_argument("--near-requests", type=int, default=20)
    parser.add_argument("--middle-requests", type=int, default=5)
    parser.add_argument("--edge-requests", type=int, default=5)
    parser.add_argument("--sportapi-requests", type=int, default=6)
    parser.add_argument("--api-sports-requests", type=int, default=4)
    parser.add_argument("--reserve-requests", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    budgets = (args.near_requests, args.middle_requests, args.edge_requests,
               args.sportapi_requests, args.api_sports_requests)
    if any(value < 0 for value in budgets) or not 0 <= args.reserve_requests <= 100:
        parser.error("Request budgets and reserve must be non-negative")
    load_local_env()
    steps = build_steps(datetime.now(timezone.utc),
                        near_budget=args.near_requests,
                        middle_budget=args.middle_requests,
                        edge_budget=args.edge_requests,
                        sportapi_budget=args.sportapi_requests,
                        api_sports_budget=args.api_sports_requests,
                        reserve=args.reserve_requests)
    print("Calendar update: near + rotating middle + 14-day edge", flush=True)
    failed = []
    for step in steps:
        command = [sys.executable, "-u", str(ROOT / step.command[0]), *step.command[1:]]
        print(f"  {step.label}", flush=True)
        if args.dry_run:
            print("    " + subprocess.list2cmdline(command), flush=True)
            continue
        credential = os.environ.get(step.key, "").strip()
        if not credential or credential.startswith("your_"):
            print(f"    SKIP: {step.key} not configured", flush=True)
            continue
        result = subprocess.run(command, cwd=ROOT, check=False)
        if result.returncode:
            failed.append(step.label)
            print(f"    FAILED: exit code {result.returncode}", flush=True)
    if failed:
        print("Failed schedule stages: " + ", ".join(failed), file=sys.stderr)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
