"""Routes for "Import from email": settings, scan, review and apply."""
from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from . import email_import, keychain, mailbox
from .web import get_db

bp = Blueprint("email", __name__, url_prefix="/email")


@bp.get("/")
def review():
    conn = get_db()
    acct = email_import.account(conn)
    configured = bool(acct["address"] and keychain.load(acct["address"]))
    rows = [(c, email_import.plan(conn, c)) for c in email_import.candidates(conn)]
    return render_template("email.html", acct=acct, configured=configured, rows=rows,
                           keychain_available=keychain.available())


@bp.post("/settings")
def save_settings():
    conn = get_db()
    try:
        email_import.configure(conn, request.form.get("address", ""), request.form.get("password", ""),
                               request.form.get("host", ""))
        flash(f"Connected. Your App Password is stored in {keychain.STORE_NAME}.")
    except mailbox.MailError as e:
        flash(str(e), "error")
    except Exception as e:  # e.g. no password store
        flash(f"Couldn't save the password to {keychain.STORE_NAME}: {e}", "error")
    return redirect(url_for("email.review"))


@bp.post("/forget")
def forget():
    email_import.forget(get_db())
    flash(f"Email disconnected and the saved password removed from {keychain.STORE_NAME}.")
    return redirect(url_for("email.review"))


@bp.post("/scan")
def scan():
    days = max(1, min(int(request.form.get("days") or 10), 90))
    try:
        n = email_import.scan(get_db(), days)
        flash(f"Found {n} new job email{'s' if n != 1 else ''} in the last {days} days." if n
              else f"No new job emails in the last {days} days.")
    except email_import.NotConfigured:
        flash("Connect your email account first.", "error")
    except mailbox.MailError as e:
        flash(str(e), "error")
    return redirect(url_for("email.review"))


@bp.post("/apply")
def apply():
    conn = get_db()
    picked = {int(x) for x in request.form.getlist("pick")}
    edits = {}
    for cid in picked:
        edit = {k: request.form.get(f"{k}_{cid}", "").strip() for k in ("company", "title")}
        edits[cid] = {k: v for k, v in edit.items() if v}
    result = email_import.apply(conn, current_app.config["DATA_DIR"], picked, edits)
    conn.commit()  # save the decisions before the (slower) advert fetching below
    enriched = email_import.enrich(conn, result["created"])
    parts = []
    if result["created"]:
        parts.append(f"added {len(result['created'])} application{'s' if len(result['created']) != 1 else ''}"
                     + (f" ({enriched} filled in from the advert)" if enriched else ""))
    if result["updated"]:
        parts.append(f"updated {len(result['updated'])} status{'es' if len(result['updated']) != 1 else ''}")
    if result["dismissed"]:
        parts.append(f"dismissed {result['dismissed']}")
    flash(("Done: " + ", ".join(parts) + ".") if parts else "Nothing to do.")
    return redirect(url_for("main.index"))
