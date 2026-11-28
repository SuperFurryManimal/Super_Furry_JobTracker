"""Job-alert emails → listings. Used for Civil Service Jobs, which blocks automated searches.

Read-only, through the same Gmail connection as "Import from email". Each job in an alert is a link
to civilservicejobs.service.gov.uk carrying a job code (jcode=…); the lines just before the link are
taken as its title and details. The exact alert layout hasn't been seen yet, so the parser leans on
that link, not on the email's design, and anything it can't read is skipped rather than guessed.
"""
import re
from email import message_from_bytes, policy
from html import unescape

from .. import email_import, keychain, mailbox, settings
from ..records import now
from .listing import Listing, clean_text

CSJ_HOST = "civilservicejobs.service.gov.uk"
CSJ_QUERY = f"from:{CSJ_HOST}"
JOB_LINK = re.compile(r"https?://(?:www\.)?civilservicejobs\.service\.gov\.uk/\S*?jcode=(\d+)\S*", re.I)
FIELD = re.compile(r"^(location|locations|salary|closing date|closes|department|organisation|grade|"
                   r"type of role|working pattern|contract type|reference)\s*[:\-–]\s*(.+)$", re.I)
NOT_TITLE = re.compile(r"^(view|apply|see|read|more|click|unsubscribe|manage|job alert|https?://)", re.I)


def canonical_url(jcode: str) -> str:
    return f"https://www.{CSJ_HOST}/csr/jobs.cgi?jcode={jcode}"


def _email_text(raw: bytes) -> str:
    """Plain text with each link written out after its text, so job links keep their position."""
    msg = message_from_bytes(raw, policy=policy.default)
    html_part, text_part = msg.get_body(preferencelist=("html",)), msg.get_body(preferencelist=("plain",))

    def content(part):
        try:
            return part.get_content() if part else ""
        except (LookupError, UnicodeError, KeyError):
            return (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    html = content(html_part)
    if html:
        html = re.sub(r'<a\b[^>]*href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>',
                      lambda m: f"{m.group(2)}<br>{unescape(m.group(1))}<br>", html, flags=re.S | re.I)
        return clean_text(html, 200_000)
    return content(text_part)


def parse_alert(raw: bytes, received: str = "") -> list:
    """One listing per job link; the link text is the title. Each job's details sit either after its link
    or before its title. An email uses one layout throughout, so it's decided once, from the first job:
    details before the first title mean "before", otherwise "after"."""
    lines = [ln.strip() for ln in _email_text(raw).splitlines() if ln.strip()]
    links = [(i, m.group(1)) for i, ln in enumerate(lines) for m in [JOB_LINK.search(ln)] if m]
    jobs = []  # (title, lines after link, lines before title, jcode)
    for n, (i, jcode) in enumerate(links):
        prev_link = links[n - 1][0] if n else -1
        next_link = links[n + 1][0] if n + 1 < len(links) else len(lines) + 1
        title_at = i - 1
        if title_at <= prev_link:
            continue
        title = lines[title_at]
        if NOT_TITLE.match(title) or FIELD.match(title):
            continue
        jobs.append((title, lines[i + 1: min(next_link - 1, i + 11)], lines[prev_link + 1: title_at][-8:], jcode))
    if not jobs:
        return []
    details_before = any(FIELD.match(ln) for ln in jobs[0][2])
    out, seen = [], set()
    for title, after, before, jcode in jobs:
        if jcode not in seen:
            out.append(_from_details(title, before if details_before else after, jcode, received, details_before))
            seen.add(jcode)
    return out


def _from_details(title, lines, jcode, received, details_before=False):
    fields, plain = {}, []
    for line in lines:
        if JOB_LINK.search(line) or NOT_TITLE.match(line):
            continue
        f = FIELD.match(line)
        if f:
            fields.setdefault(f.group(1).lower(), f.group(2).strip())
        elif len(line) <= 120:
            plain.append(line)
    # The department is the plain line nearest the job: the first after the link, or the first of the
    # job's own block when details come before (earlier lines may be the email's intro).
    department = fields.get("department") or fields.get("organisation") or (plain[-1] if details_before and plain else plain[0] if plain else "")
    location = fields.get("location") or fields.get("locations") or ""
    return Listing(source="csj_alerts", title=title[:200], company=department[:120], location=location[:200],
                   salary=fields.get("salary", "")[:100], url=canonical_url(jcode),
                   description="\n".join(f"{k.title()}: {v}" for k, v in fields.items()),
                   posted_on=(received or "")[:10])


def scan(conn, days: int = 14) -> list:
    """Listings from Civil Service Jobs alert emails in the last `days` days."""
    acct = email_import.account(conn)
    password = keychain.load(acct["address"])
    if not acct["address"] or not password:
        raise email_import.NotConfigured()

    def want(headers):
        return CSJ_HOST in headers["from"].lower()

    out = []
    for raw in mailbox.fetch_recent(acct["host"], acct["address"], password, days, want, gmail_query=CSJ_QUERY):
        from ..email_parse import parse_message
        out += parse_alert(raw, parse_message(raw).received)
    settings.put(conn, "search_alerts_last_scan", now())
    return out
