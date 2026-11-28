"""Job search: fetch listings from job sites, merge duplicates, and keep them for browsing.

refresh()  -> fetches from each enabled source that's due, and stores what it finds
results()  -> the stored listings, filtered and sorted (near you first)
track()    -> turns a listing into an application in the tracker
dismiss()  -> hides a listing for good (it won't come back on the next refresh)

Searching never goes online: it filters what the last refresh stored. Sources are fetched in
parallel, but each one is polite on its own (see http.py).
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .. import importer, keychain, records, settings
from ..records import now
from . import http
from .listing import AREA_ORDER, AREAS, Home, area, fingerprint, is_it_role, work_details
from .sources import BY_KEY, DEFAULT_RADIUS, DEFAULT_TERMS, SOURCES, Context

KEY_SERVICE = "Job Tracker (job search)"
KEY_ENV = {"reed": "JOBTRACKER_REED_KEY", "adzuna": "JOBTRACKER_ADZUNA_KEY"}
KEEP_DAYS = 45  # listings not seen for this long are removed (unless tracked or dismissed)


# --- Settings and keys ----------------------------------------------------------

def _split(text):
    return tuple(t.strip() for t in (text or "").replace("\n", ",").split(",") if t.strip())


def area_settings(conn) -> dict:
    """Your area: places to search around, extra places/postcodes that count as near, and the radius."""
    try:
        radius = int(settings.get(conn, "search_radius", str(DEFAULT_RADIUS)))
    except ValueError:
        radius = DEFAULT_RADIUS
    return {"places": settings.get(conn, "search_places"), "nearby": settings.get(conn, "search_nearby"),
            "radius": radius if 1 <= radius <= 100 else DEFAULT_RADIUS}


def home(conn) -> Home:
    a = area_settings(conn)
    return Home.parse(a["places"], a["nearby"])


def save_area(conn, places, nearby, radius) -> bool:
    """Store your area. Returns True if it changed (stored listings are then sorted into areas again)."""
    before = area_settings(conn)
    settings.put(conn, "search_places", ", ".join(_split(places)))
    settings.put(conn, "search_nearby", ", ".join(_split(nearby)))
    settings.put(conn, "search_radius", str(radius))
    changed = area_settings(conn) != before
    if changed:
        reclassify(conn)  # listings found around the old places count as near only if they still match
    return changed


def context(conn) -> Context:
    a = area_settings(conn)
    # Postcodes can't be searched around, only matched: they stay out of the search places.
    places = tuple(p for p in _split(a["places"]) if not Home.parse(p).postcodes)
    return Context(terms=_split(settings.get(conn, "search_terms", "")) or DEFAULT_TERMS,
                   reed_key=api_key("reed") or "", adzuna_id=settings.get(conn, "adzuna_app_id"),
                   adzuna_key=api_key("adzuna") or "", places=places, radius=a["radius"])


def api_key(name):
    return keychain.load(name, service=KEY_SERVICE, env_var=KEY_ENV[name])


def save_api_key(name, value):
    keychain.save(name, value.strip(), service=KEY_SERVICE)


def forget_api_key(name):
    keychain.delete(name, service=KEY_SERVICE)


def ready(source, ctx) -> bool:
    """Has the source got the keys it needs?"""
    return all(getattr(ctx, field) for field in source.needs)


# --- Source state ---------------------------------------------------------------------

def source_rows(conn) -> dict:
    """{key: row} for every known source, creating rows for new ones."""
    for s in SOURCES:
        conn.execute("INSERT OR IGNORE INTO search_sources (key) VALUES (?)", (s.key,))
    return {r["key"]: r for r in conn.execute("SELECT * FROM search_sources")}


def set_enabled(conn, key, enabled: bool):
    if key in BY_KEY:
        source_rows(conn)
        conn.execute("UPDATE search_sources SET enabled = ?, blocked_until = NULL WHERE key = ?", (int(enabled), key))


def due(source, row, ctx, force=False) -> str:
    """'' if the source should be fetched now, otherwise the reason it's skipped."""
    if source.fetch is None:
        return "email"
    if not row["enabled"]:
        return "off"
    if not ready(source, ctx):
        return "needs key"
    if row["blocked_until"] and row["blocked_until"] > now():
        return "blocked"
    if not force and row["last_ok"]:
        next_ok = datetime.fromisoformat(row["last_ok"]) + timedelta(hours=source.every_hours)
        if datetime.now() < next_ok:
            return "fresh"
    return ""


# --- Refresh ---------------------------------------------------------------------------

def _fetch_one(source, ctx):
    started = time.monotonic()
    try:
        return source.key, source.fetch(ctx), "", None, time.monotonic() - started
    except http.Blocked as e:
        return source.key, [], str(e), e.retry_after_hours, time.monotonic() - started
    except http.FetchError as e:
        return source.key, [], str(e), None, time.monotonic() - started
    except Exception as e:  # a site changed its format: report it, don't break the whole refresh
        return source.key, [], f"Unexpected response ({type(e).__name__}: {e})"[:300], None, time.monotonic() - started


def refresh(conn, force=False, only=None) -> dict:
    """Fetch every due source. Returns {'added': n, 'seen': n, 'errors': {key: message}, 'fetched': [keys]}."""
    ctx = context(conn)
    rows = source_rows(conn)
    todo = [s for s in SOURCES if (only is None or s.key in only) and not due(s, rows[s.key], ctx, force)]
    http.reset()
    started = now()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda s: _fetch_one(s, ctx), todo))
    summary = {"added": 0, "seen": 0, "errors": {}, "fetched": [s.key for s in todo]}
    for key, listings, error, blocked_hours, seconds in results:
        added = store(conn, listings) if listings else {"added": 0, "seen": 0}
        summary["added"] += added["added"]
        summary["seen"] += added["seen"]
        record_run(conn, key, started, seconds, len(listings), added["added"], error, blocked_hours)
        if error:
            summary["errors"][key] = error
    prune(conn)
    settings.put(conn, "search_last_refresh", started)
    return summary


def record_run(conn, key, started, seconds, found, added, error="", blocked_hours=None):
    conn.execute("INSERT INTO search_runs (source, started_at, seconds, found, added, error) VALUES (?, ?, ?, ?, ?, ?)",
                 (key, started, round(seconds, 2), found, added, error))
    blocked = (datetime.now() + timedelta(hours=blocked_hours)).replace(microsecond=0).isoformat(sep=" ") \
        if blocked_hours else None
    if error:
        conn.execute("UPDATE search_sources SET last_run = ?, last_error = ?, blocked_until = ? WHERE key = ?",
                     (started, error, blocked, key))
    else:
        conn.execute("UPDATE search_sources SET last_run = ?, last_ok = ?, last_count = ?, last_error = '', "
                     "blocked_until = NULL WHERE key = ?", (started, started, found, key))


def scan_alerts(conn, days=14) -> dict:
    """Read Civil Service Jobs alert emails. Raises email_import.NotConfigured / mailbox.MailError."""
    from . import alerts
    started, t0 = now(), time.monotonic()
    source_rows(conn)
    try:
        listings = alerts.scan(conn, days)
    except Exception as e:
        record_run(conn, "csj_alerts", started, time.monotonic() - t0, 0, 0, str(e)[:300])
        raise
    added = store(conn, listings)
    record_run(conn, "csj_alerts", started, time.monotonic() - t0, len(listings), added["added"])
    return {"found": len(listings), **added}


# --- Storing ------------------------------------------------------------------------------

def classify(listing, near_you=Home()):
    """(area, work details) for a listing, or None if it should be skipped (not in the UK, not IT)."""
    source = BY_KEY.get(listing.source)
    where = area(listing.location, listing.remote, listing.description, assume_uk=bool(source and source.uk_only),
                 home=near_you, near=listing.near)
    if where == "abroad":
        return None
    if not (source and source.it_only) and not is_it_role(listing.title):
        return None
    return where, work_details(listing.title, listing.salary, listing.description, listing.work_type)


def store(conn, listings) -> dict:
    counts = {"added": 0, "seen": 0}
    ts = now()
    near_you = home(conn)
    for item in listings:
        if not item.title or not item.url:
            continue
        found = classify(item, near_you)
        if not found:
            continue
        where, work = found
        fp = fingerprint(item.title, item.company, where)
        row = conn.execute("SELECT * FROM search_results WHERE fingerprint = ? OR url = ? "
                           "ORDER BY fingerprint = ? DESC LIMIT 1", (fp, item.url, fp)).fetchone()
        if row:
            links = json.loads(row["links"] or "{}")
            links.setdefault(item.source, item.url)
            # Fill in anything the first source didn't have; keep your dismiss/track decisions.
            fill = {"company": item.company, "location": item.location, "salary": item.salary,
                    "description": item.description, "posted_on": item.posted_on, **work}
            sets = {k: v for k, v in fill.items() if v and not row[k]}
            if item.posted_on and row["posted_on"] and item.posted_on < row["posted_on"]:
                sets["posted_on"] = item.posted_on  # the earliest date any site gives
            sets.update(links=json.dumps(links), last_seen=ts)
            conn.execute(f"UPDATE search_results SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                         [*sets.values(), row["id"]])
            counts["seen"] += 1
        else:
            conn.execute(
                """INSERT INTO search_results (fingerprint, title, company, location, area, salary, day_rate,
                       work_type, ir35, description, url, links, posted_on, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (fp, item.title.strip()[:200], item.company.strip()[:120], item.location.strip()[:200], where,
                 item.salary.strip()[:100], work["day_rate"], work["work_type"], work["ir35"], item.description,
                 item.url, json.dumps({item.source: item.url}), item.posted_on or None, ts, ts))
            counts["added"] += 1
    return counts


def reclassify(conn):
    """Work out each stored listing's area again, after you change your area."""
    near_you = home(conn)
    for r in conn.execute("SELECT id, location, description, area, links FROM search_results").fetchall():
        keys = json.loads(r["links"] or "{}")
        uk_only = any(BY_KEY[k].uk_only for k in keys if k in BY_KEY)
        where = area(r["location"], r["area"] == "remote", r["description"], assume_uk=uk_only, home=near_you)
        if where == "abroad":
            where = "uk" if r["area"] in ("near", "uk") else r["area"]  # it passed before: don't lose it
        if where != r["area"]:
            conn.execute("UPDATE search_results SET area = ? WHERE id = ?", (where, r["id"]))


def prune(conn):
    cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).replace(microsecond=0).isoformat(sep=" ")
    conn.execute("DELETE FROM search_results WHERE state = 'active' AND last_seen < ?", (cutoff,))
    conn.execute("DELETE FROM search_runs WHERE started_at < ?", (cutoff,))


# --- Browsing ------------------------------------------------------------------------------

WHERE_CHOICES = {
    "near_remote": ("Near you and remote", ("near", "remote")),
    "near": ("Near you only", ("near",)),
    "remote": ("Remote only", ("remote",)),
    "uk": ("Anywhere in the UK", AREA_ORDER),
}
DEFAULT_WHERE = "near_remote"


def results(conn, q="", where=DEFAULT_WHERE, work="", days=30, show="active"):
    areas = WHERE_CHOICES.get(where, WHERE_CHOICES[DEFAULT_WHERE])[1]
    sql = [f"SELECT * FROM search_results WHERE state = ? AND area IN ({','.join('?' * len(areas))})"]
    args = [show if show in ("active", "dismissed", "tracked") else "active", *areas]
    if work in ("permanent", "contract"):
        sql.append("AND work_type IN (?, '')" if work == "permanent" else "AND work_type = ?")
        args.append(work)
    if days:
        since = (datetime.now() - timedelta(days=int(days))).date().isoformat()
        sql.append("AND COALESCE(posted_on, substr(first_seen, 1, 10)) >= ?")
        args.append(since)
    for word in q.split():
        sql.append("AND (title LIKE ? OR company LIKE ? OR description LIKE ? OR location LIKE ?)")
        args += [f"%{word}%"] * 4
    order = " ".join(f"WHEN '{a}' THEN {i}" for i, a in enumerate(AREA_ORDER))
    sql.append(f"ORDER BY CASE area {order} END, COALESCE(posted_on, substr(first_seen, 1, 10)) DESC, id DESC")
    rows = conn.execute(" ".join(sql), args).fetchall()
    return [_decorate(r) for r in rows]


def _decorate(row):
    d = dict(row)
    d["links"] = json.loads(d["links"] or "{}")
    d["source_names"] = [BY_KEY[k].name if k in BY_KEY else k for k in d["links"]]
    d["area_label"] = AREAS.get(d["area"], d["area"])
    return d


def area_counts(conn, show="active") -> dict:
    return {r[0]: r[1] for r in conn.execute(
        "SELECT area, COUNT(*) FROM search_results WHERE state = ? GROUP BY area", (show,))}


def get(conn, result_id):
    return conn.execute("SELECT * FROM search_results WHERE id = ?", (result_id,)).fetchone()


def dismiss(conn, result_id, undo=False):
    conn.execute("UPDATE search_results SET state = ? WHERE id = ? AND state != 'tracked'",
                 ("active" if undo else "dismissed", result_id))


def track(conn, result_id) -> int:
    """Create an application from a listing (status Saved). Returns its id; reuses an existing one."""
    row = get(conn, result_id)
    if row is None:
        raise KeyError(result_id)
    if row["application_id"] and records.get(conn, row["application_id"]):
        return row["application_id"]
    existing = records.find_by_url(conn, row["url"])
    if existing and existing["deleted_at"] is None:
        app_id = existing["id"]
    else:
        names = ", ".join(_decorate(row)["source_names"])
        pay = row["salary"]
        if row["day_rate"] and row["day_rate"] not in pay:
            pay = " · ".join(x for x in (pay, row["day_rate"]) if x)
        work = {"permanent": "Permanent", "contract": "Contract"}.get(row["work_type"], "")
        if row["ir35"]:
            work += f" ({row['ir35']} IR35)"
        app_id = records.create(conn, {
            "title": row["title"], "company": row["company"] or "(company not given)",
            "location": row["location"], "salary": pay, "advert_url": row["url"],
            "source": importer.guess_source(row["url"]) or "Job board",
            "job_description": row["description"],
            "notes": "\n".join(x for x in (f"Found in job search via {names} on {records.today()}.", work) if x),
        })
    conn.execute("UPDATE search_results SET state = 'tracked', application_id = ? WHERE id = ?", (app_id, result_id))
    return app_id


def enrich(conn, app_id) -> bool:
    """Replace a short listing summary with the full advert, if the advert page has one."""
    app = records.get(conn, app_id)
    if not app or not app["advert_url"] or len(app["job_description"] or "") >= 1200:
        return False
    try:
        fetched = importer.import_from_url(app["advert_url"]).fields
    except importer.ImportFailed:
        return False
    full = fetched.get("job_description") or ""
    if len(full) <= len(app["job_description"] or ""):
        return False
    merged = {k: app[k] for k in records.TEXT_FIELDS + records.DATE_FIELDS}
    merged["job_description"] = full
    for k in ("salary", "location", "deadline"):
        if fetched.get(k) and not merged.get(k):
            merged[k] = fetched[k]
    records.update(conn, app_id, merged)
    return True


def status(conn) -> list:
    """Per-source status for the Sources page."""
    ctx = context(conn)
    rows = source_rows(conn)
    out = []
    for s in SOURCES:
        r = rows[s.key]
        out.append({"source": s, "row": r, "ready": ready(s, ctx), "skip": due(s, r, ctx)})
    return out
