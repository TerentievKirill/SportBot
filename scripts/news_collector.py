#!/usr/bin/env python3
"""Persistent, AI-free sports news archive.

RSS is discovery, the publisher page is evidence. Store every RSS item,
without trying to judge its sporting relevance. JSON is not the database.

Examples:
  python scripts/news_collector.py sync
  python scripts/news_collector.py sync --max-pages 30
  python scripts/news_collector.py refresh --team Chelsea
  python scripts/news_collector.py search --team Chelsea --days 30
  python scripts/news_collector.py stats
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from collect_news import ArticleParser, normalize_date, request
from catalog_db import init_catalog, link_article_mentions

ROOT = Path(__file__).resolve().parent.parent
DB_DEFAULT = ROOT / "data" / "sportbot.sqlite3"
FEEDS_DEFAULT = ROOT / "config" / "news_feeds.json"
TRACKING = {"at_medium", "at_campaign", "fbclid", "gclid"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    pairs = [(k, v) for k, v in pairs
             if not k.lower().startswith("utm_") and k.lower() not in TRACKING]
    path = parts.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((
        parts.scheme.lower(), parts.netloc.lower(), path,
        urllib.parse.urlencode(sorted(pairs)), ""
    ))


def hostname_matches(url: str, allowed: list[str]) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in allowed)


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS news_sources(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        feed_url TEXT NOT NULL UNIQUE,
        sport TEXT NOT NULL,
        team TEXT,
        allowed_domains TEXT NOT NULL,
        last_checked_at TEXT,
        last_success_at TEXT,
        last_error TEXT
    );
    CREATE TABLE IF NOT EXISTS news_articles(
        id INTEGER PRIMARY KEY,
        canonical_url TEXT NOT NULL UNIQUE,
        original_url TEXT NOT NULL,
        title TEXT,
        description TEXT,
        published_at TEXT,
        publication_date_source TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        downloaded_at TEXT,
        resolved_url TEXT,
        article_title TEXT,
        article_text TEXT,
        content_length INTEGER NOT NULL DEFAULT 0,
        download_status TEXT NOT NULL DEFAULT 'pending',
        last_error TEXT,
        attempts INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS news_article_sources(
        article_id INTEGER NOT NULL REFERENCES news_articles(id),
        source_id INTEGER NOT NULL REFERENCES news_sources(id),
        PRIMARY KEY(article_id, source_id)
    );
    CREATE INDEX IF NOT EXISTS idx_news_articles_published
        ON news_articles(published_at);
    CREATE INDEX IF NOT EXISTS idx_news_articles_status
        ON news_articles(download_status);
    CREATE INDEX IF NOT EXISTS idx_news_article_sources_source
        ON news_article_sources(source_id);
    """)
    init_catalog(db)
    return db


def load_feeds(path: Path) -> list[dict]:
    if not path.is_file():
        raise FileNotFoundError("Feed configuration missing: " + str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    feeds = data.get("feeds", [])
    if not isinstance(feeds, list) or not feeds:
        raise ValueError("config must contain nonempty feeds array")
    for f in feeds:
        for key in ("name", "url", "sport", "domains"):
            if not f.get(key):
                raise ValueError("Feed missing " + key + ": " + str(f))
        if not f["url"].startswith("https://"):
            raise ValueError("RSS URLs must be https: " + str(f["url"]))
        if not isinstance(f["domains"], list):
            raise ValueError("domains must be a list")
    return feeds


def register_sources(db: sqlite3.Connection, feeds: list[dict]) -> None:
    for feed in feeds:
        db.execute("""
            INSERT INTO news_sources(name,feed_url,sport,team,allowed_domains)
            VALUES(?,?,?,?,?)
            ON CONFLICT(feed_url) DO UPDATE SET
              name=excluded.name, sport=excluded.sport,
              team=excluded.team, allowed_domains=excluded.allowed_domains
        """, (feed["name"], feed["url"], feed["sport"], feed.get("team"),
              json.dumps(feed["domains"])))
    db.commit()


def feed_items(payload: bytes) -> list[dict]:
    root = ET.fromstring(payload)
    output = []
    for item in root.findall(".//item"):
        link = item.findtext("link") or ""
        if not link:
            continue
        title = item.findtext("title") or ""
        summary = re.sub("<[^>]+>", " ", item.findtext("description") or "")
        published = item.findtext("pubDate") or ""
        try:
            published_at = parsedate_to_datetime(published).astimezone(
                timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError, IndexError):
            published_at = None
        output.append({"url": link.strip(), "title": title.strip(),
                       "summary": " ".join(summary.split())[:1500],
                       "published_at": published_at})
    return output


def ingest_feed(db: sqlite3.Connection, source: sqlite3.Row, timeout: int) -> tuple[int, int]:
    now = utcnow()
    url = source["feed_url"]
    domains = json.loads(source["allowed_domains"])
    discovered = inserted = 0
    try:
        payload, _, _ = request(url, timeout, max_bytes=3_000_000)
        items = feed_items(payload)
        for item in items:
            if not hostname_matches(item["url"], domains):
                continue
            article_url = canonical_url(item["url"])
            if not article_url.startswith("https://"):
                continue
            discovered += 1
            previous = db.execute(
                "SELECT id FROM news_articles WHERE canonical_url=?",
                (article_url,)).fetchone()
            db.execute("""
                INSERT INTO news_articles
                    (canonical_url,original_url,title,description,published_at,
                     publication_date_source,first_seen_at,last_seen_at)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(canonical_url) DO UPDATE SET
                    last_seen_at=excluded.last_seen_at,
                    title=CASE WHEN news_articles.title IS NULL OR news_articles.title=''
                               THEN excluded.title ELSE news_articles.title END,
                    published_at=COALESCE(news_articles.published_at,excluded.published_at),
                    publication_date_source=COALESCE(
                        news_articles.publication_date_source,excluded.publication_date_source)
            """, (article_url, item["url"], item["title"], item["summary"],
                  item["published_at"], "publisher_rss" if item["published_at"] else None,
                  now, now))
            row = db.execute(
                "SELECT id FROM news_articles WHERE canonical_url=?",
                (article_url,)).fetchone()
            db.execute("INSERT OR IGNORE INTO news_article_sources(article_id,source_id) VALUES(?,?)",
                       (row["id"], source["id"]))
            link_article_mentions(db, row["id"], item["title"], item["summary"],
                                  source["sport"], source["team"])
            inserted += int(previous is None)
        db.execute("""
            UPDATE news_sources SET last_checked_at=?,last_success_at=?,last_error=NULL
            WHERE id=?
        """, (now, now, source["id"]))
        db.commit()
        return discovered, inserted
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ValueError, ET.ParseError, OSError) as exc:
        db.rollback()
        db.execute("UPDATE news_sources SET last_checked_at=?, last_error=? WHERE id=?",
                   (now, str(exc)[:400], source["id"]))
        db.commit()
        print("  SOURCE ERROR " + source["name"] + ": " + str(exc)[:160], flush=True)
        return 0, 0


def download_pending(db: sqlite3.Connection, limit: int, timeout: int) -> tuple[int, int]:
    rows = db.execute("""
        SELECT a.id,a.original_url,a.published_at,a.attempts,
               GROUP_CONCAT(s.allowed_domains, '|') AS domain_sets
        FROM news_articles a
        JOIN news_article_sources x ON x.article_id=a.id
        JOIN news_sources s ON s.id=x.source_id
        WHERE a.download_status='pending' OR
              (a.download_status='error' AND a.attempts<2)
        GROUP BY a.id
        ORDER BY COALESCE(a.published_at,a.first_seen_at) DESC
        LIMIT ?
    """, (limit,)).fetchall()
    done = full = 0
    for row in rows:
        url = row["original_url"]
        allowed = set()
        for group in (row["domain_sets"] or "").split("|"):
            try:
                allowed.update(json.loads(group))
            except ValueError:
                pass
        status = "error"
        error = None
        final_url = None
        page_title = None
        body = ""
        publish_date = None
        try:
            payload, content_type, final_url = request(url, timeout)
            if not hostname_matches(final_url, sorted(allowed)):
                status = "redirected_outside_allowlist"
            elif "html" not in content_type.lower():
                status = "not_html"
            else:
                parser = ArticleParser()
                parser.feed(payload.decode("utf-8", errors="replace"))
                page_title = parser.headline or parser.title
                paragraphs = list(dict.fromkeys(parser.paragraphs))
                body = "\n".join(paragraphs)[:25_000]
                publish_date = normalize_date(
                    parser.meta.get("article:published_time")
                    or parser.meta.get("datepublished")
                    or parser.meta.get("date")
                    or parser.meta.get("dc.date")
                )
                status = "ok" if len(body) >= 600 else "short_or_blocked"
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
                ValueError, OSError) as exc:
            error = str(exc)[:300]
        now = utcnow()
        if publish_date and not row["published_at"]:
            publish_date += "T00:00:00+00:00"
        else:
            publish_date = None
        db.execute("""
            UPDATE news_articles SET downloaded_at=?,resolved_url=?,article_title=?,
              article_text=?,content_length=?,download_status=?,last_error=?,
              attempts=attempts+1,
              published_at=COALESCE(published_at,?),
              publication_date_source=CASE WHEN published_at IS NULL AND ? IS NOT NULL
                                           THEN 'article_html' ELSE publication_date_source END
            WHERE id=?
        """, (now, final_url, page_title, body, len(body),
              status, error, publish_date, publish_date, row["id"]))
        db.commit()
        done += 1
        full += int(status == "ok")
        print("  PAGE " + str(done) + "/" + str(len(rows)) +
              " " + status + " " + (page_title or url)[:95], flush=True)
    return done, full


def select_sources(db: sqlite3.Connection, team: str | None,
                   all_sources: bool) -> list[sqlite3.Row]:
    sources = db.execute("SELECT * FROM news_sources ORDER BY team IS NULL,name").fetchall()
    if not team or all_sources:
        return sources
    # Targeted refresh checks general feeds plus matching dedicated club feeds.
    return [source for source in sources if source["team"] is None or
            source["team"].casefold() == team.casefold()]


def run_sync(db: sqlite3.Connection, args: argparse.Namespace, team: str | None) -> None:
    sources = select_sources(db, team, all_sources=False)
    now = datetime.now(timezone.utc)
    requests = new = 0
    for source in sources:
        last = source["last_checked_at"]
        if last and not args.force:
            try:
                if now - datetime.fromisoformat(last) < timedelta(hours=args.min_hours):
                    print("  CACHE " + source["name"] + " (checked recently)")
                    continue
            except ValueError:
                pass
        found, inserted = ingest_feed(db, source, args.timeout)
        requests += 1
        new += inserted
        print("  FEED " + source["name"] + ": " + str(found) +
              " URLs / " + str(inserted) + " new", flush=True)
    pages, full = download_pending(db, args.max_pages, args.timeout)
    print("SUMMARY: feed requests=" + str(requests) + ", new articles=" +
          str(new) + ", pages downloaded=" + str(pages) +
          ", readable pages=" + str(full))


def main() -> int:
    parser = argparse.ArgumentParser(description="Global source-only news archive")
    parser.add_argument("--db", default=str(DB_DEFAULT))
    parser.add_argument("--feeds", default=str(FEEDS_DEFAULT))
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("sync", "refresh"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--timeout", type=int, default=15)
        cmd.add_argument("--max-pages", type=int, default=40)
        cmd.add_argument("--min-hours", type=float, default=20)
        cmd.add_argument("--force", action="store_true")
        if name == "refresh":
            cmd.add_argument("--team", required=True)
    search = sub.add_parser("search")
    search.add_argument("--team", required=True)
    search.add_argument("--days", type=int, default=30)
    search.add_argument("--limit", type=int, default=30)
    sub.add_parser("stats")
    args = parser.parse_args()
    try:
        db = open_db(Path(args.db))
        feeds = load_feeds(Path(args.feeds))
        register_sources(db, feeds)
        if args.action in ("sync", "refresh"):
            run_sync(db, args, args.team if args.action == "refresh" else None)
        elif args.action == "search":
            since = (datetime.now(timezone.utc) -
                     timedelta(days=args.days)).isoformat(timespec="seconds")
            pattern = "%" + args.team.replace("%", "\\%").replace("_", "\\_") + "%"
            rows = db.execute("""
                SELECT DISTINCT a.id,a.title,a.published_at,a.canonical_url,
                    a.content_length,a.download_status
                FROM news_articles a
                LEFT JOIN news_article_sources x ON x.article_id=a.id
                LEFT JOIN news_sources s ON s.id=x.source_id
                WHERE a.first_seen_at>=? OR a.published_at>=?
            """, (since, since)).fetchall()
            # SQLite LIKE doesn't handle every Unicode locale; matching plain
            # text after reading keeps the prototype predictable.
            matched = []
            for row in rows:
                item = dict(row)
                stored = db.execute(
                    "SELECT article_text,description FROM news_articles WHERE id=?",
                    (row["id"],)).fetchone()
                if args.team.casefold() in (" ".join([
                    row["title"] or "", stored["description"] or "",
                    stored["article_text"] or ""
                ])).casefold():
                    matched.append(item)
            matched.sort(key=lambda x:x["published_at"] or "", reverse=True)
            print(json.dumps(matched[:args.limit], ensure_ascii=False, indent=2))
            print("Matches: " + str(len(matched)) + "; shown: " +
                  str(min(len(matched), args.limit)))
        elif args.action == "stats":
            totals = dict(db.execute("""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN download_status='ok' THEN 1 ELSE 0 END) AS readable,
                       SUM(CASE WHEN download_status='pending' THEN 1 ELSE 0 END) AS pending,
                       SUM(CASE WHEN published_at IS NOT NULL THEN 1 ELSE 0 END) AS dated
                FROM news_articles
            """).fetchone())
            totals["sources"] = db.execute(
                "SELECT COUNT(*) FROM news_sources").fetchone()[0]
            totals["source_statuses"] = [dict(row) for row in db.execute(
                "SELECT name,last_success_at,last_error FROM news_sources ORDER BY name"
            )]
            print(json.dumps(totals, ensure_ascii=False, indent=2))
        db.close()
        return 0
    except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
