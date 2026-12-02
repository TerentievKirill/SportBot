"""Collect prematch lines and append observations to an isolated SQLite database."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import gzip
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sqlite3
import tomllib
from time import gmtime, monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from replay import normalize, olimp_start, calendar_day

ROOT = Path(__file__).resolve().parent
HOSTS = {"olimpbet.kz": "Olimpbet", "1xbet.kz": "1xBet", "winline.kz": "Winline"}
FORBIDDEN_RETRY_SECONDS = 60
BLOCKED = {"access_restricted", "robots_disallowed"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, started_utc TEXT NOT NULL, finished_utc TEXT, report_json TEXT
);
CREATE TABLE IF NOT EXISTS observations (
    run_id TEXT NOT NULL REFERENCES runs, url TEXT NOT NULL, source TEXT NOT NULL,
    observed_utc TEXT NOT NULL, league TEXT, sport TEXT, home TEXT NOT NULL, away TEXT NOT NULL,
    kickoff_display TEXT, kickoff_local TEXT, event_url TEXT,
    match_status TEXT NOT NULL, markets_json TEXT NOT NULL, raw_json TEXT NOT NULL,
    PRIMARY KEY (run_id,url)
);
CREATE INDEX IF NOT EXISTS observations_event_time ON observations(event_url,observed_utc);
"""


def utc():
    return datetime.now(timezone.utc).isoformat()


def save_json(path, data):
    part = path.with_suffix(".tmp")
    part.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    part.replace(path)


def start_for(source, raw, observed):
    if not raw:
        return None
    if source == "Winline":
        raw = re.sub(r"\s+(\d{2}:\d{2})$", r", \1", raw)
    if source != "1xBet":
        return olimp_start({"kickoff_raw": raw, "observed_at_utc": observed})
    m = re.fullmatch(r"(\d{2})\.(\d{2})(?:\.(\d{4}))? (\d{2}:\d{2})", raw)
    if m:
        today = calendar_day(observed)
        try:
            day = date(int(m[3]) if m[3] else today.year, int(m[2]), int(m[1]))
            if not m[3] and day < today - timedelta(days=1) and today.month >= 10 and day.month <= 3:
                day = day.replace(year=day.year + 1)
            return f"{day}T{m[4]}"
        except ValueError:
            return None
    return None


def price(value):
    try:
        value = Decimal(str(value).replace(",", "."))
        return str(value) if value.is_finite() and value > 1 else None
    except InvalidOperation:
        return None


def market_rows(source, sport, values):
    # Column order was checked in the archived football line. In other sports the
    # settlement period or column mapping is unverified, so the source row is retained.
    if sport != "Футбол" or len(values) < 3:
        return []
    markets = [{"market": "1x2", "period": "regular_time", "selection": name,
                "price": price(value)} for name, value in zip(("home", "draw", "away"), values[:3])]
    if source == "Olimpbet" and len(values) >= 14:
        # Preserve the two displayed side parameters independently.
        for kind, offset, selections in (
            ("handicap", 6, ("home", "away")), ("total", 10, ("over", "under"))
        ):
            for index, selection in enumerate(selections):
                line, odds = values[offset + 2*index:offset + 2*index + 2]
                if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", str(line)):
                    markets.append({"market": kind, "period": "regular_time",
                                    "selection": selection, "line": str(Decimal(line.replace(",", "."))),
                                    "price": price(odds)})
    return [m for m in markets if m["price"] is not None]


def seeds():
    with gzip.open(ROOT / "fixtures/experiment-snapshot.json.gz", "rt", encoding="utf-8") as file:
        tables = {t["name"]: [dict(zip(t["columns"], r)) for r in t["records"]] for t in json.load(file)}
    catalog = {r["url"]: r for r in tables["catalog"]}
    refs = {}
    for r in tables["events"] + tables["event_followup"]:
        entry = catalog[r["tournament_url"]]
        refs[r["url"]] = {"url": r["url"], "league": entry["source_label"], "sport": entry["sport"],
                          "names": (r["participant_1"],r["participant_2"]),
                          "start": start_for("Olimpbet",r["kickoff_raw"],r["observed_at_utc"])}
    aliases = defaultdict(set)
    links = {}
    leagues = defaultdict(set)
    for table, first, second in (
        ("xbet_expanded","first_name","second_name"), ("winline_cards","participant_1","participant_2")
    ):
        for r in tables[table]:
            ref = refs.get(r["reference_url"])
            if ref:
                links[r["url"]] = ref["url"], tuple(map(normalize, (r[first], r[second])))
                for name, canonical in zip((r[first], r[second]),ref["names"]):
                    aliases[ref["sport"],normalize(name)].add(normalize(canonical))
                leagues[r["url"].split("/match/")[0] if table=="winline_cards" else
                        r["url"].rsplit("/",1)[0]].add(ref["league"])
    leagues.update({u:{r["source_label"]} for u,r in catalog.items()})
    return refs, links, aliases, leagues, catalog


def extract(pages, catalog, leagues):
    verified = json.loads((ROOT / "fixtures/periodic-leagues.json").read_text(encoding="utf-8"))
    extracted = {}
    for page, result in pages.items():
        source = HOSTS[urlsplit(page).hostname]
        observed = result.get("at")
        if not observed:
            continue
        for row in result.get("rows", []):
            url = row["url"]
            if source == "Olimpbet":
                cells = row.get("cells") or []
                if len(cells)<3:
                    continue
                names = cells[0].splitlines()
                raw = next((v for v in cells[1:-1] if re.search(r"\d\d:\d\d",v)),None)
                values = cells[-1].splitlines()
                tournament = url.rsplit("/",1)[0]
            else:
                names = row.get("names",row.get("teams",[]))
                raw = row.get("time")
                if source=="1xBet":
                    raw = f"{row['date']} {raw}" if raw and row.get("date") else None
                values = row.get("odds",[])
                tournament = url.split("/match/")[0] if source=="Winline" else url.rsplit("/",1)[0]
            if len(names)!=2 or all(re.match(r"^(хозяева|гости)( |$)",normalize(n)) for n in names):
                continue
            if source != "Olimpbet" and tournament not in verified:
                continue
            candidates = leagues.get(tournament, set())
            league = verified.get(tournament) or (next(iter(candidates)) if len(candidates)==1 else None)
            sport = catalog.get(tournament,{}).get("sport")
            if not sport:
                sport_slug=urlsplit(url).path.split("/")[3 if source=="1xBet" else 2]
                sport = {"football":"Футбол","149":"Футбол","ice-hockey":"Хоккей","102":"Хоккей",
                         "basketball":"Баскетбол","10":"Баскетбол","volleyball":"Волейбол",
                         "172":"Волейбол","tennis":"Теннис","167":"Теннис"}.get(sport_slug)
            extracted[url] = dict(url=url, source=source, observed=observed, league=league, sport=sport,
                                  names=names, raw=raw, start=start_for(source,raw,observed),
                                  markets=market_rows(source,sport,values), payload=row)
    return list(extracted.values())


def append(db, run_id, rows):
    refs, links, aliases, _, _ = seeds()
    for url, league, home, away, start in db.execute("""
        SELECT url, league, home, away, kickoff_local FROM (
            SELECT url, league, home, away, kickoff_local,
                   ROW_NUMBER() OVER (PARTITION BY url ORDER BY observed_utc DESC, rowid DESC) AS newest
            FROM observations WHERE source = 'Olimpbet'
        ) WHERE newest = 1
    """):
        refs[url] = {"url": url, "league": league, "names": (home, away), "start": start}
    refs.update({r["url"]: r for r in rows if r["source"]=="Olimpbet"})
    index = defaultdict(set)
    for ref in refs.values():
        if ref["league"]:
            index[ref["league"],*map(normalize,ref["names"])].add(ref["url"])
    proposed = []
    for r in rows:
        names = tuple(map(normalize,r["names"]))
        known = links.get(r["url"])
        candidates = set()
        if r["source"]=="Olimpbet":
            candidates.add(r["url"])
        elif known and known[1]==names:
            candidates.add(known[0])
        elif r["league"]:
            first, second = ({n}|aliases[r["sport"],n] for n in names)
            for a in first:
                for b in second:
                    candidates.update(index[r["league"],a,b])
            candidates = {u for u in candidates if r["start"] and refs[u]["start"]==r["start"]}
        target = next(iter(candidates)) if len(candidates)==1 else None
        status = "unmatched"
        if target:
            status = "matched"
            if not (r["start"] and refs[target]["start"]):
                status = "start_unknown"
            elif r["start"] != refs[target]["start"]:
                status = "start_conflict"
        proposed.append((r,target,status))
    claims = Counter((r["source"],target) for r,target,_ in proposed if target)
    summary=Counter()
    for r,target,status in proposed:
        if target and claims[r["source"],target]>1:
            target,status=None,"ambiguous"
        summary[status]+=1
        summary["comparable_market_rows" if r["markets"] else "raw_only_market_rows"]+=1
        db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(
            run_id,r["url"],r["source"],r["observed"],r["league"],r["sport"],*r["names"],
            r["raw"],r["start"],target,status,json.dumps(r["markets"],ensure_ascii=False),
            json.dumps(r["payload"],ensure_ascii=False)))
    return dict(summary)


def configure_logging(directory):
    directory.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S")
    formatter.converter = gmtime
    console = logging.StreamHandler()
    logfile = RotatingFileHandler(
        directory / "collector.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    for handler in (console, logfile):
        handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[console, logfile])


def log_page(run_id, source, url, entry):
    status = entry.get("status", "recorded")
    level = logging.INFO if status in {"captured", "recorded", "no_more_rows_after_scroll"} else logging.WARNING
    logging.log(
        level, "page run=%s source=%s status=%s rows=%d seconds=%s error=%s url=%s",
        run_id, source, status, len(entry.get("rows", [])), entry.get("elapsed_seconds"),
        entry.get("error"), url,
    )
    for key in ("access_response", "retry_access_response", "diagnostic", "background_warnings"):
        if key in entry:
            logging.warning("page detail run=%s source=%s url=%s %s=%s", run_id, source, url, key, entry[key])


def collect_source(host, urls, directory, headed):
    from browser_collect import collect
    from playwright.sync_api import Error, sync_playwright

    started = monotonic()
    pages = {}
    terminal_status = None
    retried_forbidden = False
    checkpoint = directory / f"pages-{host}.json"
    logging.info("source start run=%s source=%s pages=%d", directory.name, host, len(urls))
    try:
        # The synchronous Playwright session belongs to this worker thread.
        with sync_playwright() as pw:
            with pw.chromium.launch(headless=not headed) as browser:
                page = browser.new_context().new_page()
                for index, url in enumerate(urls):
                    entry = pages[url] = {"rows": []}
                    try:
                        try:
                            collect(page, url, 15000, 1200, entry)
                        except PermissionError as exc:
                            if str(exc) != "HTTP 403" or retried_forbidden or entry["rows"]:
                                raise
                            retried_forbidden = True
                            entry.update(status="access_restricted", error=str(exc), retried_http_403=True)
                            save_json(checkpoint, pages)
                            logging.warning(
                                "page retry run=%s source=%s error=HTTP 403 wait_seconds=%d url=%s",
                                directory.name, host, FORBIDDEN_RETRY_SECONDS, url,
                            )
                            retry = {"rows": [], "retried_http_403": True}
                            try:
                                sleep(FORBIDDEN_RETRY_SECONDS)
                                collect(page, url, 15000, 1200, retry)
                            except Error as retry_error:
                                raise PermissionError(f"HTTP 403; retry failed: {type(retry_error).__name__}") from None
                            finally:
                                if retry["rows"] and not entry["rows"]:
                                    entry.update(rows=retry["rows"], at=retry["at"])
                                if retry.get("access_response"):
                                    entry["retry_access_response"] = retry["access_response"]
                            if retry.get("status") == "timeout":
                                raise PermissionError("HTTP 403; retry timed out")
                            entry = pages[url] = retry
                    except PermissionError as exc:
                        terminal_status = "access_restricted"
                        entry.update(status=terminal_status, error=str(exc))
                        try:
                            page.screenshot(
                                path=directory / f"access-restricted-{host}.png", timeout=3000
                            )
                        except Error:
                            logging.warning("%s access screenshot unavailable", host)
                        break
                    except Error as exc:
                        entry.update(status="browser_error", error=type(exc).__name__)
                    finally:
                        log_page(directory.name, host, url, entry)
                        save_json(checkpoint, pages)
                    if index + 1 < len(urls):
                        page.wait_for_timeout(1200)
    except Error as exc:
        terminal_status = terminal_status or "browser_error"
        logging.warning("source error run=%s source=%s error=%s", directory.name, host, type(exc).__name__)
    for url in urls:
        if url not in pages:
            status = "skipped_after_restriction" if terminal_status == "access_restricted" else "browser_error"
            pages[url] = {"rows": [], "status": status}
            log_page(directory.name, host, url, pages[url])
    save_json(checkpoint, pages)
    elapsed = round(monotonic() - started, 3)
    logging.info(
        "source finish run=%s source=%s seconds=%s rows=%d statuses=%s",
        directory.name, host, elapsed, sum(len(page["rows"]) for page in pages.values()),
        dict(Counter(page["status"] for page in pages.values())),
    )
    return pages, elapsed


def source_statuses(path):
    if not path.exists():
        return dict.fromkeys(HOSTS, "source_disabled")
    with path.open("rb") as stream:
        sources = tomllib.load(stream).get("sources", {})
    if not isinstance(sources, dict) or sources.keys() - HOSTS.keys():
        raise ValueError("Expected [sources] with known bookmaker domains")

    statuses = {}
    for host in HOSTS:
        settings = sources.get(host, {})
        if not isinstance(settings, dict):
            raise ValueError(f"Expected a configuration table for {host}")
        enabled = settings.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"Expected boolean enabled for {host}")
        statuses[host] = "enabled" if enabled else "source_disabled"
    return statuses


def live_pages(queue, statuses, directory, headed, parallel_sources):
    by_host = defaultdict(list)
    result = {}
    for url in dict.fromkeys(queue):
        host = urlsplit(url).hostname
        if statuses[host] == "enabled":
            by_host[host].append(url)
        else:
            result[url] = {"rows": [], "status": statuses[host]}
            log_page(directory.name, host, url, result[url])

    durations = {}
    with ThreadPoolExecutor(max_workers=parallel_sources) as workers:
        pending = {
            host: workers.submit(collect_source, host, urls, directory, headed)
            for host, urls in by_host.items()
        }
        for host, future in pending.items():
            pages, durations[host] = future.result()
            result.update(pages)

    # Preserve input order for reproducible matching and reports.
    result = {url: result[url] for url in queue}
    save_json(directory / "pages.json", result)
    return result, durations


def cycle(db, args, queue, statuses, host=None):
    run_id, started, clock = str(uuid4()), utc(), monotonic()
    directory=args.output/run_id
    directory.mkdir(parents=True)
    with db:
        db.execute("INSERT INTO runs(id,started_utc) VALUES (?,?)",(run_id,started))
    pages={}
    source="offline" if args.input else "live"
    report={"run_id":run_id,"mode":source,"started_utc":started}
    logging.info("cycle start run=%s mode=%s", run_id, source)
    try:
        if args.input:
            pages = json.loads(args.input.read_text(encoding="utf-8"))
            if host:
                pages = {url: data for url, data in pages.items() if urlsplit(url).hostname == host}
        else:
            pages, durations = live_pages(queue, statuses, directory, args.headed, args.parallel_sources)
            report["source_duration_seconds"] = durations
            report["parallel_sources"] = args.parallel_sources
        _,_,_,leagues,catalog=seeds()
        rows=extract(pages,catalog,leagues)
        with db:
            report["matching"]=append(db,run_id,rows)
        report["observations_by_source"] = dict(Counter(r["source"] for r in rows))
        report["page_statuses"]=dict(Counter(p.get("status","recorded") for p in pages.values()))
        report["pages"] = {u: {"status": p.get("status","recorded"),
                               "rows": len(p.get("rows",[])),
                               "duration_seconds": p.get("elapsed_seconds"),
                               "error": p.get("error"),
                               "diagnostic": p.get("diagnostic"),
                               "access_response": p.get("access_response"),
                               "retry_access_response": p.get("retry_access_response"),
                               "background_warnings": p.get("background_warnings", []),
                               "retried_http_403": p.get("retried_http_403", False)} for u,p in pages.items()}
        report["markets_by_sport"] = {
            sport: dict(Counter(m["market"] for r in rows if r["sport"]==sport for m in r["markets"]))
            for sport in sorted({r["sport"] for r in rows if r["sport"]})
        }
        report["missing_pages"]=[u for u in (pages if args.input else queue)
                                 if not pages.get(u,{}).get("rows")]
        report["freshness_seconds"]={}
        for name in HOSTS.values():
            times=[datetime.fromisoformat(r["observed"]) for r in rows if r["source"]==name]
            if times:
                report["freshness_seconds"][name]=max(0,round((datetime.now(timezone.utc)-max(times)).total_seconds()))
    except (Exception,KeyboardInterrupt) as exc:
        report["error"]=type(exc).__name__
        raise
    finally:
        report.update(finished_utc=utc(),duration_seconds=round(monotonic()-clock,3))
        with db:
            db.execute("UPDATE runs SET finished_utc=?, report_json=? WHERE id=?",
                       (report["finished_utc"],json.dumps(report,ensure_ascii=False),run_id))
        save_json(directory/"report.json",report)
        logging.log(
            logging.ERROR if "error" in report else logging.INFO,
            "cycle finish run=%s seconds=%s statuses=%s missing_pages=%s matching=%s freshness_seconds=%s error=%s report=%s",
            run_id, report["duration_seconds"], report.get("page_statuses"),
            len(report["missing_pages"]) if "missing_pages" in report else None,
            report.get("matching"), report.get("freshness_seconds"), report.get("error"),
            directory / "report.json",
        )
    if any(p.get("status") in BLOCKED for p in pages.values()):
        return 2
    if not rows:
        logging.warning("No observations saved run=%s", run_id)
        return 1
    return 0


def main(host=None):
    description = f"Collect {HOSTS[host]} once and append to SQLite." if host else __doc__
    parser=argparse.ArgumentParser(description=description)
    parser.add_argument("--pages",type=Path,default=ROOT/"fixtures/periodic-pages.json")
    parser.add_argument("--input",type=Path,help="Import already captured observations without network")
    parser.add_argument("--output",type=Path,default=ROOT/"outputs/periodic")
    parser.add_argument("--headed",action="store_true")
    if host:
        parser.set_defaults(parallel_sources=1)
    else:
        parser.add_argument("--parallel-sources", type=int, choices=(1, 2, 3), default=3,
                            help="Maximum number of concurrent bookmaker browsers (default: 3)")
    args=parser.parse_args()
    queue=json.loads(args.pages.read_text(encoding="utf-8"))
    for url in queue:
        parsed=urlsplit(url)
        prefix = {"olimpbet.kz": "/line/", "1xbet.kz": "/ru/line/", "winline.kz": "/sport/"}
        if parsed.scheme!="https" or parsed.netloc not in HOSTS or parsed.query or parsed.fragment or not parsed.path.startswith(prefix.get(parsed.netloc,"/invalid/")):
            parser.error(f"Unexpected or non-public URL: {url}")
    if host:
        queue = [url for url in queue if urlsplit(url).hostname == host]
    statuses = {}
    if not args.input:
        try:
            statuses = source_statuses(ROOT / "sources.toml")
        except (OSError, ValueError) as exc:
            parser.error(f"Invalid sources.toml: {exc}")
        if not any(statuses[urlsplit(url).hostname] == "enabled" for url in queue):
            parser.error("Источники выключены. Включите нужный источник в sources.toml "
                         "или запустите офлайн-пример с --input fixtures/offline-example.json.")
    data=ROOT/"data"
    data.mkdir(exist_ok=True)
    with closing(sqlite3.connect(data/"periodic-lock.sqlite3",timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            parser.exit(2,"Collector lock unavailable; another process may be running.\n")
        configure_logging(args.output)
        with closing(sqlite3.connect(data/"periodic.sqlite3")) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            return cycle(db, args, queue, statuses, host)


if __name__=="__main__":
    raise SystemExit(main())
