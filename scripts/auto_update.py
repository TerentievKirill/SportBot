#!/usr/bin/env python3
"""Small Docker-friendly periodic runner for news and sports calendars.

Each task has its own container so a slow RSS feed cannot delay a fixture sync.
Commands run one after another within their task, never overlapping themselves.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TIMEZONE = "Asia/Almaty"
DEFAULT_SCHEDULE_TIMES = "07:00,19:00"


def schedule_times(raw: str) -> tuple[tuple[int, int], ...]:
    result: set[tuple[int, int]] = set()
    for value in raw.split(","):
        parts = value.strip().split(":")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError("Expected HH:MM,HH:MM for schedule times")
        hour, minute = map(int, parts)
        if not 0 <= hour < 24 or not 0 <= minute < 60:
            raise ValueError("Schedule time out of range")
        result.add((hour, minute))
    if not result:
        raise ValueError("At least one daily schedule time is required")
    return tuple(sorted(result))


def next_news_run(now: datetime) -> datetime:
    utc = now.astimezone(timezone.utc)
    return utc.replace(minute=(utc.minute // 30) * 30, second=0,
                       microsecond=0) + timedelta(minutes=30)


def next_schedule_run(now: datetime, zone: ZoneInfo,
                      times: tuple[tuple[int, int], ...]) -> datetime:
    local = now.astimezone(zone)
    for day_offset in (0, 1):
        day = local.date() + timedelta(days=day_offset)
        for hour, minute in times:
            candidate = datetime(day.year, day.month, day.day,
                                 hour, minute, tzinfo=zone)
            if candidate > local:
                return candidate.astimezone(timezone.utc)
    raise AssertionError("No next schedule time found")


def task_command(task: str) -> list[str]:
    if task == "news":
        return [sys.executable, "-u", str(ROOT / "scripts/news_collector.py"),
                "sync", "--days", "14", "--max-pages", "20",
                "--min-hours", "0.45"]
    return [sys.executable, "-u", str(ROOT / "scripts/refresh_schedules.py")]


def main() -> int:
    parser = argparse.ArgumentParser(description="Automatic SportBot background updater")
    parser.add_argument("task", choices=("news", "schedules"))
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument("--plan", action="store_true", help="Show commands and timing only")
    args = parser.parse_args()
    try:
        zone = ZoneInfo(os.getenv("SPORTBOT_TIMEZONE", DEFAULT_TIMEZONE))
        times = schedule_times(os.getenv("SPORTBOT_SCHEDULE_TIMES", DEFAULT_SCHEDULE_TIMES))
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    command = task_command(args.task)
    if args.plan:
        now = datetime.now(timezone.utc)
        next_run = (next_news_run(now) if args.task == "news" else
                    next_schedule_run(now, zone, times))
        print("Command: " + subprocess.list2cmdline(command))
        print("Next scheduled start: " + next_run.astimezone(zone).isoformat())
        return 0

    print(f"Background updater started: {args.task}", flush=True)
    if args.task == "news" or args.once:
        due = datetime.now(timezone.utc)
    else:
        due = next_schedule_run(datetime.now(timezone.utc), zone, times)
    while True:
        remaining = (due - datetime.now(timezone.utc)).total_seconds()
        if remaining > 0:
            time.sleep(min(remaining, 60))
            continue
        print(f"[{datetime.now(timezone.utc).isoformat()}] START {args.task}", flush=True)
        result = subprocess.run(command, cwd=ROOT, check=False)
        print(f"[{datetime.now(timezone.utc).isoformat()}] END {args.task}: "
              f"exit={result.returncode}", flush=True)
        if args.once:
            return result.returncode
        now = datetime.now(timezone.utc)
        due = (next_news_run(now) if args.task == "news" else
               next_schedule_run(now, zone, times))


if __name__ == "__main__":
    raise SystemExit(main())
