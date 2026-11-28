"""US dollar -> pound exchange rate for showing Claude costs in GBP.

The rate comes from Frankfurter (https://frankfurter.dev), a free service publishing the European Central
Bank's daily reference rates. No account or key, and the request carries nothing about you. It's checked
at most once a week, in the background, and only once you've used Claude. Until the first check succeeds,
a built-in approximate rate is used.
"""
import json
import threading
import urllib.request
from datetime import datetime, timedelta

from . import db, settings
from .records import now

RATE_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=GBP"
DEFAULT_RATE = 0.75          # used only until the first successful update
REFRESH_EVERY = timedelta(days=7)
RETRY_AFTER = timedelta(hours=6)  # after a failed update (e.g. offline), don't try again for a while

_lock = threading.Lock()


def current(conn) -> dict:
    """{'rate': 0.7515, 'date': '2026-11-11' or None if it's the built-in default}."""
    stored = settings.get(conn, "fx_usd_gbp")
    try:
        return {"rate": float(stored), "date": settings.get(conn, "fx_date") or None}
    except ValueError:
        return {"rate": DEFAULT_RATE, "date": None}


def _older_than(stamp: str, age: timedelta) -> bool:
    try:
        return datetime.now() - datetime.fromisoformat(stamp) > age
    except ValueError:
        return True


def is_stale(conn) -> bool:
    return (_older_than(settings.get(conn, "fx_updated"), REFRESH_EVERY)
            and _older_than(settings.get(conn, "fx_attempted"), RETRY_AFTER))


def _fetch() -> tuple:
    request = urllib.request.Request(RATE_URL, headers={"User-Agent": "job-tracker"})
    with urllib.request.urlopen(request, timeout=10) as response:
        data = json.load(response)
    rate = float(data["rates"]["GBP"])
    if not 0.2 < rate < 5:  # guard against a garbled reply
        raise ValueError(f"unexpected rate {rate}")
    return rate, str(data.get("date", ""))


def update(db_path) -> bool:
    """Fetch the latest rate and store it. Returns True on success. Never raises."""
    if not _lock.acquire(blocking=False):
        return False  # another update is already running
    try:
        return _update(db_path)
    except Exception:  # e.g. database busy; the next page view tries again
        return False
    finally:
        _lock.release()


def _update(db_path) -> bool:
    conn = db.connect(db_path)
    try:
        settings.put(conn, "fx_attempted", now())
        conn.commit()
        try:
            rate, date = _fetch()
        except Exception:
            return False
        settings.put(conn, "fx_usd_gbp", rate)
        settings.put(conn, "fx_date", date)
        settings.put(conn, "fx_updated", now())
        conn.commit()
        return True
    finally:
        conn.close()


def refresh_if_stale(conn, db_path) -> None:
    """Start a background update if the rate is over a week old. The page shows the stored rate meanwhile."""
    if is_stale(conn):
        threading.Thread(target=update, args=(db_path,), daemon=True).start()


def fmt(usd, rate: float) -> str:
    """0.18 -> '14p ($0.18)'; 2.5 -> '£1.88 ($2.50)'."""
    if usd is None:
        return "unknown"
    gbp = usd * rate
    if gbp >= 1:
        pounds = f"£{gbp:,.2f}"
    elif gbp > 0 and gbp < 0.005:
        pounds = "<1p"
    else:
        pounds = f"{round(gbp * 100)}p"
    dollars = "<$0.01" if 0 < usd < 0.005 else f"${usd:,.2f}"
    return f"{pounds} ({dollars})"
