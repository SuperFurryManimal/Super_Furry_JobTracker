"""Recruiter / hiring manager contacts attached to an application."""
from .records import now

FIELDS = ("name", "role", "email", "phone", "notes")


def _clean(raw):
    return {f: (raw.get(f) or "").strip() for f in FIELDS}


def for_application(conn, app_id):
    return conn.execute("SELECT * FROM contacts WHERE application_id = ? ORDER BY id", (app_id,)).fetchall()


def add(conn, app_id, raw):
    data = _clean(raw)
    conn.execute(
        "INSERT INTO contacts (application_id, name, role, email, phone, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (app_id, *data.values(), now()),
    )


def update(conn, app_id, contact_id, raw):
    data = _clean(raw)
    sets = ", ".join(f"{f} = ?" for f in data)
    conn.execute(f"UPDATE contacts SET {sets} WHERE id = ? AND application_id = ?", (*data.values(), contact_id, app_id))


def delete(conn, app_id, contact_id):
    conn.execute("DELETE FROM contacts WHERE id = ? AND application_id = ?", (contact_id, app_id))
