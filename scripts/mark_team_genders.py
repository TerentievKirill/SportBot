#!/usr/bin/env python3
"""Review conservative team gender labels, optionally persist women's labels.

Default: read-only SQLite, no API calls, no team merges. Only --apply updates
teams.gender from 'unknown' to 'women', never other existing labels.
"""
from __future__ import annotations

import argparse
import sqlite3
from collections import Counter
from pathlib import Path

from reconcile_teams import DB
from team_identity_rules import gender_evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--apply", action="store_true", help="Persist safe women's labels")
    parser.add_argument("--limit", type=int, default=15, help="Examples per category")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Database not found: " + str(args.db))
    uri = args.db.resolve().as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
    with sqlite3.connect(uri, uri=True) as db:
        db.row_factory = sqlite3.Row
        labels = gender_evidence(db)
        categories = Counter(item["gender"] for item in labels.values())
        to_mark = [id_ for id_, item in labels.items()
                   if item["gender"] == "women" and item["stored"] == "unknown"]
        print("TEAM GENDER LABELS — ZERO API CALLS; NO MERGES")
        print("  teams:", len(labels))
        print("  inferred:", dict(categories))
        print("  women's labels eligible for DB update:", len(to_mark))
        for label in ("women", "ambiguous", "conflict"):
            matches = [(id_, item) for id_, item in labels.items()
                       if item["gender"] == label]
            print("  examples", label + ":")
            for id_, item in matches[:max(0, args.limit)]:
                print(f"    #{id_} {item['name']} ({item['reason']})")
        if args.apply:
            with db:
                updated = 0
                for id_ in to_mark:
                    result = db.execute(
                        "UPDATE teams SET gender='women' WHERE id=? AND gender='unknown'",
                        (id_,))
                    updated += result.rowcount
            print("Applied women's labels to", updated, "team rows.")
        else:
            print("READ-ONLY. Re-run with --apply to persist eligible women's labels.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
