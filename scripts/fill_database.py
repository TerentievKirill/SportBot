#!/usr/bin/env python3
"""One clean load: requested tournaments only, verified IDs and publisher news.

Does not reset the database. Rebuild separately with reset_database.py --discard.
No SportsEvents24 or individual-team search requests.
"""
from __future__ import annotations

import argparse
import os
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
    p.add_argument("--sportapi-requests",type=int,default=45,
                   help="SportAPI.ai requests for 14-day football/hockey/basketball")
    p.add_argument("--api-sports-requests",type=int,default=4,
                   help="API-Sports calls for current-day 4 sports")
    p.add_argument("--skip-sportapi",action="store_true")
    p.add_argument("--skip-api-sports",action="store_true")
    p.add_argument("--news-days",type=int,default=14)
    p.add_argument("--news-pages",type=int,default=500)
    p.add_argument("--report",action="store_true",
                   help="Optional verbose coverage and random sample reports")
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if not (1<=args.days<=31 and args.news_days>=1 and args.news_pages>=0 and
            1<=args.max_pages_per_day<=100 and args.max_requests>=0 and
            0<=args.reserve_requests<=args.max_requests and
            args.sportapi_requests>=0 and args.api_sports_requests>=0):
        p.error("Invalid collection limits")
    from probe_api_sports import load_local_env
    load_local_env()
    steps=[]
    if not args.skip_sportapi and args.sportapi_requests:
        if args.dry_run or os.getenv("SPORTAPI_KEY"):
            steps.append(("Schedule: SportAPI.ai, 14-day football/hockey/basketball",[
                "scripts/sync_data.py","--provider","sportapi","--max-requests",
                str(args.sportapi_requests),"range","--from-date",args.from_date,
                "--days",str(args.days),"--sports","football","hockey","basketball"]))
        else:
            print("Skipping SportAPI.ai (SPORTAPI_KEY not configured)",flush=True)
    steps.append(("Schedule: SportsAPI.app requested competitions (all five sports)",[
            "scripts/collect_sportsapi_app.py","--max-requests",str(args.max_requests),
            "backfill","--from-date",args.from_date,"--days",str(args.days),
            "--max-pages-per-day",str(args.max_pages_per_day),
            "--reserve-requests",str(args.reserve_requests)]))
    if not args.skip_api_sports and args.api_sports_requests:
        if args.dry_run or os.getenv("API_SPORTS_KEY"):
            steps.append(("Schedule: API-Sports current day",[
                "scripts/sync_data.py","--provider","api-sports","--max-requests",
                str(args.api_sports_requests),"day","--date",args.from_date,
                "--sports","football","hockey","basketball","volleyball"]))
        else:
            print("Skipping API-Sports (API_SPORTS_KEY not configured)",flush=True)
    steps.extend([("Publisher news RSS and article downloads",[
            "scripts/news_collector.py","sync","--days",str(args.news_days),
            "--max-pages",str(args.news_pages)]),
        ("Database statistics",["scripts/catalog.py","stats"]),])
    if args.report:
        steps.extend([
            ("Coverage report",["scripts/coverage_report.py","--from-date",args.from_date,
                               "--days",str(args.days),"--news-days",str(args.news_days)]),
            ("Random samples",["scripts/sample_schedule.py","--from-date",args.from_date,
                               "--days",str(args.days),"--per-sport","2"]),
        ])
    failed=[]
    print("Schedule period: "+args.from_date+", "+str(args.days)+" days",flush=True)
    print("SportsAPI.app request budget: "+str(args.max_requests)+
          " (reserve "+str(args.reserve_requests)+")",flush=True)
    print("Only customer-requested competitions enter the canonical catalog.",flush=True)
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
