#!/usr/bin/env python3
"""Reproducible random fixtures for manual verification after a schedule sweep.

This never calls external services; it prints source IDs and known news links.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPORTS = ("football", "hockey", "basketball", "volleyball", "tennis")


def sample(db: sqlite3.Connection, from_date: date, days: int,
           per_sport: int, seed: int) -> list[dict]:
    rng=random.Random(seed)
    end=(from_date+timedelta(days=days)).isoformat()
    report=[]
    for sport in SPORTS:
        rows=[dict(row) for row in db.execute("""
            SELECT m.id,m.sport,m.kickoff_utc,m.status,
                   c.name AS competition,
                   MAX(CASE WHEN p.position=1 THEN COALESCE(t.name,pl.name) END) AS home,
                   MAX(CASE WHEN p.position=2 THEN COALESCE(t.name,pl.name) END) AS away,
                   GROUP_CONCAT(DISTINCT x.provider || ':' || x.external_id) AS external_ids
            FROM canonical_matches m
            LEFT JOIN competitions c ON c.id=m.competition_id
            JOIN match_external_ids x ON x.match_id=m.id
            LEFT JOIN match_participants p ON p.match_id=m.id
            LEFT JOIN teams t ON t.id=p.team_id
            LEFT JOIN players pl ON pl.id=p.player_id
            WHERE m.sport=? AND substr(m.kickoff_utc,1,10)>=?
                  AND substr(m.kickoff_utc,1,10)<?
            GROUP BY m.id
            HAVING home IS NOT NULL AND away IS NOT NULL
        """,(sport,from_date.isoformat(),end))]
        selected=rng.sample(rows,min(per_sport,len(rows)))
        report.extend(selected)
    return report


def main() -> int:
    p=argparse.ArgumentParser(description="Random offline schedule verification samples")
    p.add_argument("--db",default=str(ROOT/"data"/"sportbot.sqlite3"))
    p.add_argument("--from-date",default=date.today().isoformat())
    p.add_argument("--days",type=int,default=14)
    p.add_argument("--per-sport",type=int,default=2)
    p.add_argument("--seed",type=int,default=20261130)
    p.add_argument("--output",default=str(ROOT/"outputs"/"schedule_samples.json"))
    args=p.parse_args()
    if args.days<1 or args.per_sport<1:
        p.error("days and per-sport must be positive")
    source=Path(args.db)
    if not source.exists():
        p.error("Database missing: "+str(source))
    with sqlite3.connect(source) as db:
        db.row_factory=sqlite3.Row
        results=sample(db,date.fromisoformat(args.from_date),args.days,
                       args.per_sport,args.seed)
    out=Path(args.output)
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(results,ensure_ascii=False,indent=2))
    print("Sampled "+str(len(results))+" events. Report: "+str(out))
    print("These are stored records; compare against independent sources manually.")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
