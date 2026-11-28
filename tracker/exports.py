"""CSV export and full zip export (database + attachments + readable copies)."""
import csv
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from . import ai, attachments, contacts, records
from .config import attachments_dir

CSV_COLUMNS = [
    "id", "title", "company", "location", "salary", "source", "status", "advert_url",
    "date_added", "date_applied", "deadline", "status_history", "contacts", "attachments",
    "notes", "job_description", "jd_saved_at",
]

ZIP_README = """Job Tracker export
==================
tracker.db     The full SQLite database (open with the app, or any SQLite tool).
attachments/   Every attached file, one folder per application.
records.csv    All records (not in Trash) as a spreadsheet.
records.json   Everything, including Trash, in a readable nested format.

To restore: unzip tracker.db and attachments/ into the app's data/ folder.
"""


def _full_records(conn):
    out = []
    for app in conn.execute("SELECT * FROM applications ORDER BY id"):
        item = dict(app)
        item["in_trash"] = app["deleted_at"] is not None
        item["status_history"] = [dict(h) for h in records.history(conn, app["id"])]
        item["contacts"] = [dict(c) for c in contacts.for_application(conn, app["id"])]
        item["attachments"] = [dict(a) for a in conn.execute(
            "SELECT * FROM attachments WHERE application_id = ? ORDER BY id", (app["id"],))]
        item["claude_drafts"] = ai.drafts_for(conn, app["id"])
        out.append(item)
    return out


def records_csv(conn) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for item in _full_records(conn):
        if item["in_trash"]:
            continue
        item["status_history"] = "; ".join(f"{h['status']} {h['changed_on']}" for h in item["status_history"])
        item["contacts"] = "; ".join(
            " / ".join(x for x in (c["name"], c["role"], c["email"]) if x) for c in item["contacts"])
        item["attachments"] = "; ".join(
            f"{a['label']} ({a['stored_path'] or a['url']})" for a in item["attachments"] if not a["deleted_at"])
        writer.writerow(item)
    return buf.getvalue()


def write_zip(conn, data: Path, target) -> None:
    """Write a complete export to `target` (a path or a writable binary file object)."""
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "tracker.db"
        dest = sqlite3.connect(str(snapshot))
        conn.backup(dest)  # consistent copy even while the app is running
        dest.close()
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot, "tracker.db")
            root = attachments_dir(data)
            if root.exists():
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        zf.write(path, path.relative_to(data).as_posix())
            zf.writestr("records.csv", records_csv(conn))
            zf.writestr("records.json", json.dumps(_full_records(conn), indent=2, ensure_ascii=False))
            zf.writestr("README.txt", ZIP_README)
