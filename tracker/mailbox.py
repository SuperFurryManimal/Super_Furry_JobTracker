"""Read recent emails over IMAP (read-only: nothing is marked as read, moved or deleted).

Works with Gmail using an App Password, and with any other IMAP mail provider.
Two passes keep it quick: fetch just the headers of recent mail, then download
full messages only for the ones that look job-related.
"""
import imaplib
import re
import socket
from datetime import date, timedelta
from email import message_from_bytes, policy

DEFAULT_HOST = "imap.gmail.com"
MAX_MESSAGE_BYTES = 15 * 1024 * 1024
MAX_MESSAGES = 1000
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Gmail-only server-side pre-filter: anything mentioning these words, excluding mail you sent.
GMAIL_QUERY = "{application applying applied interview candidacy candidate unfortunately} -from:me"


class MailError(Exception):
    """Raised with a message that's safe and useful to show the user."""


def connect(host: str, user: str, password: str) -> imaplib.IMAP4_SSL:
    try:
        conn = imaplib.IMAP4_SSL(host, 993, timeout=30)
    except (OSError, socket.gaierror) as e:
        raise MailError(f"Couldn't connect to {host}. Check your internet connection. ({e})")
    try:
        conn.login(user, password.replace(" ", ""))  # Google shows App Passwords with spaces
    except imaplib.IMAP4.error:
        _safe_logout(conn)
        raise MailError("The mail server rejected the login. Check the email address, and make sure you used "
                        "an App Password rather than your normal password.")
    return conn


def test_login(host, user, password) -> None:
    _safe_logout(connect(host, user, password))


def fetch_recent(host, user, password, days, want, gmail_query=GMAIL_QUERY):
    """Full raw messages from the last `days` days for which `want(headers)` is true.

    `headers` is a dict with message_id, subject and from, so the caller can skip
    emails it has already handled without downloading them. On Gmail, `gmail_query` narrows the
    search on the server (other providers get every recent email and rely on `want`).
    """
    conn = connect(host, user, password)
    try:
        folder = all_mail_folder(conn)
        typ, _ = conn.select(quote(folder), readonly=True)
        if typ != "OK":
            raise MailError(f"Couldn't open the mail folder {folder}.")
        uids = search(conn, days, gmail_query)[-MAX_MESSAGES:]

        wanted = []
        for chunk in chunks(uids, 200):
            typ, data = conn.uid("fetch", ",".join(chunk),
                                 "(RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID SUBJECT FROM DATE)])")
            for uid, size, header_bytes in parse_fetch(data):
                if uid and size <= MAX_MESSAGE_BYTES and want(read_headers(header_bytes)):
                    wanted.append(uid)

        messages = []
        for chunk in chunks(wanted, 25):
            typ, data = conn.uid("fetch", ",".join(chunk), "(BODY.PEEK[])")
            messages.extend(body for _, _, body in parse_fetch(data))
        return messages
    except (imaplib.IMAP4.error, OSError) as e:
        raise MailError(f"Something went wrong talking to the mail server: {e}")
    finally:
        _safe_logout(conn)


def all_mail_folder(conn) -> str:
    """Gmail's 'All Mail' (so archived and labelled emails are included), else INBOX.

    Found by its \\All flag, because the name varies (e.g. '[Google Mail]/All Mail' in the UK).
    """
    typ, boxes = conn.list()
    for line in boxes or []:
        text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', text)
        if m and "\\All" in m.group("flags"):
            return m.group("name").strip().strip('"')
    return "INBOX"


def search(conn, days, gmail_query=GMAIL_QUERY):
    typ, caps = conn.capability()
    if "X-GM-EXT-1" in (caps[0].decode() if caps else ""):
        typ, data = conn.uid("search", None, "X-GM-RAW", f'"newer_than:{days}d {gmail_query}"')
    else:
        since = date.today() - timedelta(days=days)
        typ, data = conn.uid("search", None, "SINCE", f"{since.day:02d}-{MONTHS[since.month - 1]}-{since.year}")
    if typ != "OK" or not data or not data[0]:
        return []
    return data[0].decode().split()


def parse_fetch(data):
    """Yield (uid, size, payload) from an imaplib FETCH response.

    imaplib returns a list mixing (metadata, payload) tuples and closing b')' strings;
    some servers put the UID after the payload, so the trailing string is checked too.
    """
    data = data or []
    for i, item in enumerate(data):
        if not isinstance(item, tuple):
            continue
        meta = item[0].decode(errors="replace")
        trailing = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
        meta += " " + trailing.decode(errors="replace")
        uid = re.search(r"UID (\d+)", meta)
        size = re.search(r"RFC822\.SIZE (\d+)", meta)
        yield (uid.group(1) if uid else None), (int(size.group(1)) if size else 0), item[1]


def read_headers(header_bytes: bytes) -> dict:
    h = message_from_bytes(header_bytes, policy=policy.default)

    def get(name):
        try:
            return str(h.get(name, "") or "").strip()
        except Exception:  # malformed header encodings shouldn't stop the scan
            return ""
    return {"message_id": get("Message-ID"), "subject": get("Subject"), "from": get("From")}


def quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def chunks(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


def _safe_logout(conn):
    try:
        conn.logout()
    except Exception:
        pass
