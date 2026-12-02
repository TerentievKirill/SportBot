"""Validate the saved experiment and replay two real snapshots of one match."""
import csv
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from paths import ROOT

sys.path.insert(0, str(ROOT))
from storage import connect, save

DB = ROOT / "data" / "customer-coverage.sqlite3"
REPORTS = ROOT / "reports"


def normalized(value):
    value = value.casefold().replace("ё", "е")
    if value == "эльвeрсберг":
        return "эльферсберг"
    return " ".join(re.findall(r"\w+", value))


def kickoff_label(value):
    if not value:
        return None
    value = value.replace(",", "").casefold()
    value = re.sub(r"^сегодня", "02.12", value)
    value = re.sub(r"^завтра", "03.12", value)
    value = re.sub(r"^(\d{1,2}) декабря(?: 2026)?", lambda m: f"{int(m[1]):02}.12", value)
    return value


def verify_report():
    path = REPORTS / "three-bookmakers-1x2.csv"
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    for key in ("olimpbet_url", "1xbet_url", "winline_url"):
        assert len({row[key] for row in rows}) == len(rows), key
    assert all(row["home"] != row["away"] for row in rows)
    return len(rows)


def verify_observations():
    test = json.loads((ROOT / "fixtures" / "repeat-olimpbet.json").read_text(encoding="utf-8"))
    with TemporaryDirectory() as temp:
        db = connect(Path(temp) / "repeat.sqlite3")
        try:
            first = save(db, test[0], "observed-first")
            assert save(db, test[1], "observed-second") == first
            assert save(db, test[1], "observed-second") == first
            metrics = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                       for table in ("matches", "teams", "odds_snapshots", "odds")}
            assert metrics == {"matches": 1, "teams": 2, "odds_snapshots": 2, "odds": 6}
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            return metrics
        finally:
            db.close()


def verify_database():
    with sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        refs = {}
        for table in ("events", "event_followup"):
            for url, league, home, away, kickoff in db.execute(
                f"SELECT url,tournament_url,participant_1,participant_2,kickoff_raw FROM {table}"
            ):
                refs[url] = (league, normalized(home), normalized(away), kickoff_label(kickoff))
        assert len(set(refs.values())) == len(refs), "Duplicate canonical event"
        metrics = {"canonical_events": len(refs)}
        for table, names, start in [
            ("xbet_expanded", "first_name,second_name", "display_date || ' ' || display_time"),
            ("winline_cards", "participant_1,participant_2", "kickoff_raw"),
        ]:
            rows = db.execute(
                f"SELECT reference_url,{names},{start} FROM {table} WHERE reference_url IS NOT NULL"
            ).fetchall()
            assert len({row[0] for row in rows}) == len(rows), table
            counts = Counter()
            for ref, a, b, k in rows:
                _, home, away, start_label = refs[ref]
                assert (normalized(a), normalized(b)) != (away, home), (table, ref)
                counts["linked"] += 1
                if start_label is None or k is None or not re.match(r"^\d\d\.\d\d \d\d:\d\d$", start_label):
                    counts["start_not_comparable"] += 1
                elif kickoff_label(k) != start_label:
                    counts["different_displayed_start"] += 1
                else:
                    counts["same_displayed_start"] += 1
            metrics[table] = dict(counts)
    return metrics


if __name__ == "__main__":
    metrics = {"comparison_rows": verify_report(), "repeat_observations": verify_observations()}
    if DB.exists():
        metrics["database"] = verify_database()
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
