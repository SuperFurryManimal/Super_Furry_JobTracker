"""SQLite connection and schema migrations.

Each file in migrations/ is applied once, in order. PRAGMA user_version records how many
have run, so existing databases are upgraded in place without losing data.
"""
import re
import sqlite3
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


def connect(path: Path) -> sqlite3.Connection:
    # Background drafts write from their own connections; wait for a lock rather than fail.
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrations():
    found = []
    for f in MIGRATIONS_DIR.glob("*.sql"):
        m = re.match(r"(\d+)_", f.name)
        if m:
            found.append((int(m.group(1)), f))
    return sorted(found)


def init_db(path: Path) -> bool:
    """Create or upgrade the database. Returns True if it was brand new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists()
    conn = connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for number, f in migrations():
            if number > version:
                conn.executescript(f.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {number}")
                conn.commit()
    finally:
        conn.close()
    return is_new
