#!/usr/bin/env python3
"""Refresh the primary calendar and run the same confirmed team-ID lookup."""
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from probe_api_sports import load_local_env
from enrich_team_schedules import main as enrich

ROOT=Path(__file__).resolve().parent.parent

def main():
    load_local_env()
    rc=0
    if os.environ.get("API_SPORTS_KEY"):
        # Keep the existing primary calendar refresh. Identity searches themselves
        # never call API-Sports, and other providers no longer use bulk import.
        rc=subprocess.run([sys.executable,"-u",str(ROOT/"scripts/sync_data.py"),
            "--provider","api-sports","--max-requests","4","--delay","7",
            "day","--date",datetime.now(timezone.utc).date().isoformat(),
            "--sports","football","hockey","basketball","volleyball","--refresh"],
            cwd=ROOT,check=False).returncode
    return int(bool(enrich() or rc))

if __name__=="__main__":
    raise SystemExit(main())
