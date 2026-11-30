#!/usr/bin/env python3
"""Inspect actual 7-day fixture and 14-day news coverage in canonical SQLite.

Counts are stored records, NOT unique verified real-world matches across vendors.
RSS headlines are not verified sports facts.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "sportbot.sqlite3"
SPORTS = ("football", "hockey", "basketball", "volleyball", "tennis")


def report(db: sqlite3.Connection, start: date, days: int, news_days: int) -> dict:
    end = (start + timedelta(days=days)).isoformat()
    news_start = (date.today() - timedelta(days=news_days - 1)).isoformat()
    fixtures = []
    for sport in SPORTS:
        rows = db.execute("""
            SELECT x.provider,COUNT(DISTINCT m.id) AS matches,
                   COUNT(DISTINCT m.competition_id) AS competitions
            FROM match_external_ids x
            JOIN canonical_matches m ON m.id=x.match_id
            WHERE m.sport=? AND substr(m.kickoff_utc,1,10)>=?
              AND substr(m.kickoff_utc,1,10)<?
            GROUP BY x.provider ORDER BY x.provider
        """, (sport, start.isoformat(), end)).fetchall()
        fixtures.append({
            "sport": sport,
            "stored_match_records": db.execute("""
                SELECT count(*) FROM canonical_matches
                WHERE sport=? AND substr(kickoff_utc,1,10)>=?
                  AND substr(kickoff_utc,1,10)<?
            """, (sport, start.isoformat(), end)).fetchone()[0],
            "by_provider": [dict(r) for r in rows],
        })
    news = []
    for sport in SPORTS:
        row = db.execute("""
            SELECT COUNT(DISTINCT a.id) AS articles,
                   COUNT(DISTINCT CASE WHEN a.download_status='ok'
                                       THEN a.id END) AS readable,
                   COUNT(DISTINCT CASE WHEN a.published_at IS NULL
                                       THEN a.id END) AS undated
            FROM news_articles a
            JOIN news_article_sources links ON links.article_id=a.id
            JOIN news_sources src ON src.id=links.source_id
            WHERE src.sport=? AND (
                substr(a.published_at,1,10)>=? OR
                (a.published_at IS NULL AND substr(a.first_seen_at,1,10)>=?)
            )
        """, (sport, news_start, news_start)).fetchone()
        sources = db.execute("""
            SELECT name,last_checked_at,last_success_at,last_error
            FROM news_sources WHERE sport=? ORDER BY name
        """, (sport,)).fetchall()
        news.append({"sport":sport, **dict(row),
                     "feeds":[dict(s) for s in sources]})
    return {
        "fixture_window": {"from":start.isoformat(),
                           "through":(start+timedelta(days=days-1)).isoformat()},
        "news_window": {"from":news_start,"through":date.today().isoformat()},
        "matches": fixtures, "news": news,
        "notes": [
            "Cross-provider fixture IDs are separate until equivalence is verified.",
            "No article or headline here is proof of injury, transfer, or motivation.",
            "RSS feeds can lack the full requested historical period.",
            "A zero can mean no source coverage or provider limitation, not no events.",
        ],
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Sports coverage summary for canonical DB")
    p.add_argument("--db", default=str(DB))
    p.add_argument("--from-date", default=date.today().isoformat())
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--news-days", type=int, default=14)
    p.add_argument("--output", default=str(ROOT / "outputs" / "coverage_report.json"))
    args = p.parse_args()
    if args.days < 1 or args.news_days < 1:
        p.error("Both durations must be positive")
    db_path = Path(args.db)
    if not db_path.exists():
        p.error("Database not found: " + str(db_path))
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        data = report(db, date.fromisoformat(args.from_date),
                      args.days, args.news_days)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== SCHEDULE, STORED RECORDS ===")
    for item in data["matches"]:
        by = ", ".join(f"{p['provider']}={p['matches']}" for p in item["by_provider"])
        print(f"  {item['sport']:<11} {item['stored_match_records']:>5}  {by or 'NO DATA'}")
    print("=== NEWS, LAST "+str(args.news_days)+" DAYS ===")
    for item in data["news"]:
        success = sum(bool(x["last_success_at"]) for x in item["feeds"])
        errors = sum(bool(x["last_error"]) for x in item["feeds"])
        print(f"  {item['sport']:<11} {item['articles']:>5} articles, "
              f"{item['readable']} readable, {item['undated']} undated; "
              f"{success} feeds succeeded at least once; {errors} current errors")
    print("Report saved: "+str(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
