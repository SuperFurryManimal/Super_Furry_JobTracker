"""Job application records: create/update, status history, listing, search and stats."""
import re
from datetime import date, datetime
from urllib.parse import parse_qsl, urlencode, urlparse

from .importer import fill_from_text
from .statuses import ACTIVE_STATUSES, STATUSES, order_sql

TEXT_FIELDS = ("title", "company", "location", "salary", "source", "advert_url", "job_description", "notes")
DATE_FIELDS = ("date_applied", "deadline")

# Claude's latest fit rating for an application (NULL when it has never been analysed).
FIT_SQL = """(SELECT json_extract(d.analysis, '$.fit_rating') FROM ai_drafts d WHERE d.application_id = a.id
                 ORDER BY d.created_at DESC, d.id DESC LIMIT 1)"""
FIT_RATINGS = ("Strong", "Good", "Partial", "Weak")
FIT_RANK = "CASE " + FIT_SQL + " " + " ".join(
    f"WHEN '{r}' THEN {len(FIT_RATINGS) - i}" for i, r in enumerate(FIT_RATINGS)) + " END"

SORT_COLUMNS = {
    "fit": FIT_RANK,
    "added": "a.date_added",
    "applied": "a.date_applied",
    "deadline": "a.deadline",
    "status": order_sql("a.status"),
    "company": "a.company COLLATE NOCASE",
    "title": "a.title COLLATE NOCASE",
}

# Markers FTS5 wraps around matched words in snippets; swapped for <mark> after HTML-escaping.
SNIPPET_START, SNIPPET_END = "\x01", "\x02"


def now() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def today() -> str:
    return date.today().isoformat()


def clean_fields(raw: dict) -> dict:
    """Normalise user input: trim text, blank dates become NULL, bare URLs get https://."""
    data = {f: (raw.get(f) or "").strip() for f in TEXT_FIELDS}
    for f in DATE_FIELDS:
        data[f] = (raw.get(f) or "").strip() or None
    url = data["advert_url"]
    if url and not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        data["advert_url"] = "https://" + url
    return data


def create(conn, raw: dict, status="Saved", status_date=None, added_at=None, is_example=False) -> int:
    data = clean_fields(raw)
    fill_from_text(data)  # blank salary/closing date taken from the advert text, if it states them
    ts = added_at or now()
    cur = conn.execute(
        f"""INSERT INTO applications ({", ".join(data)}, jd_saved_at, status, date_added, updated_at, is_example)
            VALUES ({", ".join("?" * len(data))}, ?, ?, ?, ?, ?)""",
        [*data.values(), ts if data["job_description"] else None, status, ts, ts, int(is_example)],
    )
    app_id = cur.lastrowid
    change_status(conn, app_id, status, status_date or ts[:10])
    return app_id


def update(conn, app_id: int, raw: dict) -> None:
    data = clean_fields(raw)
    old = get(conn, app_id)
    jd_saved_at = old["jd_saved_at"]
    if data["job_description"] != old["job_description"]:
        jd_saved_at = now() if data["job_description"] else None
    sets = ", ".join(f"{f} = ?" for f in data)
    conn.execute(
        f"UPDATE applications SET {sets}, jd_saved_at = ?, updated_at = ? WHERE id = ?",
        [*data.values(), jd_saved_at, now(), app_id],
    )


def get(conn, app_id: int):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


# --- Status history -------------------------------------------------------

def change_status(conn, app_id: int, status: str, on_date: str = None, note: str = "") -> None:
    if status not in STATUSES:
        raise ValueError(f"Unknown status: {status}")
    on_date = on_date or today()
    conn.execute(
        "INSERT INTO status_history (application_id, status, changed_on, note, recorded_at) VALUES (?, ?, ?, ?, ?)",
        (app_id, status, on_date, note.strip(), now()),
    )
    conn.execute("UPDATE applications SET status = ?, updated_at = ? WHERE id = ?", (status, now(), app_id))
    if status == "Applied":
        # First time it's marked Applied, fill in the applied date if it's blank.
        conn.execute("UPDATE applications SET date_applied = ? WHERE id = ? AND date_applied IS NULL", (on_date, app_id))


def history(conn, app_id: int):
    return conn.execute(
        "SELECT * FROM status_history WHERE application_id = ? ORDER BY changed_on, id", (app_id,)
    ).fetchall()


def delete_history_entry(conn, app_id: int, entry_id: int) -> None:
    """Remove a mistaken log entry; current status falls back to the latest remaining entry."""
    conn.execute("DELETE FROM status_history WHERE id = ? AND application_id = ?", (entry_id, app_id))
    latest = conn.execute(
        "SELECT status FROM status_history WHERE application_id = ? ORDER BY changed_on DESC, id DESC LIMIT 1",
        (app_id,),
    ).fetchone()
    if latest:
        conn.execute("UPDATE applications SET status = ?, updated_at = ? WHERE id = ?", (latest["status"], now(), app_id))


# --- Trash (soft delete) --------------------------------------------------

def move_to_trash(conn, app_id: int) -> None:
    conn.execute("UPDATE applications SET deleted_at = ? WHERE id = ?", (now(), app_id))


def restore(conn, app_id: int) -> None:
    conn.execute("UPDATE applications SET deleted_at = NULL WHERE id = ?", (app_id,))


def delete_forever(conn, app_id: int) -> None:
    """Hard delete of the database rows. Caller is responsible for removing files on disk."""
    conn.execute("DELETE FROM applications WHERE id = ?", (app_id,))


# --- Listing, filtering and search ---------------------------------------

def fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: every word must match, as a prefix."""
    words = re.findall(r"\w+", text or "", re.UNICODE)
    return " ".join(f'"{w}"*' for w in words)


def list_applications(conn, status="", company="", date_field="added", date_from="", date_to="",
                      q="", sort="", direction="", fit="", trash=False):
    where = ["a.deleted_at IS NOT NULL" if trash else "a.deleted_at IS NULL"]
    params = []
    joins = ""
    snippet = "NULL"

    if status == "active":
        where.append(f"a.status IN ({', '.join('?' * len(ACTIVE_STATUSES))})")
        params += ACTIVE_STATUSES
    elif status in STATUSES:
        where.append("a.status = ?")
        params.append(status)
    elif status != "all" and not trash:
        where.append("a.status != 'Archived'")  # default view hides archived records

    if company:
        escaped = company.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("a.company LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped}%")

    if fit in FIT_RATINGS:
        where.append(f"{FIT_SQL} = ?")
        params.append(fit)
    elif fit == "good+":
        where.append(f"{FIT_SQL} IN ('Strong', 'Good')")
    elif fit == "rated":
        where.append(f"{FIT_SQL} IS NOT NULL")
    elif fit == "unrated":
        where.append(f"{FIT_SQL} IS NULL")

    date_col = "a.date_applied" if date_field == "applied" else "substr(a.date_added, 1, 10)"
    if date_from:
        where.append(f"{date_col} >= ?")
        params.append(date_from)
    if date_to:
        where.append(f"{date_col} <= ?")
        params.append(date_to)

    match = fts_query(q)
    if match:
        joins = "JOIN applications_fts ON applications_fts.rowid = a.id"
        where.append("applications_fts MATCH ?")
        params.append(match)
        snippet = f"snippet(applications_fts, -1, '{SNIPPET_START}', '{SNIPPET_END}', '…', 14)"

    if sort in SORT_COLUMNS:
        col = SORT_COLUMNS[sort]
        direction = "ASC" if direction == "asc" else "DESC"
        order = f"({col}) IS NULL, {col} {direction}, a.id DESC"  # blanks always last
    elif match:
        order = "applications_fts.rank"
    else:
        order = "a.date_added DESC, a.id DESC"

    sql = f"""
        SELECT a.*, {snippet} AS snippet,
               (SELECT COUNT(*) FROM attachments t WHERE t.application_id = a.id AND t.deleted_at IS NULL) AS attachment_count,
               EXISTS (SELECT 1 FROM ai_drafts d WHERE d.application_id = a.id) AS has_ai_draft,
               {FIT_SQL} AS fit_rating
        FROM applications a {joins}
        WHERE {" AND ".join(where)}
        ORDER BY {order}
    """
    return conn.execute(sql, params).fetchall()


TRACKING_PARAMS = re.compile(r"^(utm_.*|ref|refid|trk|trackingid|src|source|gh_src|lever-source.*|fbclid|gclid)$", re.I)


def _url_key(url: str) -> str:
    """Comparable form of a link: no scheme/www, trailing slash, fragment or tracking parameters."""
    parsed = urlparse((url or "").strip())
    query = sorted((k, v) for k, v in parse_qsl(parsed.query) if not TRACKING_PARAMS.match(k))
    host = re.sub(r"^www\.", "", parsed.netloc.lower())
    return f"{host}{parsed.path.rstrip('/')}?{urlencode(query)}" if host else ""


def find_by_url(conn, url: str):
    """Existing record with the same advert link (ignoring http/www, tracking parameters and trailing slash)."""
    key = _url_key(url)
    if not key:
        return None
    for row in conn.execute("SELECT * FROM applications WHERE advert_url != '' ORDER BY deleted_at IS NOT NULL, id"):
        if _url_key(row["advert_url"]) == key:
            return row
    return None


def companies(conn):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT company FROM applications WHERE deleted_at IS NULL ORDER BY company COLLATE NOCASE")]


def has_examples(conn) -> bool:
    return conn.execute("SELECT 1 FROM applications WHERE is_example = 1 LIMIT 1").fetchone() is not None
