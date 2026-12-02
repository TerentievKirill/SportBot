import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = Path(os.environ.get("SPORTBOT_SNAPSHOT_DIR", ROOT / "data" / "browser"))
