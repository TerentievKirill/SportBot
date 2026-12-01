"""A deliberately disposable SQLite file can be rebuilt without old records."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))

from reset_database import reset


class DiscardResetTests(unittest.TestCase):
    def test_discard_replaces_exact_database_without_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"data"/"sportbot.sqlite3"
            path.parent.mkdir()
            conn=sqlite3.connect(path)
            conn.execute("CREATE TABLE old_experiment(x TEXT)")
            conn.execute("INSERT INTO old_experiment(x) VALUES('discard me')")
            conn.commit()
            conn.close()
            adjacent=path.parent/"keep.txt"
            adjacent.write_text("untouched",encoding="utf-8")

            backup=reset(path,discard=True)
            self.assertIsNone(backup)
            self.assertFalse((path.parent/"backups").exists())
            self.assertEqual("untouched",adjacent.read_text(encoding="utf-8"))
            with sqlite3.connect(path) as fresh:
                self.assertIsNone(fresh.execute(
                    "SELECT name FROM sqlite_master WHERE name='old_experiment'"
                ).fetchone())
                self.assertIsNotNone(fresh.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE name='target_scope_competitions'"
                ).fetchone())


if __name__=="__main__":
    unittest.main()
