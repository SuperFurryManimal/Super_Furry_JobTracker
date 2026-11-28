"""Run "Analyse & draft" in the background, so you can start one, leave the page and start another.

Each run gets a row in `ai_jobs` and a thread with its own database connection. The thread calls Claude
(1-3 minutes), saves the draft and marks the row done or failed. The record page shows progress and
the header lists what's running or ready. Threads die with the app, so on start-up any run still
marked "running" is marked failed instead.
"""
import threading
import traceback

from . import ai, db, records
from .records import now

INTERRUPTED = "The app was restarted before Claude finished, so this run was lost. Try again."


def start(conn, db_path, app_id: int, instructions: str = "", inline: bool = False):
    """Start a run for this application. Returns the job id, or None if one is already running.

    inline=True runs it before returning (used by tests).
    """
    if running_for(conn, app_id):
        return None
    # A new run replaces any earlier result or error shown for this application.
    conn.execute("DELETE FROM ai_jobs WHERE application_id = ?", (app_id,))
    job_id = conn.execute(
        "INSERT INTO ai_jobs (application_id, instructions, status, started_at) VALUES (?, ?, 'running', ?)",
        (app_id, instructions.strip(), now())).lastrowid
    conn.commit()  # the worker uses its own connection, and a pending write here would lock it out
    if inline:
        _work(db_path, job_id, app_id, instructions)
    else:
        threading.Thread(target=_work, args=(db_path, job_id, app_id, instructions),
                         name=f"draft-{app_id}", daemon=True).start()
    return job_id


MAX_BATCH = 10  # Claude runs these side by side; more at once risks Anthropic's rate limits
# How long the rest of a batch waits for the first run to start replying before going ahead anyway.
WARM_WAIT_SECONDS = 180


def start_many(conn, db_path, app_ids, inline: bool = False) -> dict:
    """Start runs for several applications at once (the home page's tick boxes).

    If the cache is cold, the first run goes alone and the rest start once it begins replying, so they
    reuse its cache instead of each writing their own. Returns {"started": [ids], "skipped": [(id, reason)],
    "staggered": bool}.
    """
    started, skipped = [], []
    for app_id in dict.fromkeys(app_ids):  # unique, in the order ticked
        app = records.get(conn, app_id)
        if app is None:
            skipped.append((app_id, "no longer exists"))
        elif not (app["job_description"] or "").strip():
            skipped.append((app_id, "has no job description"))
        elif running_for(conn, app_id):
            skipped.append((app_id, "is already drafting"))
        elif len(started) >= MAX_BATCH:
            skipped.append((app_id, f"is over the limit of {MAX_BATCH} at once"))
        else:
            started.append(app_id)
    jobs = []
    for app_id in started:
        conn.execute("DELETE FROM ai_jobs WHERE application_id = ?", (app_id,))
        job_id = conn.execute(
            "INSERT INTO ai_jobs (application_id, instructions, status, started_at) VALUES (?, '', 'running', ?)",
            (app_id, now())).lastrowid
        jobs.append((job_id, app_id))
    conn.commit()
    staggered = len(jobs) > 1 and ai.cache_state(conn) == "cold"

    if inline:
        for job_id, app_id in jobs:
            _work(db_path, job_id, app_id, "")
    elif staggered:
        first, rest = jobs[0], jobs[1:]
        warm = threading.Event()
        threading.Thread(target=_work, args=(db_path, *first, "", warm.set),
                         name=f"draft-{first[1]}", daemon=True).start()

        def release_rest():
            warm.wait(WARM_WAIT_SECONDS)
            for job_id, app_id in rest:
                threading.Thread(target=_work, args=(db_path, job_id, app_id, ""),
                                 name=f"draft-{app_id}", daemon=True).start()
        threading.Thread(target=release_rest, name="draft-batch", daemon=True).start()
    else:
        for job_id, app_id in jobs:
            threading.Thread(target=_work, args=(db_path, job_id, app_id, ""),
                             name=f"draft-{app_id}", daemon=True).start()
    return {"started": started, "skipped": skipped, "staggered": staggered}


def _work(db_path, job_id, app_id, instructions, on_start=None):
    conn = db.connect(db_path)
    try:
        try:
            app = records.get(conn, app_id)
            if app is None:
                raise ai.AIError("This application no longer exists.")
            result, usage_id = ai.analyse(conn, app, instructions, on_start=on_start)
            draft_id = ai.save_draft(conn, app_id, result, instructions, usage_id)
            conn.execute("UPDATE ai_jobs SET status = 'done', draft_id = ?, finished_at = ? WHERE id = ?",
                         (draft_id, now(), job_id))
        except ai.AIError as e:
            _fail(conn, job_id, str(e))
        except Exception as e:  # anything unexpected still ends the run, so the page stops waiting
            traceback.print_exc()
            _fail(conn, job_id, f"Something went wrong: {e}")
        conn.commit()  # also keeps the cost of a failed run, which Anthropic may still bill
    finally:
        conn.close()
        if on_start:
            on_start()  # if this run failed before replying, don't keep the rest of the batch waiting


def _fail(conn, job_id, message):
    conn.execute("UPDATE ai_jobs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                 (message, now(), job_id))


def recover(db_path) -> None:
    """On start-up: runs left 'running' by a previous app session can never finish."""
    conn = db.connect(db_path)
    try:
        conn.execute("UPDATE ai_jobs SET status = 'failed', error = ?, finished_at = ? WHERE status = 'running'",
                     (INTERRUPTED, now()))
        conn.commit()
    finally:
        conn.close()


def running_for(conn, app_id: int) -> bool:
    return conn.execute("SELECT 1 FROM ai_jobs WHERE application_id = ? AND status = 'running'",
                        (app_id,)).fetchone() is not None


def for_application(conn, app_id: int):
    row = conn.execute("SELECT * FROM ai_jobs WHERE application_id = ? ORDER BY id DESC LIMIT 1", (app_id,)).fetchone()
    return dict(row) if row else None


def mark_seen(conn, app_id: int) -> None:
    """You've opened the application, so its finished run no longer needs flagging as ready."""
    conn.execute("DELETE FROM ai_jobs WHERE application_id = ? AND status = 'done'", (app_id,))


def dismiss(conn, job_id: int):
    """Clear a failed run's message. Returns its application id (or None)."""
    row = conn.execute("SELECT application_id FROM ai_jobs WHERE id = ? AND status != 'running'", (job_id,)).fetchone()
    if row:
        conn.execute("DELETE FROM ai_jobs WHERE id = ?", (job_id,))
    return row["application_id"] if row else None


def overview(conn) -> list:
    """Every run worth showing in the header: running, ready to look at, or failed."""
    rows = conn.execute(
        """SELECT j.id, j.application_id, j.status, j.started_at, a.company, a.title
           FROM ai_jobs j JOIN applications a ON a.id = j.application_id
           ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'done' THEN 1 ELSE 2 END, j.started_at""")
    return [dict(r) for r in rows]
