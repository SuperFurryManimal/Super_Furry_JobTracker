"""Recognise job-application emails and pull out company, job title and advert link.

Pure functions (no network, no database) so they're easy to test. These are heuristics:
they work well for emails from common hiring systems (Greenhouse, Lever, Workable,
Ashby, Workday, LinkedIn…) and are hit-and-miss for free-form emails, which is why
everything found is shown for review before anything is imported.
"""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime
from html import unescape

from .importer import html_to_text, parse_html


@dataclass
class ParsedEmail:
    message_id: str
    received: str  # 'YYYY-MM-DD HH:MM:SS', local time
    sender_name: str
    sender_addr: str
    subject: str
    text: str
    links: list = field(default_factory=list)


@dataclass
class Finding:
    kind: str  # 'confirmation', 'rejection' or 'interview'
    company: str = ""
    title: str = ""
    location: str = ""
    advert_url: str = ""


# --- Reading the email ----------------------------------------------------

def parse_message(raw: bytes) -> ParsedEmail:
    msg = message_from_bytes(raw, policy=policy.default)
    subject = re.sub(r"\s+", " ", _header(msg, "Subject"))
    name, addr = parseaddr(_header(msg, "From"))
    try:
        received = parsedate_to_datetime(_header(msg, "Date")).astimezone().replace(tzinfo=None)
    except (TypeError, ValueError):
        received = datetime.now()
    message_id = _header(msg, "Message-ID") or "sha1:" + hashlib.sha1(raw).hexdigest()

    html, plain = _content(msg, "html"), _content(msg, "plain")
    links = [unescape(u) for u in re.findall(r'href\s*=\s*["\']([^"\']+)', html, re.I)] if html else []
    html_text = html_to_text(parse_html(html)) if html else ""
    # Some senders put a useless "view this email in your browser" stub in the plain part.
    text = plain if len(plain.strip()) >= 80 or not html_text else html_text
    links += re.findall(r"https?://[^\s<>\"')\]]+", text)
    return ParsedEmail(message_id=message_id, received=received.replace(microsecond=0).isoformat(sep=" "),
                       sender_name=name.strip(), sender_addr=addr.lower().strip(), subject=subject,
                       text=text.strip(), links=links)


def _header(msg, name):
    try:
        return str(msg.get(name, "") or "").strip()
    except Exception:
        return ""


def _content(msg, subtype):
    part = msg.get_body(preferencelist=(subtype,))
    if part is None:
        return ""
    try:
        return part.get_content()
    except (LookupError, UnicodeError, KeyError):
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


# --- Deciding what kind of email it is -----------------------------------

ALERT = re.compile(
    r"job alert|jobs? (?:you|that) (?:may|might) (?:be interested|like)|recommended (?:jobs|for you)|"
    r"new jobs? (?:for|matching|in|near)|jobs? matching|is hiring|are hiring|top job picks|"
    r"(?:viewed|saw) your profile|weekly digest|newsletter|webinar|apply now|similar jobs", re.I)
CONTEXT = re.compile(r"applica|applied|applying|candidacy|candidate|position|\brole\b|vacancy|opportunity|"
                     r"hiring|recruit", re.I)
REJECTION = re.compile(
    r"unfortunately|not (?:to )?(?:be )?mov(?:e|ing) forward|decided to (?:pursue|proceed with|move forward with|"
    r"progress with) other|other candidates (?:whose|who)|will not be (?:progressing|proceeding|taking)|"
    r"not (?:been )?(?:successful|shortlisted|selected)|\bunsuccessful\b|regret to inform|"
    r"(?:position|role|vacancy) has (?:now )?been filled|no longer (?:being )?considered|"
    r"decided not to (?:proceed|progress|move)", re.I)
INTERVIEW_SUBJECT = re.compile(r"\binterview|next steps?\b|invitation to|let'?s (?:chat|talk|speak)|"
                               r"schedul|book (?:a|your) ", re.I)
INTERVIEW_BODY = re.compile(
    r"invite you (?:to|for) (?:an? )?(?:\w+ ){0,2}(?:interview|call|chat|conversation|meeting)|"
    r"(?:schedule|arrange|book|set up) (?:an?|your|some) (?:\w+ ){0,2}(?:interview|call|chat|time)|"
    r"would (?:love|like) to (?:invite you|speak|chat|meet|talk)|move (?:you )?(?:forward )?to the next (?:stage|round|step)|"
    r"calendly\.com|share (?:your|some) availability", re.I)
CONFIRMATION = re.compile(
    r"thanks?(?: you)? for (?:applying|your application|submitting)|application (?:has been |was )?"
    r"(?:received|submitted|sent|complete)|received your application|your application (?:to|for|was sent|has been)|"
    r"successfully (?:applied|submitted)|application confirmation|we(?:'ve| have) (?:received|got) your|"
    r"thank you for your interest in", re.I)


def classify(p: ParsedEmail):
    subject, body = p.subject, p.text[:5000]
    if ALERT.search(subject):
        return None
    both = subject + "\n" + body
    if not CONTEXT.search(both):
        return None
    # Order matters: a rejection usually also says "thank you for applying".
    if REJECTION.search(both):
        return "rejection"
    if INTERVIEW_SUBJECT.search(subject) or INTERVIEW_BODY.search(body):
        return "interview"
    if CONFIRMATION.search(subject) or CONFIRMATION.search(body[:2000]):
        return "confirmation"
    return None


# --- Pulling out company / title / link ----------------------------------

_TITLE = r"(?P<title>[^\n.!?:;]{3,90}?)"
_COMPANY = r"(?P<company>(?-i:[A-Z0-9])[^\n.!?,:;()]{1,60}?)"
_END = r"(?=\s*(?:[.!?,\n:;(]|$|\s(?:and|we|team|has|is|was|-|–|—)\s))"
_ROLE_WORDS = r"(?: role| position| job| vacancy| opportunity)?"

PATTERNS = [re.compile(p, re.I | re.M) for p in (
    rf"your application was sent to {_COMPANY}{_END}",                                          # LinkedIn
    rf"(?:applying|application|applied|interest) (?:for|to|in) (?:the |our )?(?:position of |role of |post of )?"
    rf"{_TITLE}{_ROLE_WORDS} (?:at|with) {_COMPANY}{_END}",
    rf"(?:received|receipt of) your application for (?:the |our )?(?:position of |role of )?{_TITLE}{_ROLE_WORDS}{_END}",
    rf"(?:applying|application|applied) (?:for|to) (?:the |our )?(?:position of |role of |post of ){_TITLE}{_END}",
    rf"(?:applying|application|applied) (?:for|to) (?:the |our ){_TITLE} (?:role|position|job|vacancy){_END}",
    rf"(?:applying|application|interest|applied) (?:to|in|with|at) {_COMPANY}{_END}",
    rf"^{_COMPANY} ?[-–|:] ?(?:your )?(?:application|thank)",
    rf"^(?:application (?:received|confirmation|update)|thank you for applying|next steps?|interview(?: invitation| request)?|"
    rf"invitation to interview|indeed application)(?: for)? ?[-–|:] ?{_TITLE}$",
    # Last resort, allowing commas in the title: "applying for Engineer II, Prime Video (ID: 123)"
    r"(?:applying|applied|application) for (?:the )?(?P<title>[^\n.!?:;(]{3,90}?)(?=\s*(?:[.!?\n:;(]|$))",
)]

BAD_TITLES = re.compile(r"^(?:this|that|the|a|an|our|your|us|it|them)(?: (?:role|position|job|team|opportunity|"
                        r"vacancy|company))?$|^(?:position|role|job|opportunity|applying|interest)$", re.I)
COMPANY_NOISE = re.compile(
    r"\s*(?:\bvia\b.*|[-–|]\s*$|\b(?:recruiting|recruitment|careers?|talent(?: acquisition)?(?: team)?|"
    r"hiring(?: team)?|hr|people(?: team)?|jobs|team|notifications?|no-?reply)\b.*)$", re.I)
GENERIC_SENDERS = re.compile(
    r"^(?:no-?reply|do-?not-?reply|notifications?|careers?|jobs?|recruit\w*|talent\w*|hr|hiring\w*|"
    r"linkedin|indeed|workday|greenhouse|lever|workable|ashby|smartrecruiters|icims|"
    r"the hiring team|hiring team|team|support|info)$", re.I)
HIRING_SYSTEMS = ("greenhouse", "lever.co", "workable", "ashbyhq", "workday", "smartrecruiters", "icims",
                  "successfactors", "taleo", "teamtailor", "recruitee", "bamboohr", "jobvite", "pinpointhq",
                  "breezy", "personio", "linkedin", "indeed", "applytojob", "jazzhr", "hibob", "rippling",
                  "gem.com", "otta", "welcometothejungle", "reed.co.uk", "totaljobs", "cv-library", "glassdoor",
                  "oraclecloud", "tal.net", "eightfold", "sendgrid", "mailgun", "amazonses", "hirehive", "join.com")
PERSONAL_MAIL = ("gmail.", "googlemail.", "outlook.", "hotmail.", "live.", "yahoo.", "icloud.", "me.com", "aol.",
                 "proton")
COMPANY_SUFFIX = re.compile(r"[\s,]+(?:ltd|limited|inc|llc|plc|gmbh|group|co|corp|corporation|uk|holdings)\.?$", re.I)

POSTING_URLS = [
    (re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[\w%-]*?-)?(\d{6,})"),
     lambda m: f"https://www.linkedin.com/jobs/view/{m.group(1)}/"),
    (re.compile(r"https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/[\w-]+/jobs/\d+"), None),
    (re.compile(r"https?://jobs\.(?:eu\.)?lever\.co/[\w.-]+/[0-9a-f-]{36}"), None),
    (re.compile(r"https?://jobs\.ashbyhq\.com/[\w.-]+/[0-9a-f-]{36}"), None),
    (re.compile(r"https?://apply\.workable\.com/(?!j/)[\w-]+/j/\w+"), None),
    (re.compile(r"https?://[\w.-]+\.myworkdayjobs\.com/[^\s\"'<>?#]+/job/[^\s\"'<>?#]+"), None),
    (re.compile(r"https?://jobs\.smartrecruiters\.com/[\w-]+/\d+[\w-]*"), None),
    (re.compile(r"https?://(?:www\.)?reed\.co\.uk/jobs/[\w-]+/\d+"), None),
    (re.compile(r"https?://[\w.]*indeed\.[\w.]+/viewjob\?jk=\w+"), None),
]


def analyse(p: ParsedEmail):
    """A Finding if this looks like an application email, else None."""
    kind = classify(p)
    if not kind:
        return None
    found = Finding(kind=kind)
    if "linkedin." in p.sender_addr:
        _linkedin(p, found)
    elif "indeed." in p.sender_addr:
        _indeed(p, found)
    for text in (p.subject, _first_paragraphs(p.text)):
        for pattern in PATTERNS:
            for m in pattern.finditer(text):
                groups = m.groupdict()
                if not found.title and groups.get("title"):
                    found.title = clean_title(groups["title"])
                if not found.company and groups.get("company"):
                    found.company = clean_company(groups["company"])
            if found.title and found.company:
                break
    if not found.company:
        found.company = company_from_sender(p.sender_name, p.sender_addr)
    found.advert_url = posting_url(p.links)
    return found


def _first_paragraphs(text, limit=1500):
    return re.sub(r"[ \t]+", " ", text[:limit])


def _linkedin(p: ParsedEmail, found: Finding):
    """LinkedIn 'Your application was sent to X' emails list title / company / location on separate lines."""
    m = re.search(r"application was sent to (.+)$", p.subject, re.I)
    if not m:
        return
    company = m.group(1).strip()
    lines = [ln.strip() for ln in p.text.splitlines() if ln.strip()]
    for i, line in enumerate(lines):
        if i and line.startswith(company) and "application was sent" not in line.lower():
            candidate = lines[i - 1]
            if "application" not in candidate.lower() and len(candidate) < 120:
                found.title = clean_title(candidate)
            rest = line[len(company):].strip(" ·•|-–")
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            found.location = rest or (nxt if not re.match(r"(applied|view|see|you|your)\b", nxt, re.I)
                                      and len(nxt) < 80 else "")
            break
    found.company = company


def _indeed(p: ParsedEmail, found: Finding):
    """Indeed confirmations: subject 'Indeed Application: <title>', then '<Company> - <Location>' under the title."""
    m = re.match(r"indeed application:\s*(.+)$", p.subject, re.I)
    if not m:
        return
    found.title = clean_title(m.group(1))
    lines = [ln.strip() for ln in p.text.splitlines() if ln.strip()]
    for i, line in enumerate(lines[:-1]):
        if line == m.group(1).strip():
            company, _, location = lines[i + 1].partition(" - ")
            found.company, found.location = company.strip(), location.strip()
            break


def clean_title(title: str) -> str:
    title = re.sub(r"\s+", " ", title).strip(" \"'“”‘’-–")
    title = re.sub(r"^(?:the|our|a|an) ", "", title, flags=re.I)
    title = re.sub(r"\s*[(\[]?\b(?:req(?:uisition)?|job|ref)?\s*(?:id|#|no\.?)?[:#\s]*[A-Z]{0,4}[-_]?\d{4,}[)\]]?$",
                   "", title, flags=re.I).strip(" -–")  # trailing requisition numbers, e.g. "(R12345)" or "- JR-20931"
    title = re.sub(r"\s+(?:role|position|job|vacancy)$", "", title, flags=re.I).strip(" -–")
    return "" if BAD_TITLES.match(title) else title


def clean_company(company: str) -> str:
    company = re.sub(r"\s+", " ", company).strip(" \"'“”‘’!-–")
    company = re.sub(r"^the ", "", company, flags=re.I) if len(company.split()) > 1 else company
    company = COMPANY_NOISE.sub("", company).strip(" -–|")
    return "" if GENERIC_SENDERS.match(company) or len(company) < 2 else company


def company_from_sender(name: str, addr: str) -> str:
    company = clean_company(name) if name else ""
    if company and "@" not in company and not _is_person(name, addr):
        return company
    domain = addr.split("@")[-1]
    if not domain or any(s in domain for s in HIRING_SYSTEMS + PERSONAL_MAIL):
        return ""
    # careers@mail.acme-robotics.co.uk -> "Acme Robotics"
    parts = [p for p in domain.split(".") if p not in ("mail", "email", "careers", "jobs", "hr", "talent", "e", "info")]
    main = parts[-3] if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "ac") else parts[-2] if len(parts) >= 2 else ""
    return main.replace("-", " ").title()


def _is_person(name: str, addr: str) -> bool:
    """'Jane Smith <jane@acme.com>' is a person, not a company: part of the name appears in the address."""
    local, domain = addr.lower().split("@")[0], addr.lower().split("@")[-1]
    if any(h in domain for h in HIRING_SYSTEMS) or COMPANY_NOISE.search(name):
        return False  # e.g. "Umbrella Careers <umbrella@myworkday.com>" is the company
    return any(len(w) >= 3 and w in local for w in re.findall(r"[a-z]+", name.lower()))


def posting_url(links) -> str:
    for link in links:
        for pattern, build in POSTING_URLS:
            m = pattern.search(link)
            if m:
                return build(m) if build else m.group(0)
    return ""


def norm_company(name: str) -> str:
    name = COMPANY_SUFFIX.sub("", (name or "").lower().replace("&", " and "))
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"^the\s+", "", name))


def norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
