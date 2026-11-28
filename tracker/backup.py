"""Command-line backup: `python -m tracker.backup [destination-folder]`.

Writes a timestamped zip (same format as the in-app "Export everything").
"""
import sys
from datetime import datetime
from pathlib import Path

from . import config, db, exports


def main(argv):
    data = config.data_dir()
    if not config.db_path(data).exists():
        sys.exit(f"No database found at {config.db_path(data)} — nothing to back up yet.")
    dest_dir = Path(argv[1]).expanduser() if len(argv) > 1 else config.PROJECT_ROOT / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"job-tracker-backup-{datetime.now():%Y-%m-%d_%H%M%S}.zip"
    conn = db.connect(config.db_path(data))
    try:
        exports.write_zip(conn, data, target)
    finally:
        conn.close()
    print(f"Backup written to {target}")


if __name__ == "__main__":
    main(sys.argv)
