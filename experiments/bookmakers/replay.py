"""Rebuild the experiment from saved bookmaker observations."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

ROOT = Path(__file__).resolve().parent
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
ALIASES = {
    "Англия. Премьер-лига": {"кристал пэлэс": "кристал пэлас", "лидс юнайтед": "лидс"},
    "WTA 125. Анже. Франция. Хард": {
        "вероника подрез": "подрез вероника", "мариам болквадзе": "болквадзе мариам",
    },
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS replay_input (
    id INTEGER PRIMARY KEY CHECK (id = 1), digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
    sport TEXT NOT NULL, name_key TEXT NOT NULL, canonical_name TEXT NOT NULL,
    PRIMARY KEY (sport, name_key)
);
CREATE TABLE IF NOT EXISTS events (
    url TEXT PRIMARY KEY, league_url TEXT NOT NULL, league TEXT NOT NULL, sport TEXT NOT NULL,
    home_key TEXT NOT NULL, away_key TEXT NOT NULL, kickoff_local TEXT, kickoff_raw TEXT,
    FOREIGN KEY (sport, home_key) REFERENCES participants,
    FOREIGN KEY (sport, away_key) REFERENCES participants,
    CHECK (home_key <> away_key)
);
CREATE TABLE IF NOT EXISTS source_cards (
    bookmaker TEXT NOT NULL, url TEXT NOT NULL, league TEXT,
    participant_1 TEXT NOT NULL, participant_2 TEXT NOT NULL,
    event_url TEXT REFERENCES events, status TEXT NOT NULL, evidence TEXT NOT NULL,
    PRIMARY KEY (bookmaker, url), UNIQUE (bookmaker, event_url)
);
CREATE TABLE IF NOT EXISTS observations (
    bookmaker TEXT NOT NULL, url TEXT NOT NULL, observed_at TEXT NOT NULL, kickoff_display TEXT,
    odds_raw TEXT NOT NULL, PRIMARY KEY (bookmaker, url, observed_at),
    FOREIGN KEY (bookmaker, url) REFERENCES source_cards
);
"""


def normalize(name):
    value = unicodedata.normalize("NFKC", name).casefold().replace("ё", "е")
    return " ".join(re.findall(r"\w+", value))


def calendar_day(timestamp):
    # Use UTC+5 to interpret relative calendar labels in these saved snapshots.
    return datetime.fromisoformat(timestamp).astimezone(timezone(timedelta(hours=5))).date()


def olimp_start(row):
    raw = row["kickoff_raw"] or ""
    day = calendar_day(row["observed_at_utc"])
    relative = re.fullmatch(r"(Сегодня|Завтра), (\d\d:\d\d)", raw)
    if relative:
        start_day = day + timedelta(days=relative[1] == "Завтра")
        return f"{start_day}T{relative[2]}"
    dated = re.fullmatch(r"(\d+) (\w+)(?: (\d{4}))?, (\d\d:\d\d)", raw)
    if dated and dated[2] in MONTHS:
        year = int(dated[3]) if dated[3] else day.year
        month = MONTHS.index(dated[2]) + 1
        return f"{year:04}-{month:02}-{int(dated[1]):02}T{dated[4]}"
    return None


def xbet_start(row):
    if row["source_date"] and row["source_time"]:
        day, month = row["source_date"].split(".")
        year = calendar_day(row["observed_at_utc"]).year
        return f"{year:04}-{month}-{day}T{row['source_time']}"
    return None


def import_snapshots(db, bundle, reviewed):
    observations = sorted(bundle["olimpbet"], key=lambda r: (r["observed_at_utc"], r["url"]))
    latest = {r["url"]: r for r in observations}
    participants = {}
    index = defaultdict(list)
    for url, row in sorted(latest.items()):
        sport, league = row["sport"], row["league"]
        keys = tuple(normalize(row[field]) for field in ("participant_1", "participant_2"))
        for key, field in zip(keys, ("participant_1", "participant_2")):
            participants.setdefault((sport, key), row[field])
        start = olimp_start(row)
        if start:
            index[league, *keys, start].append(url)

    db.executemany("INSERT OR IGNORE INTO participants VALUES (?,?,?)",
                   ((*key, name) for key, name in sorted(participants.items())))
    for url, row in sorted(latest.items()):
        first, second = row["participant_1"], row["participant_2"]
        db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?)",
                   (url, row["tournament_url"], row["league"], row["sport"], normalize(first),
                    normalize(second), olimp_start(row), row["kickoff_raw"]))
        db.execute("INSERT OR IGNORE INTO source_cards VALUES (?,?,?,?,?,?,?,?)",
                   ("Olimpbet", url, row["league"], first, second, url, "reference", "olimpbet"))
    db.executemany("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)", (
        ("Olimpbet", r["url"], r["observed_at_utc"], r["kickoff_raw"], r["odds_display_raw"])
        for r in observations
    ))

    proposals = []
    for row in sorted(bundle["xbet"], key=lambda r: r["url"]):
        url, league = row["url"], row["league"]
        names = row["participant_1"], row["participant_2"]
        keys = tuple(normalize(name) for name in names)
        start = xbet_start(row)
        decision = reviewed.get(url)
        if re.fullmatch(r"хозяева(?: .*|)", keys[0]) and re.fullmatch(r"гости(?: .*|)", keys[1]):
            proposals.append((row, None, "excluded_special", "aggregate_market"))
            continue
        if decision and all(row[key] == decision[key] for key in (
                "participant_1", "participant_2", "league", "source_date", "source_time")):
            if decision["reference_url"] not in latest:
                raise ValueError(f"Unknown reference event for reviewed link {url}")
            proposals.append((row, decision["reference_url"], "matched", decision["evidence"]))
            continue
        aliases = ALIASES.get(league, {})
        canonical = tuple(aliases.get(key, key) for key in keys)
        candidates = index.get((league, *canonical, start), [])
        proposals.append((row, candidates[0] if len(candidates) == 1 else None,
                          "matched" if len(candidates) == 1 else "review",
                          "league_participants_and_start" if len(candidates) == 1 else "no_unique_match"))
    claims = Counter(ref for _, ref, _, _ in proposals if ref)
    for row, ref, status, evidence in proposals:
        if ref and claims[ref] > 1:
            ref, status, evidence = None, "review", "multiple_source_cards_for_event"
        url = row["url"]
        db.execute("INSERT OR IGNORE INTO source_cards VALUES (?,?,?,?,?,?,?,?)",
                   ("1xBet", url, row["league"], row["participant_1"], row["participant_2"],
                    ref, status, evidence))
        db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)",
                   ("1xBet", url, row["observed_at_utc"], xbet_start(row), row["odds_json"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--snapshots", type=Path, default=ROOT / "data/replay-snapshots.json")
    parser.add_argument("--reviewed", type=Path, default=ROOT / "data/replay-reviewed-links.json")
    args = parser.parse_args()
    bundle = json.loads(args.snapshots.read_text(encoding="utf-8"))
    reviewed = json.loads(args.reviewed.read_text(encoding="utf-8"))
    canonical_input = json.dumps([bundle, reviewed], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical_input.encode("utf-8")).hexdigest()
    args.database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        previous = db.execute("SELECT digest FROM replay_input WHERE id = 1").fetchone()
        if previous and previous[0] != digest:
            parser.error("Inputs differ from this replay. Use a new SQLite path.")
        import_snapshots(db, bundle, reviewed)
        db.execute("INSERT OR IGNORE INTO replay_input VALUES (1,?)", (digest,))
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Invalid foreign keys")
        print(dict(db.execute("SELECT status,count(*) FROM source_cards GROUP BY status")))


if __name__ == "__main__":
    main()
