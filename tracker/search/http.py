"""Polite HTTP for job search.

- Identifies itself honestly (unlike importer.py, which fetches one advert you asked for and sends a
  browser User-Agent because many sites serve bots an empty page).
- Feeds and pages: obeys robots.txt and its crawl-delay. Official APIs are called as documented.
- Spaces out requests to the same host, and never retries a refusal: a 403 or 429 raises Blocked,
  and the caller leaves that source alone for a while.
"""
import base64
import json
import threading
import time
from urllib import robotparser
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

USER_AGENT = "JobTracker/1.0 (personal job search; runs on one person's laptop)"
TIMEOUT = 25
MAX_BYTES = 12 * 1024 * 1024
MIN_GAP = 1.0         # seconds between requests to one host
MAX_CRAWL_DELAY = 15  # honour robots.txt crawl-delay up to this; beyond it, still honour it (we just wait)


class FetchError(Exception):
    """A fetch failed; the message is safe to show."""


class Blocked(FetchError):
    """The site refused us (403/429) or robots.txt disallows the URL. Don't retry soon."""

    def __init__(self, message, retry_after_hours=24):
        super().__init__(message)
        self.retry_after_hours = retry_after_hours


_lock = threading.Lock()
_last_hit = {}   # host -> monotonic time of last request
_robots = {}     # host -> RobotFileParser or None (unreadable: treat as allowed)


def _wait_turn(host, gap):
    while True:
        with _lock:
            now = time.monotonic()
            ready = _last_hit.get(host, 0) + gap
            if now >= ready:
                _last_hit[host] = now
                return
        time.sleep(min(ready - now, 2))


def _robots_for(url):
    p = urlparse(url)
    host = p.netloc
    with _lock:
        if host in _robots:
            return _robots[host]
    rp = robotparser.RobotFileParser()
    try:
        req = Request(f"{p.scheme}://{host}/robots.txt", headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=TIMEOUT) as resp:
            rp.parse(resp.read(512 * 1024).decode("utf-8", "replace").splitlines())
    except HTTPError as e:
        rp = None if e.code >= 400 else rp  # no robots.txt (or an error page): no rules
    except (URLError, OSError):
        rp = None
    with _lock:
        _robots[host] = rp
    return rp


def get(url, params=None, *, robots=True, accept="*/*", auth=None, headers=None):
    """GET a URL and return the body as text. `robots=False` for official APIs."""
    if params:
        url += ("&" if "?" in url else "?") + urlencode(params)
    host = urlparse(url).netloc
    gap = MIN_GAP
    if robots:
        rp = _robots_for(url)
        if rp is not None:
            if not rp.can_fetch(USER_AGENT, url):
                raise Blocked(f"{host}'s robots.txt doesn't allow fetching this address.", retry_after_hours=24 * 7)
            delay = rp.crawl_delay(USER_AGENT)
            if delay:
                gap = max(gap, min(float(delay), MAX_CRAWL_DELAY * 4))
    hdrs = {"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en-GB,en;q=0.9"}
    if auth:
        hdrs["Authorization"] = "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    hdrs.update(headers or {})
    _wait_turn(host, gap)
    try:
        with urlopen(Request(url, headers=hdrs), timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_BYTES + 1)
            charset = resp.headers.get_content_charset() or "utf-8"
    except HTTPError as e:
        if e.code == 429:
            hours = _retry_after_hours(e.headers.get("Retry-After") if e.headers else None)
            raise Blocked(f"{host} asked us to slow down (429).", retry_after_hours=hours)
        if e.code == 403:
            raise Blocked(f"{host} refused the request (403).")
        if e.code == 401:
            raise FetchError(f"{host} rejected the API key (401). Check it on the Sources page.")
        raise FetchError(f"{host} returned error {e.code}.")
    except URLError as e:
        raise FetchError(f"Couldn't reach {host} ({e.reason}).")
    except (TimeoutError, OSError):
        raise FetchError(f"{host} took too long to respond.")
    if len(raw) > MAX_BYTES:
        raise FetchError(f"{host} sent more data than expected.")
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def get_json(url, params=None, **kw):
    text = get(url, params, accept="application/json", **kw)
    try:
        return json.loads(text)
    except ValueError:
        raise FetchError(f"{urlparse(url).netloc} didn't return JSON (it may be blocking automated requests).")


def _retry_after_hours(value):
    try:
        return max(1, min(int(value) / 3600, 48))
    except (TypeError, ValueError):
        return 6


def reset():
    """Forget per-host timing and robots rules (tests, and the start of each refresh)."""
    with _lock:
        _last_hit.clear()
        _robots.clear()
