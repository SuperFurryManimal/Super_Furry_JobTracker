"""Merge two records for the same job into one, and the small quick actions the home pages use."""
import shutil
from datetime import date, timedelta
from pathlib import Path

from . import attachments, records
from .home import PIPELINE


def merge(conn, data: Path, keep_id: int, other_id: int) -> None:
    """Fold `other` into `keep`, then move the emptied `other` to the Trash.

    Blank fields on `keep` are filled from `other`, notes are joined, the earliest applied date and the
    furthest pipeline stage win, and history, contacts, files and Claude drafts all move across.
    Files are moved on disk into keep's folder, so emptying the Trash later can't delete them.
    """
    keep, other = records.get(conn, keep_id), records.get(conn, other_id)
    if keep is None or other is None or keep_id == other_id:
        raise ValueError("Both records must exist and be different.")

    updates = {}
    for field in ("location", "salary", "source", "advert_url"):
        if not keep[field].strip() and other[field].strip():
            updates[field] = other[field]
    if not keep["job_description"].strip() and other["job_description"].strip():
        updates["job_description"] = other["job_description"]
        updates["jd_saved_at"] = other["jd_saved_at"]
    if other["notes"].strip() and other["notes"].strip() not in keep["notes"]:
        updates["notes"] = (keep["notes"].rstrip() + "\n\n" if keep["notes"].strip() else "") + other["notes"].strip()
    applied = [d for d in (keep["date_applied"], other["date_applied"]) if d]
    if applied and min(applied) != keep["date_applied"]:
        updates["date_applied"] = min(applied)
    if not keep["deadline"] and other["deadline"]:
        updates["deadline"] = other["deadline"]
    if keep["status"] in PIPELINE and other["status"] in PIPELINE \
            and PIPELINE.index(other["status"]) > PIPELINE.index(keep["status"]):
        updates["status"] = other["status"]

    for table in ("status_history", "contacts", "ai_drafts"):
        conn.execute(f"UPDATE {table} SET application_id = ? WHERE application_id = ?", (keep_id, other_id))

    target = attachments.folder_for(data, keep)
    for att in conn.execute("SELECT * FROM attachments WHERE application_id = ?", (other_id,)).fetchall():
        new_path = att["stored_path"]
        source = attachments.resolve(data, att["stored_path"]) if att["kind"] == "file" and att["stored_path"] else None
        if source is not None:
            target.mkdir(parents=True, exist_ok=True)
            dest = attachments._unique_path(target, source.name)
            shutil.move(str(source), str(dest))
            new_path = dest.relative_to(data).as_posix()
        conn.execute("UPDATE attachments SET application_id = ?, stored_path = ? WHERE id = ?",
                     (keep_id, new_path, att["id"]))

    if updates:
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(f"UPDATE applications SET {sets}, updated_at = ? WHERE id = ?",
                     [*updates.values(), records.now(), keep_id])
    note = f"Merged into “{keep['title']}” at {keep['company']} on {date.today():%d %b %Y}."
    conn.execute("UPDATE applications SET notes = ? WHERE id = ?",
                 ((other["notes"].rstrip() + "\n\n" if other["notes"].strip() else "") + note, other_id))
    records.move_to_trash(conn, other_id)


def snooze(conn, app_id: int, days: int) -> str:
    until = (date.today() + timedelta(days=days)).isoformat()
    conn.execute("UPDATE applications SET snoozed_until = ? WHERE id = ?", (until, app_id))
    return until


def log_follow_up(conn, app_id: int, chase_days: int) -> None:
    """Add a dated line to the notes and hide the record from 'Chase up' for another round."""
    app = records.get(conn, app_id)
    line = f"Followed up on {date.today():%d %b %Y}."
    notes = (app["notes"].rstrip() + "\n" if app["notes"].strip() else "") + line
    conn.execute("UPDATE applications SET notes = ?, updated_at = ? WHERE id = ?", (notes, records.now(), app_id))
    snooze(conn, app_id, chase_days)


def set_notes(conn, app_id: int, notes: str) -> None:
    conn.execute("UPDATE applications SET notes = ?, updated_at = ? WHERE id = ?",
                 ((notes or "").strip(), records.now(), app_id))
