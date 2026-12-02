"""Restore the archived public observations and reviewed decisions to a new local SQLite."""
import argparse
import gzip
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from paths import ROOT

FIXTURE = ROOT / "fixtures" / "experiment-snapshot.json.gz"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, nargs="?", default=ROOT / "data/customer-coverage.sqlite3")
    args = parser.parse_args()
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as stream:
        archive = json.load(stream)
    args.database.parent.mkdir(parents=True, exist_ok=True)
    with args.database.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(args.database)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            for table in archive:
                db.execute(table["schema"])
                columns = ",".join(f'"{key}"' for key in table["columns"])
                markers = ",".join("?" for _ in table["columns"])
                db.executemany(f'INSERT INTO "{table["name"]}" ({columns}) VALUES ({markers})',
                               table["records"])
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("SQLite integrity check failed")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid foreign keys")
    except Exception:
        args.database.unlink()
        raise


if __name__ == "__main__":
    main()
