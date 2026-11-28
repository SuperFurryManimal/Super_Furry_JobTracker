"""Routes for Job search: browse listings, refresh, track or dismiss, and manage sources."""
from datetime import datetime, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import email_import, keychain, mailbox, settings
from . import search
from .records import now
from .search.listing import AREAS
from .search.sources import DEFAULT_TERMS
from .web import get_db, remembered_filters

bp = Blueprint("search", __name__, url_prefix="/search")

FILTERS = ("q", "where", "work", "days", "show")
DAY_CHOICES = {"7": "Last 7 days", "14": "Last 14 days", "30": "Last 30 days", "0": "Any time"}


def _filters():
    f = {k: request.args.get(k, "").strip() for k in FILTERS}
    f["where"] = f["where"] if f["where"] in search.WHERE_CHOICES else search.DEFAULT_WHERE
    f["days"] = f["days"] if f["days"] in DAY_CHOICES else "30"
    f["show"] = f["show"] if f["show"] in ("active", "dismissed", "tracked") else "active"
    return f


def _back():
    """Return to the search page with the same filters (only ever to a /search address)."""
    nxt = request.form.get("next", "")
    return redirect(nxt if nxt.startswith("/search") and "//" not in nxt else url_for("search.page"))


def _seen_marker(conn):
    """Listings first seen after this time get a "New" badge. Moves on when you come back after a break."""
    viewed_at = settings.get(conn, "search_viewed_at")
    before = settings.get(conn, "search_viewed_before", viewed_at)
    stale = not viewed_at or datetime.fromisoformat(viewed_at) < datetime.now() - timedelta(minutes=30)
    if stale:
        before = viewed_at or ""
        settings.put(conn, "search_viewed_before", before)
    settings.put(conn, "search_viewed_at", now())
    return before


@bp.get("/")
def page():
    saved = remembered_filters("search_filters", FILTERS)
    if saved:
        return redirect(url_for("search.page", **saved))
    conn = get_db()
    f = _filters()
    rows = search.results(conn, q=f["q"], where=f["where"], work=f["work"], days=int(f["days"]), show=f["show"])
    ctx = search.context(conn)
    missing_keys = [s.name for s in search.SOURCES if s.needs and not search.ready(s, ctx)]
    return render_template(
        "search.html", rows=rows, filters=f, new_since=_seen_marker(conn),
        where_choices=search.WHERE_CHOICES, day_choices=DAY_CHOICES, areas=AREAS,
        counts=search.area_counts(conn, f["show"]), missing_keys=missing_keys, has_area=bool(search.home(conn)),
        last_refresh=settings.get(conn, "search_last_refresh"),
        filtering=bool(f["q"] or f["work"] or f["where"] != search.DEFAULT_WHERE or f["days"] != "30"),
    )


@bp.post("/refresh")
def refresh():
    conn = get_db()
    result = search.refresh(conn, force=bool(request.form.get("force")))
    if not result["fetched"]:
        flash("Everything was fetched recently, so nothing was due. Use “Fetch everything now” on the Sources "
              "page to override.")
    else:
        msg = f"Checked {len(result['fetched'])} source{'s' if len(result['fetched']) != 1 else ''}: " \
              f"{result['added']} new listing{'s' if result['added'] != 1 else ''}."
        flash(msg)
        if result["errors"]:
            names = ", ".join(search.BY_KEY[k].name for k in result["errors"])
            flash(f"Couldn't fetch from {names}. See the Sources page for details.", "error")
    return _back()


@bp.post("/alerts")
def scan_alerts():
    conn = get_db()
    try:
        r = search.scan_alerts(conn, days=max(1, min(int(request.form.get("days") or 14), 60)))
        flash(f"Read Civil Service Jobs alerts: {r['found']} job{'s' if r['found'] != 1 else ''} found, "
              f"{r['added']} new.")
    except email_import.NotConfigured:
        flash("Connect your email on the “Import from email” page first.", "error")
    except mailbox.MailError as e:
        flash(str(e), "error")
    return _back()


@bp.post("/<int:result_id>/track")
def track(result_id):
    conn = get_db()
    try:
        app_id = search.track(conn, result_id)
    except KeyError:
        flash("That listing no longer exists.", "error")
        return _back()
    conn.commit()  # keep the new application even if fetching the full advert fails
    full = search.enrich(conn, app_id)
    flash("Added to your applications as Saved, with the full advert." if full else
          "Added to your applications as Saved. Only the listing's summary was available; "
          "paste the full advert in if you need it.")
    return redirect(url_for("main.detail", app_id=app_id))


@bp.post("/<int:result_id>/dismiss")
def dismiss(result_id):
    search.dismiss(get_db(), result_id, undo=bool(request.form.get("undo")))
    return _back()


# --- Sources -------------------------------------------------------------------------

@bp.get("/sources")
def sources():
    conn = get_db()
    return render_template(
        "search_sources.html", sources=search.status(conn),
        has_reed=bool(search.api_key("reed")), has_adzuna=bool(search.api_key("adzuna")),
        adzuna_id=settings.get(conn, "adzuna_app_id"), terms=settings.get(conn, "search_terms"),
        default_terms=", ".join(DEFAULT_TERMS), keychain_available=keychain.available(),
        area=search.area_settings(conn),
        email_connected=bool(email_import.account(conn)["address"]),
        alerts_last_scan=settings.get(conn, "search_alerts_last_scan"),
        runs=conn.execute("SELECT * FROM search_runs ORDER BY id DESC LIMIT 30").fetchall(),
    )


@bp.post("/sources/keys")
def save_keys():
    conn = get_db()
    form = request.form
    try:
        if form.get("reed_key", "").strip():
            search.save_api_key("reed", form["reed_key"])
        if form.get("adzuna_key", "").strip():
            search.save_api_key("adzuna", form["adzuna_key"])
    except Exception as e:  # e.g. no password store
        flash(f"Couldn't save the key to {keychain.STORE_NAME}: {e}", "error")
        return redirect(url_for("search.sources"))
    if "adzuna_id" in form:
        settings.put(conn, "adzuna_app_id", form["adzuna_id"].strip())
    flash(f"Saved. Keys are stored in {keychain.STORE_NAME}.")
    return redirect(url_for("search.sources"))


@bp.post("/sources/forget/<name>")
def forget_key(name):
    if name in ("reed", "adzuna"):
        search.forget_api_key(name)
        flash(f"{name.title()} key removed from {keychain.STORE_NAME}.")
    return redirect(url_for("search.sources"))


@bp.post("/sources/terms")
def save_terms():
    terms = ", ".join(t.strip() for t in request.form.get("terms", "").replace("\n", ",").split(",") if t.strip())
    settings.put(get_db(), "search_terms", terms)
    flash("Search terms saved. They're used for Reed on the next refresh.")
    return redirect(url_for("search.sources"))


@bp.post("/sources/area")
def save_area():
    try:
        radius = max(1, min(int(request.form.get("radius") or search.DEFAULT_RADIUS), 100))
    except ValueError:
        radius = search.DEFAULT_RADIUS
    changed = search.save_area(get_db(), request.form.get("places", ""), request.form.get("nearby", ""), radius)
    flash("Your area is saved. Listings you already have were sorted again; refresh to search around it."
          if changed else "Your area is saved.")
    return redirect(url_for("search.sources"))


@bp.post("/sources/<key>/toggle")
def toggle(key):
    search.set_enabled(get_db(), key, request.form.get("enabled") == "1")
    return redirect(url_for("search.sources"))


@bp.post("/sources/fetch-all")
def fetch_all():
    conn = get_db()
    result = search.refresh(conn, force=True)
    flash(f"Fetched {len(result['fetched'])} sources: {result['added']} new listings."
          + (f" {len(result['errors'])} had problems (below)." if result["errors"] else ""))
    return redirect(url_for("search.sources"))
