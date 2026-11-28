"""HTTP routes. Thin layer: parse the request, call a module, render or redirect."""
import io
import tempfile
from datetime import datetime

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
                   request, send_file, session, url_for)

from . import ai, attachments, contacts, db, exports, home, importer, keychain, merge, previews, records, seed, ui
from .statuses import SOURCES, STATUSES

bp = Blueprint("main", __name__)


# --- Database per request -------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = db.connect(current_app.config["DB_PATH"])
    return g.db


@bp.after_app_request
def commit_on_success(response):
    # Every successful request commits its changes; errors roll back.
    if "db" in g:
        g.db.commit() if response.status_code < 400 else g.db.rollback()
    return response


@bp.teardown_app_request
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@bp.app_context_processor
def template_globals():
    def url_with(**changes):
        """Current URL with some query args replaced (used for sort links)."""
        args = request.args.to_dict()
        args.update({k: v for k, v in changes.items() if v is not None})
        return url_for(request.endpoint, **(request.view_args or {}), **args)
    try:
        prefs = ui.prefs(get_db())
    except Exception:  # e.g. an error page before the database is reachable: fall back to defaults
        prefs = dict(ui.DEFAULTS)
    return {"STATUSES": STATUSES, "SOURCES": SOURCES, "url_with": url_with, "ui_prefs": prefs,
            "LAYOUTS": ui.LAYOUTS, "THEMES": ui.THEMES, "TRACK_LABELS": ui.TRACK_LABELS, "CONSOLE_THEMES": ui.CONSOLE_THEMES,
            "SECRET_STORE": keychain.STORE_NAME, "TEXTUTIL": previews.HAS_TEXTUTIL,
            "FIT_RATINGS": records.FIT_RATINGS}


def back_to(default: str):
    """Redirect to the form's `next` (a path on this site only), else to `default`."""
    target = request.form.get("next") or request.args.get("next") or ""
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return redirect(target)
    return redirect(default)


def load_app(app_id):
    app = records.get(get_db(), app_id)
    if app is None:
        abort(404)
    return app


# --- List & search --------------------------------------------------------

FILTER_ARGS = ("q", "status", "fit", "company", "date_field", "date_from", "date_to", "sort", "direction")


def remembered_filters(key, names):
    """Remember the filters a page was last shown with, so coming back to it keeps them.

    A request that carries any filter field (even empty, as the form and the Clear links send) is
    explicit: its non-empty values are saved under `key`. A bare visit returns what was saved, for
    the caller to redirect to; None means show the page as asked.
    """
    if any(k in request.args for k in names):
        saved = {k: v for k in names if (v := request.args.get(k, "").strip())}
        if saved:
            session[key] = saved
        else:
            session.pop(key, None)
        return None
    return session.get(key)


@bp.get("/")
def index():
    conn = get_db()
    prefs = ui.prefs(conn)
    if (request.args.get("view") or prefs["layout"]) == "table":
        saved = remembered_filters("list_filters", FILTER_ARGS)
        if saved:
            return redirect(url_for("main.index", view="table", **saved))
    filters = {k: request.args.get(k, "").strip() for k in FILTER_ARGS}
    filtering = any(filters[k] for k in ("q", "status", "fit", "company", "date_from", "date_to"))
    view = request.args.get("view") or prefs["layout"]
    if view not in ui.LAYOUTS or filtering or filters["sort"]:
        view = "table"  # searching, filtering and sorting always use the table
    session["home_view"] = view  # the detail page's back link returns to this layout
    common = {"view": view, "has_examples": records.has_examples(conn),
              "trash_count": len(records.list_applications(conn, trash=True))}

    if view == "table":
        return render_template(
            "list.html", apps=records.list_applications(conn, **filters), filters=filters,
            filtering=filtering, companies=records.companies(conn), **common)

    chase_days = prefs["chase_days"]
    apps = home.load(conn)
    today_list = home.inbox(conn, apps, chase_days)
    common.update(chase_days=chase_days, next_step=lambda a: home.next_step(a, chase_days))

    if view == "inbox":
        return render_template("home_inbox.html", t=today_list, cache=ai.cache_state(conn), **common)

    by_id = {a["id"]: a for a in apps}
    selected = by_id.get(request.args.get("id", type=int))
    if view == "board":
        lanes = request.args.get("lanes", "1" if prefs["board_lanes"] else "0") == "1"
        return render_template(
            "home_board.html", board=home.board(apps, lanes), lanes=lanes, selected=selected,
            history=records.history(conn, selected["id"]) if selected else [], **common)

    sections = home.split_sections(apps, today_list)
    if selected is None:
        selected = next((row for sec in sections if not sec.get("collapsed") for row in sec["rows"]), None)
    history = records.history(conn, selected["id"]) if selected else []
    return render_template(
        "home_split.html", sections=sections, selected=selected, history=history,
        reached=home.stage_dates(history), pipeline=home.PIPELINE,
        files=attachments.for_application(conn, selected["id"]) if selected else [],
        contacts=contacts.for_application(conn, selected["id"]) if selected else [], **common)


# --- Settings & quick actions from the home pages ---------------------------

@bp.get("/settings")
def settings_page():
    return render_template("settings.html", prefs=ui.prefs(get_db()), chase_choices=ui.CHASE_CHOICES)


@bp.get("/console")
def console():
    """The fullscreen console for the themes in ui.CONSOLE_THEMES: one page that goes fullscreen and shows the app in a frame inside it.

    Browsers leave fullscreen whenever the page changes, and every link here loads a new page, so the
    pages load inside the frame instead and the console itself never changes. Only this app's own pages
    can be loaded into it.
    """
    target = request.args.get("next", "/")
    if not target.startswith("/") or target.startswith("//") or "\\" in target or target.startswith("/console"):
        target = "/"
    theme = ui.prefs(get_db())["theme"]
    return render_template("console.html", next_url=target,
                           theme=theme if theme in ui.CONSOLE_THEMES else ui.CONSOLE_THEMES[0])


@bp.post("/settings")
def save_settings():
    ui.save(get_db(), request.form)
    flash("Settings saved.")
    return redirect(url_for("main.settings_page"))


@bp.post("/applications/<int:app_id>/snooze")
def snooze(app_id):
    app = load_app(app_id)
    days = request.form.get("days", type=int) or 3
    until = datetime.strptime(merge.snooze(get_db(), app_id, max(1, min(days, 60))), "%Y-%m-%d")
    flash(f"Snoozed “{app['title']}” until {until.day} {until:%b}.")
    return back_to(url_for("main.index"))


@bp.post("/applications/<int:app_id>/follow-up")
def follow_up(app_id):
    app = load_app(app_id)
    merge.log_follow_up(get_db(), app_id, ui.prefs(get_db())["chase_days"])
    flash(f"Logged a follow-up on “{app['title']}”. It’s added to the notes.")
    return back_to(url_for("main.index"))


@bp.post("/applications/<int:app_id>/notes")
def save_notes(app_id):
    load_app(app_id)
    merge.set_notes(get_db(), app_id, request.form.get("notes", ""))
    flash("Notes saved.")
    return back_to(url_for("main.detail", app_id=app_id))


@bp.post("/applications/<int:app_id>/merge")
def merge_into(app_id):
    keep = load_app(app_id)
    other = load_app(request.form.get("other", type=int) or 0)
    if other["id"] == keep["id"] or other["deleted_at"]:
        abort(400)
    merge.merge(get_db(), current_app.config["DATA_DIR"], keep["id"], other["id"])
    flash(f"Merged the two “{keep['title']}” records. The empty copy is in the Trash.")
    return back_to(url_for("main.detail", app_id=keep["id"]))


@bp.post("/duplicates/dismiss")
def dismiss_duplicate():
    first, second = request.form.get("first", type=int), request.form.get("second", type=int)
    if not first or not second or first == second:
        abort(400)
    load_app(first)
    load_app(second)
    home.dismiss_duplicate(get_db(), first, second)
    flash("Kept both. They won’t be flagged as duplicates again.")
    return back_to(url_for("main.index"))


@bp.get("/trash")
def trash():
    return render_template("trash.html", apps=records.list_applications(get_db(), trash=True, sort="added"))


# --- Create / view / edit -------------------------------------------------

@bp.get("/applications/new")
def new_application():
    import_url = request.args.get("import_url", "").strip()
    form, imported, existing = {}, None, None
    if import_url:
        try:
            imported = importer.import_from_url(import_url)
            form = imported.fields
            existing = records.find_by_url(get_db(), form["advert_url"])
            if imported.found:
                flash("Filled in " + ", ".join(imported.found) + " from the advert. Check it over, then save.")
            else:
                flash("Couldn't find job details on that page; it may need a login or JavaScript. "
                      "The link is saved; paste the rest in by hand.", "error")
        except importer.ImportFailed as e:
            form = {"advert_url": import_url, "source": importer.guess_source(import_url)}
            flash(str(e), "error")
    return render_template("form.html", app=None, form=form, today=records.today(),
                           import_url=import_url, existing=existing)


@bp.post("/applications")
def create_application():
    form = request.form
    if not form.get("title", "").strip() or not form.get("company", "").strip():
        flash("Job title and company are required.", "error")
        return render_template("form.html", app=None, form=form, today=records.today()), 400
    status = form.get("status") if form.get("status") in STATUSES else "Saved"
    app_id = records.create(get_db(), form, status=status, status_date=form.get("status_date") or None)
    flash("Application saved.")
    return redirect(url_for("main.detail", app_id=app_id))


@bp.get("/applications/<int:app_id>")
def detail(app_id):
    conn = get_db()
    drafts = ai.drafts_for(conn, app_id)
    if drafts:
        from .web_ai import refresh_rate_if_used
        refresh_rate_if_used(conn)
    from . import ai_jobs
    job = ai_jobs.for_application(conn, app_id)
    if job and job["status"] == "done":
        ai_jobs.mark_seen(conn, app_id)  # shown once below, then dropped from the header
    return render_template(
        "detail.html",
        app=load_app(app_id),
        history=records.history(conn, app_id),
        contacts=contacts.for_application(conn, app_id),
        files=attachments.for_application(conn, app_id),
        removed_files=attachments.for_application(conn, app_id, removed=True),
        drafts=drafts,
        job=job,
        ai_ready=ai.ready(conn),
        today=records.today(),
    )


@bp.get("/applications/<int:app_id>/edit")
def edit_application(app_id):
    app = load_app(app_id)
    return render_template("form.html", app=app, form=app, today=records.today())


@bp.post("/applications/<int:app_id>/edit")
def update_application(app_id):
    app = load_app(app_id)
    form = request.form
    if not form.get("title", "").strip() or not form.get("company", "").strip():
        flash("Job title and company are required.", "error")
        return render_template("form.html", app=app, form=form, today=records.today()), 400
    records.update(get_db(), app_id, form)
    flash("Changes saved.")
    return redirect(url_for("main.detail", app_id=app_id))


# --- Status ---------------------------------------------------------------

@bp.post("/applications/<int:app_id>/status")
def change_status(app_id):
    load_app(app_id)
    status = request.form.get("status")
    if status not in STATUSES:
        abort(400)
    records.change_status(get_db(), app_id, status, request.form.get("changed_on") or None,
                          request.form.get("note", ""))
    flash(f"Status changed to {status}.")
    return back_to(url_for("main.detail", app_id=app_id))


@bp.post("/applications/<int:app_id>/history/<int:entry_id>/delete")
def delete_history(app_id, entry_id):
    load_app(app_id)
    records.delete_history_entry(get_db(), app_id, entry_id)
    flash("History entry removed.")
    return redirect(url_for("main.detail", app_id=app_id))


# --- Trash ----------------------------------------------------------------

@bp.post("/applications/<int:app_id>/trash")
def trash_application(app_id):
    load_app(app_id)
    records.move_to_trash(get_db(), app_id)
    flash("Moved to Trash. You can restore it from the Trash page.")
    return redirect(url_for("main.index"))


@bp.post("/applications/<int:app_id>/restore")
def restore_application(app_id):
    load_app(app_id)
    records.restore(get_db(), app_id)
    flash("Restored.")
    return redirect(url_for("main.detail", app_id=app_id))


@bp.post("/applications/<int:app_id>/delete-forever")
def delete_forever(app_id):
    app = load_app(app_id)
    if app["deleted_at"] is None:
        abort(400)  # only records already in Trash can be permanently deleted
    records.delete_forever(get_db(), app_id)
    get_db().commit()  # commit before deleting files so the DB never points at missing files
    attachments.delete_files_for(current_app.config["DATA_DIR"], app_id)
    flash(f"Permanently deleted “{app['title']}”.")
    return redirect(url_for("main.trash"))


# --- Contacts -------------------------------------------------------------

@bp.post("/applications/<int:app_id>/contacts")
def add_contact(app_id):
    load_app(app_id)
    if not request.form.get("name", "").strip():
        flash("Contact name is required.", "error")
    else:
        contacts.add(get_db(), app_id, request.form)
    return redirect(url_for("main.detail", app_id=app_id) + "#contacts")


@bp.post("/applications/<int:app_id>/contacts/<int:contact_id>")
def update_contact(app_id, contact_id):
    load_app(app_id)
    contacts.update(get_db(), app_id, contact_id, request.form)
    return redirect(url_for("main.detail", app_id=app_id) + "#contacts")


@bp.post("/applications/<int:app_id>/contacts/<int:contact_id>/delete")
def delete_contact(app_id, contact_id):
    load_app(app_id)
    contacts.delete(get_db(), app_id, contact_id)
    return redirect(url_for("main.detail", app_id=app_id) + "#contacts")


# --- Attachments ----------------------------------------------------------

@bp.post("/applications/<int:app_id>/attachments")
def upload(app_id):
    app = load_app(app_id)
    files = [f for f in request.files.getlist("files") if f and f.filename]
    labels = request.form.getlist("labels")
    if not files:
        flash("Choose at least one file.", "error")
    for i, f in enumerate(files):
        label = labels[i] if i < len(labels) else ""
        attachments.save_file(get_db(), current_app.config["DATA_DIR"], app, f.filename, label, f.save)
    if files:
        flash(f"Attached {len(files)} file{'s' if len(files) != 1 else ''}.")
    return redirect(url_for("main.detail", app_id=app_id) + "#attachments")


@bp.post("/applications/<int:app_id>/links")
def add_link(app_id):
    load_app(app_id)
    if request.form.get("url", "").strip():
        attachments.add_link(get_db(), app_id, request.form.get("label", ""), request.form["url"])
    return redirect(url_for("main.detail", app_id=app_id) + "#attachments")


def _attachment_file(attachment_id):
    att = attachments.get(get_db(), attachment_id)
    if att is None or att["kind"] != "file":
        abort(404)
    path = attachments.resolve(current_app.config["DATA_DIR"], att["stored_path"])
    if path is None:
        abort(404, description=f"The file for “{att['label']}” is missing from {att['stored_path']}.")
    return att, path


@bp.get("/attachments/<int:attachment_id>/open")
def open_attachment(attachment_id):
    att, path = _attachment_file(attachment_id)
    inline = att["mime_type"] in attachments.INLINE_TYPES
    return send_file(path, mimetype=att["mime_type"], as_attachment=not inline,
                     download_name=att["original_name"])


@bp.get("/attachments/<int:attachment_id>/download")
def download_attachment(attachment_id):
    att, path = _attachment_file(attachment_id)
    return send_file(path, mimetype=att["mime_type"], as_attachment=True, download_name=att["original_name"])


@bp.get("/attachments/<int:attachment_id>/view")
def preview_attachment(attachment_id):
    """In-app preview. PDFs go straight to the browser's viewer; everything else gets a viewer page."""
    att, path = _attachment_file(attachment_id)
    kind = previews.kind(att, path)
    if kind == "pdf":
        return send_file(path, mimetype="application/pdf", download_name=att["original_name"])
    context = {"att": att, "kind": kind, "remote": request.args.get("remote") == "1"}
    try:
        if kind == "text":
            context["text"] = previews.read_text(path)
        elif kind == "email":
            context["email"] = previews.email_summary(path)
        elif kind == "docx":
            context["document"] = previews.docx_to_html(path)
    except previews.PreviewFailed as e:
        context.update(kind="none", problem=str(e))
    except Exception:  # a damaged file shouldn't break the page; offer the download instead
        context.update(kind="none", problem="This file couldn't be read for preview.")
    return render_template("preview.html", **context)


@bp.get("/attachments/<int:attachment_id>/sandboxed")
def sandboxed_attachment(attachment_id):
    """Untrusted HTML (email bodies, .html files, converted documents), locked down by CSP."""
    att, path = _attachment_file(attachment_id)
    kind = previews.kind(att, path)
    try:
        if kind == "email":
            body = previews.email_html(path)
        elif kind == "html":
            body = '<base target="_blank">' + previews.read_text(path)
        elif kind == "textutil":
            body = previews.textutil_html(path)
        else:
            abort(404)
    except previews.PreviewFailed as e:
        body = f"<p>{e}</p>"
    response = Response(body, mimetype="text/html")
    response.headers["Content-Security-Policy"] = previews.sandbox_csp(request.args.get("remote") == "1")
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.get("/attachments/<int:attachment_id>/email-part/<int:index>")
def email_part(attachment_id, index):
    """Download one of the files attached to a saved email."""
    att, path = _attachment_file(attachment_id)
    part = previews.email_part(path, index)
    if part is None:
        abort(404)
    filename, mime, data = part
    inline = mime in attachments.INLINE_TYPES and request.args.get("download") != "1"
    return send_file(io.BytesIO(data), mimetype=mime, as_attachment=not inline, download_name=filename)


@bp.post("/attachments/<int:attachment_id>/<action>")
def attachment_action(attachment_id, action):
    att = attachments.get(get_db(), attachment_id) or abort(404)
    if action == "remove":
        attachments.remove(get_db(), attachment_id)
        flash(f"Removed “{att['label']}”. It can be restored below.")
    elif action == "restore":
        attachments.restore(get_db(), attachment_id)
    elif action == "label":
        attachments.set_label(get_db(), attachment_id, request.form.get("label", "") or att["label"])
    else:
        abort(404)
    return redirect(url_for("main.detail", app_id=att["application_id"]) + "#attachments")


# --- Export & examples ----------------------------------------------------

def _stamp():
    return datetime.now().strftime("%Y-%m-%d_%H%M")


@bp.get("/export/records.csv")
def export_csv():
    return Response(
        "﻿" + exports.records_csv(get_db()),  # BOM so Excel reads UTF-8 (e.g. £) correctly
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=job-applications-{_stamp()}.csv"},
    )


@bp.get("/export/everything.zip")
def export_zip():
    tmp = tempfile.TemporaryFile()  # deleted automatically once the download finishes
    exports.write_zip(get_db(), current_app.config["DATA_DIR"], tmp)
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True,
                     download_name=f"job-tracker-export-{_stamp()}.zip")


@bp.post("/examples/clear")
def clear_examples():
    n = seed.clear(get_db(), current_app.config["DATA_DIR"])
    flash(f"Removed {n} example record{'s' if n != 1 else ''}. Over to you!")
    return redirect(url_for("main.index"))


@bp.app_errorhandler(404)
def not_found(err):
    return render_template("error.html", message=err.description), 404
