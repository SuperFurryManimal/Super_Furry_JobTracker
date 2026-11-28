"""What the home page layouts show: the Today list, the Board and the Split view.

Everything is worked out from the records each time the page loads; nothing here is stored
except snoozes (applications.snoozed_until) and "not a duplicate" choices (duplicate_dismissals).
"""
import re
from datetime import date, timedelta

from . import records, ui

PIPELINE = ["Saved", "Applied", "Screening", "Interview", "Offer"]
IN_PLAY = ["Applied", "Screening", "Interview", "Offer"]
CHASEABLE = ["Applied", "Screening", "Interview"]   # stages where silence means you should chase
CLOSED = ["Rejected", "Not for me", "Archived"]
SOON_DAYS = 7      # a saved job closing within this many days is "Closing soon"
REVIEW_DAYS = 3    # saved this recently and not yet decided: "New saves to review"

# Titles left behind by email receipts that couldn't be parsed properly.
JUNK_TITLE = re.compile(r"has been sent|job title not found|^\s*\(.*\)\s*$|^\s*untitled\s*$", re.I)

LOAD_SQL = """
    SELECT a.*,
           (SELECT MAX(h.changed_on) FROM status_history h WHERE h.application_id = a.id) AS last_change,
           (SELECT COUNT(*) FROM attachments t WHERE t.application_id = a.id AND t.deleted_at IS NULL) AS attachment_count,
           (SELECT d.id FROM ai_drafts d WHERE d.application_id = a.id
             ORDER BY d.created_at DESC, d.id DESC LIMIT 1) AS draft_id,
           (SELECT json_extract(d.analysis, '$.fit_rating') FROM ai_drafts d WHERE d.application_id = a.id
             ORDER BY d.created_at DESC, d.id DESC LIMIT 1) AS fit_rating
    FROM applications a
    WHERE a.deleted_at IS NULL
    ORDER BY a.date_added DESC, a.id DESC
"""


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def load(conn, today: date = None) -> list:
    """Every live record as a dict, with the extra facts the layouts need."""
    today = today or date.today()
    apps = []
    for row in conn.execute(LOAD_SQL):
        a = dict(row)
        changed = _date(a["last_change"]) or _date(a["date_added"])
        deadline = _date(a["deadline"])
        added = _date(a["date_added"])
        a["days_in_stage"] = (today - changed).days if changed else 0
        a["days_left"] = (deadline - today).days if deadline else None
        a["days_since_added"] = (today - added).days if added else 0
        a["snoozed"] = bool(a["snoozed_until"]) and a["snoozed_until"] > today.isoformat()
        a["track"] = ui.track_for(a["title"])
        a["junk"] = bool(JUNK_TITLE.search(a["title"] or ""))
        apps.append(a)
    return apps


# --- Duplicates ---------------------------------------------------------------

_COMPANY_NOISE = re.compile(r"\b(plc|ltd|limited|group|uk|the)\b")


def _key(text: str) -> str:
    """'Channel 4 Ltd' and 'Channel4' compare equal."""
    return re.sub(r"[^a-z0-9]", "", _COMPANY_NOISE.sub("", (text or "").lower()))


def duplicate_pairs(conn, apps) -> list:
    """(older, newer) pairs that look like the same job: same company and title, or the same advert link."""
    dismissed = {(r[0], r[1]) for r in conn.execute("SELECT first_id, second_id FROM duplicate_dismissals")}
    live = sorted((a for a in apps if a["status"] != "Archived" and not a["junk"]), key=lambda a: a["id"])
    pairs = []
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if (a["id"], b["id"]) in dismissed:
                continue
            same_role = bool(_key(a["company"])) and _key(a["company"]) == _key(b["company"]) \
                and _key(a["title"]) == _key(b["title"])
            link = records._url_key(a["advert_url"])
            if same_role or (link and link == records._url_key(b["advert_url"])):
                pairs.append((a, b))
    return pairs


def dismiss_duplicate(conn, first_id: int, second_id: int) -> None:
    a, b = sorted((first_id, second_id))
    conn.execute("INSERT OR IGNORE INTO duplicate_dismissals (first_id, second_id) VALUES (?, ?)", (a, b))


# --- Today ----------------------------------------------------------------------

def inbox(conn, apps, chase_days: int, today: date = None) -> dict:
    today = today or date.today()
    shown = set()

    def take(items):
        out = [a for a in items if a["id"] not in shown]
        shown.update(a["id"] for a in out)
        return out

    awake = [a for a in apps if not a["snoozed"] and not a["junk"]]  # junk titles only appear under Tidy up
    closing = take(sorted(
        (a for a in awake if a["status"] == "Saved" and a["days_left"] is not None and 0 <= a["days_left"] <= SOON_DAYS),
        key=lambda a: a["days_left"]))
    chase = take(sorted(
        (a for a in awake if a["status"] in CHASEABLE and a["days_in_stage"] >= chase_days),
        key=lambda a: -a["days_in_stage"]))
    pairs = duplicate_pairs(conn, apps)
    junk = [a for a in apps if a["junk"] and a["status"] not in CLOSED]
    shown.update(a["id"] for pair in pairs for a in pair)
    shown.update(a["id"] for a in junk)
    review = take(a for a in awake if a["status"] == "Saved" and a["days_since_added"] <= REVIEW_DAYS)
    waiting = [a for a in apps if a["status"] in IN_PLAY and a["id"] not in shown]
    upcoming = sorted((a for a in apps if a["days_left"] is not None and a["days_left"] >= 0 and a["status"] in PIPELINE),
                      key=lambda a: (a["days_left"], a["id"]))[:6]
    return {
        "closing": closing, "chase": chase, "pairs": pairs, "junk": junk, "review": review,
        "waiting": waiting, "upcoming": upcoming,
        "todo": len(closing) + len(chase) + len(pairs) + len(junk) + len(review),
        "snoozed": sum(1 for a in apps if a["snoozed"]),
        "total": len(apps), "saved": sum(1 for a in apps if a["status"] == "Saved"),
        "week": _week(apps, today),
    }


def _week(apps, today):
    """Monday to Sunday of this week, each with any closing dates on it."""
    monday = today - timedelta(days=today.weekday())
    days = []
    for i in range(7):
        d = monday + timedelta(days=i)
        closing = [a for a in apps if a["deadline"] and a["deadline"][:10] == d.isoformat() and a["status"] in PIPELINE]
        days.append({"date": d, "is_today": d == today, "closing": closing})
    return days


def next_step(a, chase_days: int, today: date = None) -> dict:
    """One line of advice for a record, plus which quick action fits (applied / followup / None)."""
    today = today or date.today()
    status, left, quiet = a["status"], a["days_left"], a["days_in_stage"]
    if status == "Saved":
        if left is not None and 0 <= left <= SOON_DAYS:
            when = "today" if left == 0 else f"in {left} day{'s' if left != 1 else ''}"
            return {"text": f"Closes {when}. Get your CV and cover letter ready, then mark it applied.",
                    "action": "applied", "tone": "warn"}
        if left is not None and left < 0:
            return {"text": "The closing date has passed. Archive it unless they’re still taking applications.",
                    "action": "archive", "tone": "plain"}
        return {"text": "Decide whether to apply.", "action": "applied", "tone": "plain"}
    if status in CHASEABLE:
        if quiet >= chase_days:
            return {"text": f"{quiet} days with no change. Worth chasing up.", "action": "followup", "tone": "info"}
        due = today + timedelta(days=chase_days - quiet)
        return {"text": f"{status} {quiet} day{'s' if quiet != 1 else ''} ago. Nothing to do until {due.day} {due:%b}.",
                "action": None, "tone": "plain"}
    if status == "Offer":
        return {"text": "You have an offer. Decide and reply.", "action": None, "tone": "good"}
    return {"text": f"Closed ({status.lower()}).", "action": None, "tone": "plain"}


# --- Board ------------------------------------------------------------------------

def board(apps, lanes: bool) -> dict:
    live = [a for a in apps if a["status"] in PIPELINE]

    def order(a):
        # Saved: soonest closing date first. Later stages: longest in the column first.
        if a["status"] == "Saved":
            return (a["days_left"] is None, a["days_left"] if a["days_left"] is not None else 0, -a["id"])
        return (False, -a["days_in_stage"], -a["id"])

    def cells(items):
        return {s: sorted((a for a in items if a["status"] == s), key=order) for s in PIPELINE}

    if lanes:
        groups = [(key, label) for key, label, _ in ui.TRACKS] + [ui.OTHER_TRACK]
        rows = [{"label": label, "cells": cells([a for a in live if a["track"] == key])}
                for key, label in groups if any(a["track"] == key for a in live)]
    else:
        rows = [{"label": "", "cells": cells(live)}]
    return {
        "columns": PIPELINE,
        "rows": rows,
        "counts": {s: sum(1 for a in live if a["status"] == s) for s in PIPELINE},
        "closed": sum(1 for a in apps if a["status"] in CLOSED),
    }


# --- Split view -------------------------------------------------------------------

def split_sections(apps, today_list) -> list:
    needs = today_list["closing"] + today_list["chase"]
    needs_ids = {a["id"] for a in needs}
    rest = [a for a in apps if a["id"] not in needs_ids]
    return [
        {"name": "Needs action", "rows": needs},
        {"name": "In play", "rows": [a for a in rest if a["status"] in IN_PLAY]},
        {"name": "Saved", "rows": [a for a in rest if a["status"] == "Saved"]},
        {"name": "Closed", "rows": [a for a in rest if a["status"] in CLOSED], "collapsed": True},
    ]


def stage_dates(history) -> dict:
    """First date each status was reached, from the status history."""
    reached = {}
    for h in history:
        reached.setdefault(h["status"], h["changed_on"])
    return reached
