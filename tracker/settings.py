"""Tiny key/value store for app preferences (never secrets: passwords live in the system password store)."""


def get(conn, key, default=""):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def put(conn, key, value):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))


def delete(conn, *keys):
    conn.executemany("DELETE FROM settings WHERE key = ?", [(k,) for k in keys])
