"""Scan email for job applications, then apply the changes you approve.

scan()  -> stores what it found in email_candidates (nothing touches your records yet)
plan()  -> works out what each candidate would do: add a new application, update a status, or nothing
apply() -> does the ticked ones, attaches the email to the record, and remembers every email it has
           seen so nothing is suggested twice
"""
import re
from dataclasses import dataclass

from . import attachments, email_parse, importer, keychain, mailbox, records, settings
from .records import now

KIND_STATUS = {"confirmation": "Applied", "rejection": "Rejected", "interview": "Interview"}
KIND_LABEL = {"confirmation": "Application confirmation email", "rejection": "Rejection email",
              "interview": "Interview email"}
# Which current statuses each suggested status may move on from (never go backwards).
CAN_MOVE_FROM = {
    "Applied": {"Saved"},
    "Interview": {"Saved", "Applied", "Screening"},
    "Rejected": {"Saved", "Applied", "Screening", "Interview", "Offer"},
}


class NotConfigured(Exception):
    pass


# --- Settings -------------------------------------------------------------

def account(conn):
    return {"address": settings.get(conn, "email_address"),
            "host": settings.get(conn, "email_host", mailbox.DEFAULT_HOST),
            "last_scan": settings.get(conn, "email_last_scan")}


def configure(conn, address, password, host):
    address, host = address.strip(), (host.strip() or mailbox.DEFAULT_HOST)
    mailbox.test_login(host, address, password)  # raises MailError with a helpful message
    keychain.save(address, password.replace(" ", ""))
    settings.put(conn, "email_address", address)
    settings.put(conn, "email_host", host)


def forget(conn):
    keychain.delete(settings.get(conn, "email_address"))
    settings.delete(conn, "email_address", "email_host", "email_last_scan")
    conn.execute("DELETE FROM email_candidates")


# --- Scanning -------------------------------------------------------------

def scan(conn, days: int) -> int:
    acct = account(conn)
    password = keychain.load(acct["address"])
    if not acct["address"] or not password:
        raise NotConfigured()
    known = {r[0] for r in conn.execute("SELECT message_id FROM email_seen UNION SELECT message_id FROM email_candidates")}
    me = acct["address"].lower()

    def want(headers):
        if headers["message_id"] and headers["message_id"] in known:
            return False
        sender = headers["from"].lower()
        return me not in sender  # skip emails you sent

    found = 0
    for raw in mailbox.fetch_recent(acct["host"], acct["address"], password, days, want):
        parsed = email_parse.parse_message(raw)
        if parsed.message_id in known:
            continue
        known.add(parsed.message_id)
        finding = email_parse.analyse(parsed)
        if not finding:
            continue
        conn.execute(
            """INSERT INTO email_candidates (message_id, kind, received_at, sender, subject, body_text,
                   company, title, location, advert_url, raw, found_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (parsed.message_id, finding.kind, parsed.received,
             f"{parsed.sender_name} <{parsed.sender_addr}>" if parsed.sender_name else parsed.sender_addr,
             parsed.subject, parsed.text[:20000], finding.company, finding.title, finding.location,
             finding.advert_url, raw, now()))
        found += 1
    settings.put(conn, "email_last_scan", now())
    return found


def candidates(conn):
    return conn.execute("SELECT * FROM email_candidates ORDER BY received_at").fetchall()


# --- Matching and planning ------------------------------------------------

def find_match(conn, company, title, advert_url):
    """The tracked application an email is about, if we can tell."""
    if advert_url:
        row = records.find_by_url(conn, advert_url)
        if row and row["deleted_at"] is None:
            return row
    key = email_parse.norm_company(company)
    if not key:
        return None
    same_company = [r for r in conn.execute("SELECT * FROM applications WHERE deleted_at IS NULL ORDER BY id DESC")
                    if _company_matches(key, email_parse.norm_company(r["company"]))]
    if title:
        t = email_parse.norm_title(title)
        by_title = [r for r in same_company if t and (t in email_parse.norm_title(r["title"])
                                                     or email_parse.norm_title(r["title"]) in t)]
        return by_title[0] if by_title else None
    return same_company[0] if len(same_company) == 1 else None


def _company_matches(a, b):
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))))


@dataclass
class Plan:
    action: str        # 'create', 'status' or 'none'
    status: str        # status to create with / move to
    match: object      # the matched application row, if any
    checked: bool      # ticked by default on the review screen
    summary: str


def plan(conn, cand) -> Plan:
    status = KIND_STATUS[cand["kind"]]
    match = find_match(conn, cand["company"], cand["title"], cand["advert_url"])
    if match is None:
        if cand["kind"] == "confirmation":
            return Plan("create", status, None, True, "Add as a new application (Applied)")
        earlier = _pending_confirmation(conn, cand)
        if earlier:
            return Plan("status", status, None, True,
                        f"Will update the new application from “{earlier['subject']}” → {status}")
        return Plan("create", status, None, False,
                    f"Couldn't match this to a tracked application. Tick to add it as a new one ({status}).")
    if match["status"] in CAN_MOVE_FROM[status]:
        return Plan("status", status, match, True, f"Update status: {match['status']} → {status}")
    return Plan("none", status, match, False, f"Already tracked ({match['status']}); nothing to change")


def _pending_confirmation(conn, cand):
    """An earlier confirmation in this same scan for the same job (it'll be created first on import)."""
    key, title = email_parse.norm_company(cand["company"]), email_parse.norm_title(cand["title"])
    for other in conn.execute("SELECT * FROM email_candidates WHERE kind = 'confirmation' AND id != ? "
                              "AND received_at <= ? ORDER BY received_at", (cand["id"], cand["received_at"])):
        if _company_matches(key, email_parse.norm_company(other["company"])):
            other_title = email_parse.norm_title(other["title"])
            if not title or not other_title or title in other_title or other_title in title:
                return other
    return None


# --- Applying -------------------------------------------------------------

def apply(conn, data_dir, picked_ids, edits) -> dict:
    """Do the ticked candidates (in date order) and dismiss the rest. `edits` maps id -> {company, title}."""
    result = {"created": [], "updated": [], "dismissed": 0}
    for cand in candidates(conn):
        if cand["id"] not in picked_ids:
            _mark_seen(conn, cand, "dismissed")
            result["dismissed"] += 1
            continue
        fields = {"company": cand["company"], "title": cand["title"], **edits.get(cand["id"], {})}
        p = plan(conn, {**dict(cand), **fields})  # re-plan: earlier picks may have created a match
        date_ = cand["received_at"][:10]
        if p.action == "create" or (p.action == "status" and p.match is None):
            app_id = records.create(conn, {
                "title": fields["title"] or "(job title not found)",
                "company": fields["company"] or "(company not found)",
                "location": cand["location"], "advert_url": cand["advert_url"],
                "source": importer.guess_source(cand["advert_url"]) if cand["advert_url"] else "",
                "notes": f"Imported from email “{cand['subject']}” received {date_}.",
            }, status=p.status, status_date=date_)
            result["created"].append(app_id)
        elif p.action == "status":
            app_id = p.match["id"]
            records.change_status(conn, app_id, p.status, date_, f"From email: {cand['subject']}"[:200])
            result["updated"].append(app_id)
        else:
            app_id = p.match["id"] if p.match else None
        if app_id and cand["raw"]:
            _attach_email(conn, data_dir, app_id, cand)
        _mark_seen(conn, cand, "imported")
    return result


def enrich(conn, app_ids) -> int:
    """Fill blank fields of new records from their advert link. Returns how many were enriched."""
    count = 0
    for app_id in app_ids:
        app = records.get(conn, app_id)
        if not app or not app["advert_url"]:
            continue
        try:
            fetched = importer.import_from_url(app["advert_url"]).fields
        except importer.ImportFailed:
            continue
        merged = {k: app[k] for k in records.TEXT_FIELDS + records.DATE_FIELDS}
        for key, value in fetched.items():
            if key in merged and value and (not merged[key] or re.match(r"^\((?:job title|company) not found\)$", merged[key] or "")):
                merged[key] = value
        records.update(conn, app_id, merged)
        count += 1
    return count


def _attach_email(conn, data_dir, app_id, cand):
    app = records.get(conn, app_id)
    name = attachments.slugify(cand["subject"], max_len=50) + ".eml"
    attachments.save_file(conn, data_dir, app, name, f"{KIND_LABEL[cand['kind']]} ({cand['received_at'][:10]})",
                          lambda path: path.write_bytes(cand["raw"]))


def _mark_seen(conn, cand, decision):
    conn.execute("INSERT OR REPLACE INTO email_seen (message_id, decision, decided_at) VALUES (?, ?, ?)",
                 (cand["message_id"], decision, now()))
    conn.execute("DELETE FROM email_candidates WHERE id = ?", (cand["id"],))
