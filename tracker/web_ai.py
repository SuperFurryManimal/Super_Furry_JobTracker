"""Routes for the Claude features: setup page, and analysis + drafts on each application."""
import io
import os
import zipfile

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from . import ai, ai_jobs, attachments, docx_writer, fx, keychain, records
from .attachments import slugify
from .web import back_to, get_db, load_app

bp = Blueprint("ai", __name__, url_prefix="/claude")


def _rate():
    if "fx" not in g:
        g.fx = fx.current(get_db())
    return g.fx


@bp.app_context_processor
def money_helper():
    """`money(0.18)` in any template -> '14p ($0.18)' at the stored exchange rate."""
    return {"money": lambda usd: fx.fmt(usd, _rate()["rate"]), "fx_rate": _rate}


def refresh_rate_if_used(conn):
    """Keep the GBP rate fresh (weekly), but only for people who actually use Claude.

    Call only from pages that haven't written anything yet: the update writes from another connection.
    """
    if conn.execute("SELECT 1 FROM ai_usage LIMIT 1").fetchone():
        fx.refresh_if_stale(conn, current_app.config["DB_PATH"])


# --- Setup ----------------------------------------------------------------

@bp.get("/")
def setup():
    conn = get_db()
    refresh_rate_if_used(conn)
    return render_template("claude.html", profile=ai.profile(conn), ready=ai.ready(conn), documents=ai.documents(conn),
                           key_from_env=bool(os.environ.get(ai.KEY_ENV_VAR)),
                           keychain_available=keychain.available(), model=ai.MODEL,
                           spend=ai.spend(conn), cache=ai.cache_report(conn),
                           cache_choices=ai.CACHE_CHOICES, word_template=ai.word_template(conn),
                           word_templates=docx_writer.TEMPLATES)


@bp.post("/key")
def save_key():
    try:
        ai.save_api_key(request.form.get("api_key", ""))
        flash(f"API key saved in {keychain.STORE_NAME}.")
    except ai.AIError as e:
        flash(str(e), "error")
    except Exception as e:  # e.g. no password store
        flash(f"Couldn't save the key to {keychain.STORE_NAME}: {e}", "error")
    return redirect(url_for("ai.setup"))


@bp.post("/key/forget")
def forget_key():
    ai.forget_api_key()
    flash(f"API key removed from {keychain.STORE_NAME}.")
    return redirect(url_for("ai.setup"))


@bp.post("/profile")
def save_profile():
    ai.save_profile(get_db(), request.form.get("resume", ""), request.form.get("background", ""))
    flash("Saved.")
    return redirect(url_for("ai.setup") + "#resume")


@bp.post("/word-template")
def save_word_template():
    ai.set_word_template(get_db(), request.form.get("template", ""))
    flash("Word template saved. It's used for Word files you make from now on.")
    return redirect(url_for("ai.setup") + "#word")


@bp.post("/cache")
def save_cache_setting():
    ai.set_cache_ttl(get_db(), request.form.get("ttl", ""))
    flash("Caching setting saved.")
    return redirect(url_for("ai.setup") + "#caching")


@bp.post("/documents")
def add_documents():
    """Add one or more files. Each is read separately, so one bad file doesn't stop the rest."""
    conn = get_db()
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        flash("Choose at least one file.", "error")
    added = []
    for f in files:
        try:
            ai.add_document(conn, f.filename, f.read())
            added.append(f.filename)
        except ai.AIError as e:
            flash(f"{f.filename}: {e}", "error")
    if added:
        flash(f"Added {', '.join(added)}. Open each one below to check the text came through properly.")
    return redirect(url_for("ai.setup") + "#documents")


@bp.post("/documents/<int:doc_id>")
def update_document(doc_id):
    ai.update_document(get_db(), doc_id, request.form.get("filename", ""), request.form.get("text", ""))
    flash("Document saved.")
    return redirect(url_for("ai.setup") + "#documents")


@bp.post("/documents/<int:doc_id>/delete")
def delete_document(doc_id):
    ai.delete_document(get_db(), doc_id)
    flash("Document removed.")
    return redirect(url_for("ai.setup") + "#documents")


# --- Per application ------------------------------------------------------

def _draft_or_404(draft_id):
    draft = ai.get_draft(get_db(), draft_id)
    if draft is None:
        abort(404)
    return draft


def _back(app_id, anchor="tailor"):
    return redirect(url_for("main.detail", app_id=app_id) + "#" + anchor)


@bp.app_context_processor
def jobs_helper():
    """The header's list of background drafts (running, ready or failed)."""
    def overview():
        try:
            return ai_jobs.overview(get_db())
        except Exception:  # never let the header break a page (e.g. the error page itself)
            return []
    return {"ai_jobs_overview": overview}


@bp.post("/applications/<int:app_id>/draft")
def create_draft(app_id):
    """Start Claude in the background and come straight back; the record page shows progress."""
    load_app(app_id)
    started = ai_jobs.start(get_db(), current_app.config["DB_PATH"], app_id, request.form.get("instructions", ""),
                            inline=current_app.config.get("AI_RUN_INLINE", False))
    if started is None:
        flash("Claude is already drafting for this application.", "error")
    return _back(app_id)


@bp.post("/drafts/batch")
def create_drafts():
    """The home page's tick boxes: start a background run for each ticked application."""
    conn = get_db()
    ids = request.form.getlist("app_ids", type=int)
    if not ids:
        flash("Tick at least one job first.", "error")
        return back_to(url_for("main.index"))
    if not ai.ready(conn)["resume"]:
        flash("Add your resume (pasted or as documents) on the Claude page first.", "error")
        return back_to(url_for("main.index"))
    titles = {a["id"]: f"{a['title']} ({a['company']})" for a in
              (records.get(conn, i) for i in ids) if a is not None}
    result = ai_jobs.start_many(conn, current_app.config["DB_PATH"], ids,
                                inline=current_app.config.get("AI_RUN_INLINE", False))
    n = len(result["started"])
    if n:
        msg = f"Claude is drafting for {n} job{'s' if n != 1 else ''}. The header shows each one as it finishes."
        if result["staggered"]:
            msg += (f" Your cached career record had expired, so “{titles[result['started'][0]]}” goes first and the "
                    "rest start a few seconds later, once they can reuse its cache.")
        flash(msg)
    for app_id, reason in result["skipped"]:
        flash(f"Skipped {titles.get(app_id, 'a job')}: it {reason}.", "error")
    return back_to(url_for("main.index"))


@bp.get("/applications/<int:app_id>/job")
def job_status(app_id):
    """Polled by the record page while a run is going."""
    job = ai_jobs.for_application(get_db(), app_id)
    return {"status": job["status"] if job else None}


@bp.post("/jobs/<int:job_id>/dismiss")
def dismiss_job(job_id):
    app_id = ai_jobs.dismiss(get_db(), job_id)
    return _back(app_id) if app_id else redirect(url_for("main.index"))


@bp.post("/drafts/<int:draft_id>")
def update_draft(draft_id):
    draft = _draft_or_404(draft_id)
    ai.update_draft(get_db(), draft_id, request.form.get("resume", ""), request.form.get("cover_letter", ""))
    flash("Draft saved.")
    return _back(draft["application_id"], f"draft-{draft_id}")


@bp.post("/drafts/<int:draft_id>/attach")
def attach_draft(draft_id):
    """Save the current text (including unsaved edits in the form) and add it to Attachments as Word files."""
    conn = get_db()
    draft = _draft_or_404(draft_id)
    app = load_app(draft["application_id"])
    resume, letter = request.form.get("resume", draft["resume"]), request.form.get("cover_letter", draft["cover_letter"])
    ai.update_draft(conn, draft_id, resume, letter)
    which = request.form.get("which", "both")
    look = ai.word_template(conn)
    builders = {"resume": docx_writer.build_resume, "cover_letter": docx_writer.build_letter}
    company = slugify(app["company"], 40)
    saved = []
    for kind, text, label in (("resume", resume, "Resume (tailored)"), ("cover_letter", letter, "Cover letter")):
        if which in (kind, "both") and text.strip():
            data = builders[kind](text, look)
            attachments.save_file(conn, current_app.config["DATA_DIR"], app, f"{kind.replace('_', '-')}-{company}.docx",
                                  label, lambda p, data=data: p.write_bytes(data))
            saved.append(label.lower())
    flash(("Added " + " and ".join(saved) + " to Attachments as Word documents.") if saved else "Nothing to attach.")
    return _back(app["id"], "attachments")


@bp.get("/drafts/<int:draft_id>/analysis.docx")
def download_analysis(draft_id):
    draft = _draft_or_404(draft_id)
    app = load_app(draft["application_id"])
    data = docx_writer.build(ai.analysis_text(draft, app), ai.word_template(get_db()))
    name = f"fit-analysis-{slugify(app['company'], 40)}-{draft['created_at'][:10]}.docx"
    return send_file(io.BytesIO(data), as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@bp.route("/drafts/<int:draft_id>/pack.zip", methods=["GET", "POST"])
def download_pack(draft_id):
    """A zip of the tailored resume, cover letter, fit analysis and job advert as Word documents.

    Built on request from the saved draft, so it works for every draft, old or new. Posting from the
    drafts form saves any unsaved edits first, like the Attachments buttons.
    """
    conn = get_db()
    draft = _draft_or_404(draft_id)
    app = load_app(draft["application_id"])
    if request.method == "POST":
        ai.update_draft(conn, draft_id, request.form.get("resume", draft["resume"]),
                        request.form.get("cover_letter", draft["cover_letter"]))
        draft = ai.get_draft(conn, draft_id)
    company, day = slugify(app["company"], 40), draft["created_at"][:10]
    files = [(f"resume-{company}.docx", draft["resume"], docx_writer.build_resume),
             (f"cover-letter-{company}.docx", draft["cover_letter"], docx_writer.build_letter),
             (f"fit-analysis-{company}-{day}.docx", ai.analysis_text(draft, app), docx_writer.build),
             (f"job-description-{company}.docx", ai.job_description_text(app), docx_writer.build)]
    look = ai.word_template(conn)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text, build in files:
            if text.strip():
                z.writestr(name, build(text, look))
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"application-pack-{company}-{day}.zip",
                     mimetype="application/zip")


@bp.post("/drafts/<int:draft_id>/delete")
def delete_draft(draft_id):
    draft = _draft_or_404(draft_id)
    ai.delete_draft(get_db(), draft_id)
    flash("Draft deleted.")
    return _back(draft["application_id"])
