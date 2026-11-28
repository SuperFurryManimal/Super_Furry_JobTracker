"""Job Tracker — a local-first job application tracker."""
import os
from datetime import date, datetime
from pathlib import Path

from flask import Flask
from markupsafe import Markup, escape

from . import config, db, seed


def create_app(data_dir: Path = None, seed_if_new: bool = True) -> Flask:
    app = Flask(__name__)
    data = Path(data_dir).resolve() if data_dir else config.data_dir()
    app.config.update(
        DATA_DIR=data,
        DB_PATH=config.db_path(data),
        SECRET_KEY=os.urandom(24),  # only used for flash messages; fine to change every run
        MAX_CONTENT_LENGTH=500 * 1024 * 1024,
    )
    config.attachments_dir(data).mkdir(parents=True, exist_ok=True)

    if db.init_db(app.config["DB_PATH"]) and seed_if_new:
        conn = db.connect(app.config["DB_PATH"])
        try:
            seed.seed(conn, data)
        finally:
            conn.close()
    from . import ai_jobs
    ai_jobs.recover(app.config["DB_PATH"])

    _register_filters(app)
    from .web import bp
    from .web_email import bp as email_bp
    from .web_ai import bp as ai_bp
    from .web_search import bp as search_bp
    app.register_blueprint(bp)
    app.register_blueprint(email_bp)
    app.register_blueprint(ai_bp)
    app.register_blueprint(search_bp)
    return app


def _register_filters(app):
    @app.template_filter("nice_date")
    def nice_date(value):
        """'2026-10-12' or '2026-10-12 09:30:00' -> '12 Oct 2026'."""
        if not value:
            return ""
        try:
            d = datetime.strptime(str(value)[:10], "%Y-%m-%d")
        except ValueError:
            return value
        return f"{d.day} {d:%b %Y}"

    @app.template_filter("short_date")
    def short_date(value):
        """Like nice_date but drops the year when it's this year: '12 Oct'."""
        text = nice_date(value)
        year = f" {date.today().year}"
        return text[: -len(year)] if text.endswith(year) else text

    @app.template_filter("filesize")
    def filesize(n):
        n = n or 0
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024

    @app.template_filter("snippet")
    def snippet(text):
        from .records import SNIPPET_END, SNIPPET_START
        safe = str(escape(text or ""))
        return Markup(safe.replace(SNIPPET_START, "<mark>").replace(SNIPPET_END, "</mark>"))

    @app.template_filter("linkify")
    def linkify(text):
        from .previews import linkify as _linkify
        return Markup(_linkify(text or ""))

    @app.template_filter("site_name")
    def site_name(url):
        from .importer import site_name as _site_name
        return _site_name(url)

    @app.template_filter("status_class")
    def status_class(status):
        return "status-" + (status or "").lower().replace(" ", "-")

    @app.template_filter("days_until")
    def days_until(value):
        try:
            return (datetime.strptime(value[:10], "%Y-%m-%d").date() - date.today()).days
        except (TypeError, ValueError):
            return None
