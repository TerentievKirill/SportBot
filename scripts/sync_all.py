#!/usr/bin/env python3
"""One controlled multi-source research sweep: 7-day schedule + 14-day news.

Defaults cover all currently supported sports and the client's main countries.
Tennis discovery and on-demand gap filling use collect_sportsapi_app.py separately.
Use --dry-run to see exact requests before spending quota.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent

COUNTRIES = {
    "football": ["GB","DE","ES","IT","NL","FR","PT","TR","SA","RU","CH","US"],
    "hockey": ["US","RU"],
    "basketball": ["US","ES","IT","RU","TR","FR","AU"],
    "volleyball": ["RU","PL","DE","TR","BR","AR","JP","KR","FR","ES"],
}


def build_steps(start: date, days: int, news_days: int, news_pages: int,
                se24_limit: int, skip_se24: bool) -> list[tuple[str,list[str],bool]]:
    until=start+timedelta(days=days)
    end=until.isoformat()
    steps: list[tuple[str,list[str],bool]] = []
    steps.append((
        "SportAPI.ai: 7-day football, hockey, basketball",
        ["scripts/sync_data.py","--provider","sportapi",
         "--max-requests",str(days*3+1),"--delay","7",
         "range","--from-date",start.isoformat(),"--days",str(days),
         "--sports","football","hockey","basketball"],False))
    steps.append((
        "API-Sports: daily football, hockey, basketball, volleyball",
        ["scripts/sync_data.py","--provider","api-sports",
         "--max-requests","4","--delay","7","day",
         "--date",start.isoformat(),"--sports",
         "football","hockey","basketball","volleyball"],False))
    if not skip_se24:
        selected=0
        for sport,countries in COUNTRIES.items():
            for country in countries:
                if selected>=se24_limit:
                    break
                steps.append((
                    "SportsEvents24: "+sport+" / "+country,
                    ["scripts/collect_sportsevents24.py","events",
                     "--country",country,"--sport",sport,
                     "--from-date",start.isoformat(),"--to-date",end,
                     "--max-pages","1"],True))
                selected+=1
            if selected>=se24_limit:
                break
    steps.append((
        "Publisher RSS: "+str(news_days)+" days of news across configured sports",
        ["scripts/news_collector.py","sync",
         "--days",str(news_days),"--max-pages",str(news_pages)],False))
    steps.append(("Actual 7-day/14-day coverage",[
        "scripts/coverage_report.py","--from-date",start.isoformat(),
        "--days",str(days),"--news-days",str(news_days)],False))
    steps.append(("Catalog statistics",["scripts/catalog.py","stats"],False))
    return steps


def main() -> int:
    # Windows default code pages may not encode foreign sports names.
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr,"reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    p=argparse.ArgumentParser(description="Controlled all-sports collection experiment")
    p.add_argument("--from-date",default=date.today().isoformat())
    p.add_argument("--days",type=int,default=7)
    p.add_argument("--news-days",type=int,default=14)
    p.add_argument("--news-pages",type=int,default=80)
    p.add_argument("--se24-limit",type=int,default=0,
                   help="SportsEvents24 requests (default 0: observed free monthly row quota exhausted)")
    p.add_argument("--se24-delay",type=float,default=7.5,
                   help="Seconds between SportsEvents24 requests (limit: 10/min/IP)")
    p.add_argument("--skip-se24",action="store_true")
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if not 1<=args.days<=14 or not 1<=args.news_days<=90:
        p.error("--days must be 1..14 and --news-days must be 1..90")
    if not 0<=args.se24_limit<=31 or args.news_pages<0 or args.se24_delay<6.5:
        p.error("Invalid request limits")
    start=date.fromisoformat(args.from_date)
    steps=build_steps(start,args.days,args.news_days,args.news_pages,
                      args.se24_limit,args.skip_se24)
    print("Date range: "+str(start)+" through "+str(start+timedelta(days=args.days-1)))
    print("News lookback: "+str(args.news_days)+" days")
    print("Total subprocess steps: "+str(len(steps)))
    print("Tennis: use collect_sportsapi_app.py seed/gaps separately; not part of this sweep.")
    results=[]
    stop_se24=False
    last_se24_started=None
    for i,(label,argv,is_se24) in enumerate(steps,1):
        # Unbuffered child process + streamed combined output: users can see
        # each API call while it happens instead of waiting minutes per step.
        command=[sys.executable,"-u",str(ROOT/argv[0]),*argv[1:]]
        print("\n["+str(i)+"/"+str(len(steps))+"] "+label,flush=True)
        if args.dry_run:
            print("  "+subprocess.list2cmdline(command),flush=True)
            continue
        if is_se24 and stop_se24:
            print("  SKIPPED after previous SportsEvents24 quota/auth error.",flush=True)
            results.append({"step":label,"status":"skipped_after_provider_error"})
            continue
        if is_se24:
            if last_se24_started is not None:
                waiting=max(0.0,args.se24_delay-(time.monotonic()-last_se24_started))
                if waiting>0:
                    print("  Rate-limit pause: "+str(round(waiting,1))+"s",flush=True)
                    time.sleep(waiting)
            last_se24_started=time.monotonic()
        started=time.monotonic()
        output_parts=[]
        with subprocess.Popen(command,cwd=ROOT,stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,text=True,
                              encoding="utf-8",errors="replace",bufsize=1,
                              env={**os.environ,"PYTHONIOENCODING":"utf-8:replace"}) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                print(line,end="",flush=True)
                if is_se24:
                    output_parts.append(line)
            exit_code=proc.wait()
        duration=round(time.monotonic()-started,1)
        results.append({"step":label,"exit_code":exit_code,
                        "duration_seconds":duration})
        print("  STEP "+("OK" if exit_code==0 else "FAILED")+
              " ("+str(duration)+"s)",flush=True)
        if is_se24 and exit_code:
            message="".join(output_parts).lower()
            if any(token in message for token in ("429","403","401")):
                stop_se24=True
                print("  Stopping SportsEvents24 after quota/auth error.",flush=True)
    if args.dry_run:
        print("\nDry-run only: no API calls or database changes.")
        return 0
    path=ROOT/"outputs"/"all_sports_sync_report.json"
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps({
        "from_date":start.isoformat(),"days":args.days,
        "news_days":args.news_days,"results":results,
        "known_gaps":["Tennis schedule not connected",
                      "SportsEvents24 results can be truncated at 100 per country",
                      "RSS may not contain full 14-day archive"],
    },ensure_ascii=False,indent=2),encoding="utf-8")
    print("\nReport saved: "+str(path))
    failed=[r for r in results if r.get("exit_code",0)!=0]
    print("Subprocess errors: "+str(len(failed)))
    return 1 if failed else 0


if __name__=="__main__":
    raise SystemExit(main())
