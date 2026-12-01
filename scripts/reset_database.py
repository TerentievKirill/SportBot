#!/usr/bin/env python3
"""Start a new SportBot SQLite database. No API calls are made.

By default, replace the DB after an online backup. With --discard, delete the
selected DB and its SQLite sidecars without keeping the old contents.
Close all SportBot processes before reset.
"""
from __future__ import annotations
import argparse
import sqlite3
import sys
from datetime import datetime,timezone
from pathlib import Path

from catalog_db import init_catalog

ROOT=Path(__file__).resolve().parent.parent
DB=ROOT/"data"/"sportbot.sqlite3"


def reset(path: Path, *, discard: bool = False) -> Path | None:
    path.parent.mkdir(parents=True,exist_ok=True)
    backup=None
    if path.exists() and not discard:
        folder=path.parent/"backups"
        folder.mkdir(parents=True,exist_ok=True)
        timestamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup=folder/(path.stem+"_"+timestamp+".sqlite3")
        if backup.exists():
            raise FileExistsError(str(backup))
        # SQLite's online backup includes committed WAL content.
        source=sqlite3.connect(path,timeout=5)
        target=sqlite3.connect(backup)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
            source.close()
    # Only the explicit database and its two SQLite sidecars are removed.
    # Operators must stop the bot beforehand; this is not a live migration.
    if path.exists():
        path.unlink()
    for suffix in ("-wal","-shm"):
        sidecar=Path(str(path)+suffix)
        if sidecar.exists():
            sidecar.unlink()
    db=sqlite3.connect(path)
    try:
        init_catalog(db)
        db.commit()
    finally:
        db.close()
    return backup


def main() -> int:
    p=argparse.ArgumentParser(description="Reset only the selected SportBot SQLite file")
    p.add_argument("--db",default=str(DB))
    p.add_argument("--yes",action="store_true",help="Required confirmation")
    p.add_argument("--discard",action="store_true",help="Skip backup; delete old DB contents")
    args=p.parse_args()
    if not args.yes:
        p.error("This replaces the selected DB. Close all processes and add --yes.")
    try:
        backup=reset(Path(args.db),discard=args.discard)
        print("Created clean v2 schema: "+args.db)
        if backup:
            print("Previous database safely backed up to: "+str(backup))
        if args.discard:
            print("Previous DB discarded without backup (if present).")
        print("No legacy tables or API calls.")
        return 0
    except (OSError,sqlite3.Error) as exc:
        print("ERROR: "+str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
