#!/usr/bin/env python3
"""One command: quota-budgeted 14-day schedules, publisher news and samples.

No database reset, no SportsEvents24 calls, no per-team API search.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent


def main() -> int:
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    p=argparse.ArgumentParser(description="Complete broad schedule and news collection")
    p.add_argument("--from-date",default=date.today().isoformat())
    p.add_argument("--days",type=int,default=14)
    p.add_argument("--max-requests",type=int,default=90,
                   help="SportsAPI.app HTTP budget; other publishers have separate quotas")
    p.add_argument("--reserve-requests",type=int,default=5)
    p.add_argument("--max-pages-per-day",type=int,default=8)
    p.add_argument("--news-days",type=int,default=14)
    p.add_argument("--news-pages",type=int,default=500)
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if not (1<=args.days<=31 and args.news_days>=1 and args.news_pages>=0 and
            1<=args.max_pages_per_day<=100 and args.max_requests>=0 and
            0<=args.reserve_requests<=args.max_requests):
        p.error("Invalid collection limits")
    steps=[
        ("Schedule: SportsAPI.app bulk summary",[
            "scripts/collect_sportsapi_app.py","--max-requests",str(args.max_requests),
            "backfill","--from-date",args.from_date,"--days",str(args.days),
            "--max-pages-per-day",str(args.max_pages_per_day),
            "--reserve-requests",str(args.reserve_requests)]),
        ("Publisher news RSS and article downloads",[
            "scripts/news_collector.py","sync","--days",str(args.news_days),
            "--max-pages",str(args.news_pages)]),
        ("Coverage report",[
            "scripts/coverage_report.py","--from-date",args.from_date,
            "--days",str(args.days),"--news-days",str(args.news_days)]),
        ("Random samples for independent verification",[
            "scripts/sample_schedule.py","--from-date",args.from_date,
            "--days",str(args.days),"--per-sport","2"]),
        ("Database statistics",["scripts/catalog.py","stats"]),
    ]
    failed=[]
    print("Schedule period: "+args.from_date+", "+str(args.days)+" days",flush=True)
    print("SportsAPI.app request budget: "+str(args.max_requests)+
          " (reserve "+str(args.reserve_requests)+")",flush=True)
    for index,(label,command) in enumerate(steps,1):
        argv=[sys.executable,"-u",str(ROOT/command[0]),*command[1:]]
        print("\n["+str(index)+"/"+str(len(steps))+"] "+label,flush=True)
        if args.dry_run:
            print("  "+subprocess.list2cmdline(argv))
            continue
        result=subprocess.run(argv,cwd=ROOT,check=False)
        if result.returncode:
            print("  STEP ERROR: exit code "+str(result.returncode),flush=True)
            failed.append(label)
    if args.dry_run:
        print("Dry-run: nothing executed.")
        return 0
    print("\nCollection finished. Failed stages: "+
          (", ".join(failed) if failed else "none"),flush=True)
    return 1 if failed else 0


if __name__=="__main__":
    raise SystemExit(main())
