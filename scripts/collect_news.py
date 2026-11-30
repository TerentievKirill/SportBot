#!/usr/bin/env python3
"""Discover and inspect sports news WITHOUT AI.

Publisher RSS is the default discovery mechanism; GDELT is optional.
A GDELT 'seendate' is NOT proof of the publication date.

PowerShell:
  python scripts/collect_news.py --teams Chelsea Liverpool --days 30
  python scripts/collect_news.py --teams Chelsea Liverpool --days 30 --max-articles 10
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.gdeltproject.org/api/v2/doc/doc"

OFFICIAL = {
    "Chelsea": ["chelseafc.com", "premierleague.com"],
    "Liverpool": ["liverpoolfc.com", "premierleague.com"],
}
PRESS = ["bbc.com", "skysports.com", "espn.com", "reuters.com",
         "theguardian.com", "apnews.com"]
DEFAULT_TEAMS = ["Chelsea", "Liverpool"]
TOPICS = ["injury", "injured", "fitness", "squad", "suspended", "suspension",
          "return", "manager", "coach", "team news", "training", "hamstring",
          "knee", "ankle", "press conference", "available", "unavailable"]


def allowed_domain(url: str, domains: list[str]) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def request(url: str, timeout: int, max_bytes: int = 2_000_000) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "SportBotNewsResearch/0.1 (+https://github.com/TerentievKirill/SportBot)",
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.5",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        content_type = response.headers.get("Content-Type", "")
        final_url = response.url
        payload = response.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError("Response too large")
    return payload, content_type, final_url


class ArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.headline = ""
        self.paragraphs: list[str] = []
        self._skip = 0
        self._p = False
        self._title = False
        self._h1 = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or "").lower()
            content = attributes.get("content")
            if key and content:
                self.meta[key] = content.strip()
        if tag in ("p", "title", "h1"):
            self._buf = []
            self._p = tag == "p"
            self._title = tag == "title"
            self._h1 = tag == "h1"

    def handle_data(self, data: str) -> None:
        if self._skip == 0 and (self._p or self._title or self._h1):
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if tag in ("p", "title", "h1"):
            value = " ".join(" ".join(self._buf).split())
            if value:
                if tag == "p" and len(value) >= 35:
                    self.paragraphs.append(value)
                elif tag == "title":
                    self.title = value
                elif tag == "h1" and not self.headline:
                    self.headline = value
            self._p = self._title = self._h1 = False
            self._buf = []


def normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", value)
    if match:
        return match.group(1)
    match = re.match(r"^(\d{8})T?\d*", value)
    if match:
        day = match.group(1)
        return day[:4] + "-" + day[4:6] + "-" + day[6:]
    return None


def inspect_article(candidate: dict, domains: list[str], timeout: int,
                    since: str, until: str) -> dict:
    result = dict(candidate)
    result["download_status"] = "not_attempted"
    result["publication_date"] = None
    result["date_confirmed"] = False
    result["full_text_available"] = False
    result["text"] = ""
    url = str(candidate.get("url") or "")
    if not allowed_domain(url, domains):
        result["download_status"] = "domain_rejected"
        return result
    try:
        payload, content_type, final_url = request(url, timeout)
        result["resolved_url"] = final_url
        if not allowed_domain(final_url, domains):
            result["download_status"] = "redirected_outside_allowlist"
            return result
        if "html" not in content_type.lower():
            result["download_status"] = "not_html"
            return result
        parser = ArticleParser()
        parser.feed(payload.decode("utf-8", errors="replace"))
        result["page_title"] = parser.headline or parser.title
        result["publication_date"] = normalize_date(
            parser.meta.get("article:published_time")
            or parser.meta.get("datepublished")
            or parser.meta.get("pubdate")
            or parser.meta.get("date")
            or parser.meta.get("dc.date")
        )
        result["publication_date_source"] = "article_html" if result["publication_date"] else None
        # An RSS feed hosted by the publisher is a legitimate publication-date
        # source even when the HTML omits publication metadata.
        rss_date = normalize_date(candidate.get("rss_published_at"))
        if not result["publication_date"] and rss_date and candidate.get("discovery") == "publisher_rss":
            result["publication_date"] = rss_date
            result["publication_date_source"] = "publisher_rss"
        result["date_conflict"] = bool(
            rss_date and result["publication_date"] and rss_date != result["publication_date"]
        )
        result["date_confirmed"] = result["publication_date"] is not None and not result["date_conflict"]
        result["in_requested_period"] = (
            since <= result["publication_date"] <= until
            if result["publication_date"] else None
        )
        # Strip site boilerplate only heuristically; do not claim full-text extraction.
        paragraphs = list(dict.fromkeys(parser.paragraphs))
        result["text"] = "\n".join(paragraphs)[:15_000]
        result["paragraph_count"] = len(paragraphs)
        words = " ".join([result.get("page_title") or "", result["text"]]).lower()
        result["news_topics"] = [topic for topic in TOPICS if topic in words]
        result["possibly_relevant"] = bool(result["news_topics"])
        result["full_text_available"] = len(result["text"]) >= 600
        result["download_status"] = "ok" if result["full_text_available"] else "short_or_blocked"
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError,
            ValueError, UnicodeError, OSError) as exc:
        result["download_status"] = "error"
        result["error"] = str(exc)[:240]
    return result


def search_gdelt(team: str, domains: list[str], since: str,
                 until: str, timeout: int, limit: int) -> list[dict]:
    domain_query = " OR ".join("domain:" + domain for domain in domains)
    query = '"' + team + '" (' + domain_query + ')'
    params = urllib.parse.urlencode({
        "query": query, "mode": "artlist", "format": "json",
        "maxrecords": max(1, min(250, limit)), "sort": "DateDesc",
        "startdatetime": since.replace("-", "") + "000000",
        "enddatetime": until.replace("-", "") + "235959",
    })
    raw, content_type, _ = request(API + "?" + params, timeout, max_bytes=4_000_000)
    data = json.loads(raw.decode("utf-8-sig"))
    results = []
    for entry in data.get("articles", []):
        url = entry.get("url") or ""
        if allowed_domain(url, domains):
            results.append({
                "team": team, "title": entry.get("title"),
                "url": url, "indexed_at": entry.get("seendate"),
                "source_domain": entry.get("domain"),
                "language": entry.get("language"),
                "source_type": "official" if any(
                    allowed_domain(url, OFFICIAL.get(team, []))
                    for _ in (0,)
                ) else "press",
                "discovery": "GDELT DOC API",
            })
    return results



RSS_FEEDS = [
    ("BBC Premier League", "https://feeds.bbci.co.uk/sport/football/premier-league/rss.xml",
     ["bbc.com", "bbc.co.uk"]),
    ("BBC Football", "https://feeds.bbci.co.uk/sport/football/rss.xml",
     ["bbc.com", "bbc.co.uk"]),
    ("Sky Sports Football", "https://www.skysports.com/rss/11095",
     ["skysports.com"]),
    ("ESPN Football", "https://www.espn.com/espn/rss/soccer/news",
     ["espn.com"]),
    ("Guardian Football", "https://www.theguardian.com/football/rss",
     ["theguardian.com"]),
]

TEAM_SLUGS = {
    "Manchester United": "manchester-united",
    "Manchester City": "manchester-city",
    "Nottingham Forest": "nottingham-forest",
    "Newcastle United": "newcastle-united",
    "Tottenham": "tottenham-hotspur",
    "Brighton": "brighton-and-hove-albion",
    "Wolves": "wolverhampton-wanderers",
}


def search_rss(teams: list[str], since: str, until: str,
               timeout: int) -> list[dict]:
    """Read publisher RSS. A club-specific BBC feed is preferred."""
    results: list[dict] = []
    seen: set[str] = set()
    feeds = list(RSS_FEEDS)
    for team in teams:
        slug = TEAM_SLUGS.get(team) or re.sub(
            r"[^a-z0-9]+", "-", team.casefold()).strip("-")
        feeds.insert(0, (
            "BBC team: " + team,
            "https://feeds.bbci.co.uk/sport/football/teams/" + slug + "/rss.xml",
            ["bbc.co.uk", "bbc.com"],
        ))
    for label, feed, domains in feeds:
        try:
            payload, _, _ = request(feed, timeout)
            root = ET.fromstring(payload)
        except (urllib.error.HTTPError, urllib.error.URLError,
                ET.ParseError, OSError, TimeoutError) as exc:
            print("  RSS " + label + " unavailable: " + str(exc)[:180], flush=True)
            continue
        count = 0
        for item in root.findall(".//item"):
            title = item.findtext("title") or ""
            summary = html.unescape(re.sub(r"<[^>]*>", " ",
                                      item.findtext("description") or ""))
            url = (item.findtext("link") or "").strip()
            published = item.findtext("pubDate") or ""
            try:
                day = parsedate_to_datetime(published).date().isoformat()
            except (TypeError, ValueError, IndexError):
                day = None
            if day and not since <= day <= until:
                continue
            if not allowed_domain(url, domains):
                continue
            for team in teams:
                own_feed = label == "BBC team: " + team
                mentioned = re.search(r"\b" + re.escape(team) + r"\b",
                                      title + " " + summary,
                                      flags=re.IGNORECASE)
                if not own_feed and not mentioned:
                    continue
                fingerprint = team + "|" + url.split("?", 1)[0].rstrip("/")
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                count += 1
                results.append({
                    "team": team, "title": title, "url": url,
                    "indexed_at": None, "rss_published_at": day,
                    "source_domain": urllib.parse.urlparse(url).hostname,
                    "language": "English", "source_type": "press",
                    "discovery": "publisher_rss", "feed": label,
                    "matched_by": "publisher_team_feed" if own_feed else "title_or_summary",
                })
        print("  RSS " + label + ": " + str(count) + " relevant items", flush=True)
    return results


def main() -> int:
    p = argparse.ArgumentParser(description="Source-checked news discovery; no AI/API keys")
    p.add_argument("--teams", nargs="+", default=DEFAULT_TEAMS)
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--date", default=datetime.now(timezone.utc).date().isoformat(),
                   help="End date YYYY-MM-DD inclusive")
    p.add_argument("--max-articles", type=int, default=25,
                   help="Maximum downloaded articles per team")
    p.add_argument("--search-limit", type=int, default=60,
                   help="GDELT candidates per search")
    p.add_argument("--timeout", type=int, default=15)
    p.add_argument("--gdelt", action="store_true",
                   help="Also query GDELT (can return HTTP 429); off by default")
    p.add_argument("--output-dir", default=str(ROOT / "outputs" / "news"))
    args = p.parse_args()
    try:
        ending = datetime.strptime(args.date, "%Y-%m-%d").date()
        if args.days < 1 or args.days > 90:
            raise ValueError("--days must be between 1 and 90")
        since = (ending - timedelta(days=args.days - 1)).isoformat()
        until = ending.isoformat()
        output: dict = {"period": {"from": since, "to": until},
                        "source": "GDELT discovery + direct publisher pages",
                        "teams": {}, "no_ai_used": True}
        rss_candidates = search_rss(args.teams, since, until, args.timeout)
        gdelt_rate_limited = False
        for team in args.teams:
            official = OFFICIAL.get(team, [])
            if not official:
                print("WARNING: no official source configured for " + team)
            domains = official + PRESS + ["bbc.co.uk"]
            # Separate requests keep official publications from being crowded out
            # by media articles. At most two GDELT requests per team.
            candidates: list[dict] = [item for item in rss_candidates if item["team"] == team]
            for group_name, group in (("official", official), ("press", PRESS)):
                if not args.gdelt or gdelt_rate_limited:
                    break
                if not group:
                    continue
                try:
                    found = search_gdelt(team, group, since, until,
                                         args.timeout, args.search_limit)
                    print("  " + team + " / " + group_name +
                          ": " + str(len(found)) + " candidates", flush=True)
                    candidates.extend(found)
                except (urllib.error.HTTPError, urllib.error.URLError,
                        TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
                    print("  " + team + " / " + group_name +
                          ": search error " + str(exc)[:200], flush=True)
                    if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                        gdelt_rate_limited = True
                        print("  GDELT rate-limited: stopping all GDELT requests.", flush=True)
            distinct: list[dict] = []
            urls: set[str] = set()
            for item in candidates:
                canonical = item["url"].split("#", 1)[0].rstrip("/")
                if canonical not in urls:
                    distinct.append(item)
                    urls.add(canonical)
            articles = []
            for index, item in enumerate(distinct[:args.max_articles], 1):
                inspected = inspect_article(item, domains, args.timeout, since, until)
                articles.append(inspected)
                print("  " + team + " [" + str(index) + "/" +
                      str(min(len(distinct), args.max_articles)) + "] " +
                      inspected["download_status"] + " " +
                      str(inspected.get("publication_date") or "no-date") +
                      " " + (item["title"] or "")[:75], flush=True)
            output["teams"][team] = {
                "candidates_found": len(candidates),
                "unique_candidates": len(distinct),
                "inspected": len(articles),
                "pages_with_text": sum(x["full_text_available"] for x in articles),
                "pages_with_publication_date": sum(x["date_confirmed"] for x in articles),
                "possibly_relevant_articles": sum(x.get("possibly_relevant", False) for x in articles),
                "dated_in_period": sum(x.get("in_requested_period") is True for x in articles),
                "download_outcomes": dict(Counter(x["download_status"] for x in articles)),
                "articles": articles,
            }
        outdir = Path(args.output_dir)
        outdir.mkdir(parents=True, exist_ok=True)
        filename = "news_" + "_".join(re.sub(r"[^a-z0-9]+", "", x.lower())
                                           for x in args.teams) + "_" + until + ".json"
        outfile = outdir / filename
        outfile.write_text(json.dumps(output, ensure_ascii=False, indent=2),
                           encoding="utf-8")
        print("\n=== SUMMARY ===")
        for team, info in output["teams"].items():
            print(team + ": " + str(info["unique_candidates"]) + " unique links, " +
                  str(info["pages_with_text"]) + " readable pages, " +
                  str(info["dated_in_period"]) + " pages dated in range")
        print("Saved: " + str(outfile))
        print("GDELT indexing time is not an article publication date.")
        print("Readable page and official domain do NOT guarantee claim accuracy.")
        return 0
    except (ValueError, OSError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
