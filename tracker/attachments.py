"""Attachment storage.

Files live in <data>/attachments/<NNNN-company-title>/ — one folder per application.
The database stores only the path *relative to the data folder* (always with forward
slashes), so the whole data folder can be moved or copied to another machine.
"""
import mimetypes
import re
import shutil
import unicodedata
from pathlib import Path, PurePosixPath

from werkzeug.utils import secure_filename

from .config import attachments_dir
from .records import now

# Types the browser can safely display inline; everything else is downloaded.
INLINE_TYPES = {"application/pdf", "text/plain", "image/png", "image/jpeg", "image/gif", "image/webp"}


def slugify(text: str, max_len=30) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:max_len].strip("-") or "untitled"


def folder_for(data: Path, app) -> Path:
    """The application's folder. Reuses an existing one so renaming a record doesn't split its files."""
    root = attachments_dir(data)
    existing = [p for p in root.glob(f"{app['id']:04d}-*") if p.is_dir()]
    if existing:
        return existing[0]
    return root / f"{app['id']:04d}-{slugify(app['company'])}-{slugify(app['title'])}"


def _unique_path(folder: Path, filename: str) -> Path:
    candidate = folder / filename
    stem, suffix = candidate.stem, candidate.suffix
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def save_file(conn, data: Path, app, original_name: str, label: str, write) -> int:
    """Store a file for `app`. `write(path)` does the actual writing (e.g. FileStorage.save)."""
    folder = folder_for(data, app)
    folder.mkdir(parents=True, exist_ok=True)
    safe = secure_filename(original_name) or "file"
    path = _unique_path(folder, f"{now()[:10]}_{safe}")
    write(path)
    mime = mimetypes.guess_type(original_name)[0] or "application/octet-stream"
    cur = conn.execute(
        """INSERT INTO attachments (application_id, label, kind, stored_path, original_name, mime_type, size_bytes, added_at)
           VALUES (?, ?, 'file', ?, ?, ?, ?, ?)""",
        (app["id"], label.strip() or original_name, path.relative_to(data).as_posix(), original_name, mime,
         path.stat().st_size, now()),
    )
    return cur.lastrowid


def add_link(conn, app_id: int, label: str, url: str) -> None:
    url = url.strip()
    if url and "://" not in url:
        url = "https://" + url
    conn.execute(
        "INSERT INTO attachments (application_id, label, kind, url, added_at) VALUES (?, ?, 'link', ?, ?)",
        (app_id, label.strip() or url, url, now()),
    )


def for_application(conn, app_id: int, removed=False):
    cond = "IS NOT NULL" if removed else "IS NULL"
    return conn.execute(
        f"SELECT * FROM attachments WHERE application_id = ? AND deleted_at {cond} ORDER BY added_at, id", (app_id,)
    ).fetchall()


def get(conn, attachment_id: int):
    return conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()


def resolve(data: Path, stored_path: str):
    """Absolute path for a stored file, or None if missing or (somehow) outside the data folder."""
    path = (data / PurePosixPath(stored_path)).resolve()
    if not path.is_relative_to(data.resolve()) or not path.is_file():
        return None
    return path


def set_label(conn, attachment_id: int, label: str) -> None:
    conn.execute("UPDATE attachments SET label = ? WHERE id = ?", (label.strip(), attachment_id))


def remove(conn, attachment_id: int) -> None:
    """Soft remove: hidden from the record but the file stays on disk and can be restored."""
    conn.execute("UPDATE attachments SET deleted_at = ? WHERE id = ?", (now(), attachment_id))


def restore(conn, attachment_id: int) -> None:
    conn.execute("UPDATE attachments SET deleted_at = NULL WHERE id = ?", (attachment_id,))


def delete_files_for(data: Path, app_id: int) -> None:
    """Remove an application's folder from disk. Only used by 'delete forever'."""
    for folder in attachments_dir(data).glob(f"{app_id:04d}-*"):
        if folder.is_dir():
            shutil.rmtree(folder)
