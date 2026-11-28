"""Pull job details from an advert URL.

Strategy, best source first:
1. schema.org JobPosting data (JSON-LD) — most job sites embed this for Google Jobs,
   and it has clean title/company/location/salary/description fields.
2. Page metadata (og: tags, <title>, <h1>) for title/company.
3. The block of the page holding most of its paragraph text, as the description.

Only the advert's own site is contacted; nothing is sent anywhere else.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

# A normal browser User-Agent: many sites serve bots an empty page.
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 15

SOURCE_BY_DOMAIN = [
    ("linkedin.", "LinkedIn"), ("indeed.", "Indeed"),
    ("glassdoor.", "Job board"), ("reed.co.uk", "Job board"), ("totaljobs.", "Job board"),
    ("cv-library.", "Job board"), ("otta.", "Job board"), ("welcometothejungle.", "Job board"),
    ("monster.", "Job board"), ("guardian.", "Job board"), ("wellfound.", "Job board"),
    ("greenhouse.io", "Company website"), ("lever.co", "Company website"), ("workable.com", "Company website"),
    ("ashbyhq.com", "Company website"), ("smartrecruiters.", "Company website"), ("myworkdayjobs.", "Company website"),
    ("teamtailor.", "Company website"), ("recruitee.", "Company website"), ("bamboohr.", "Company website"),
    ("personio.", "Company website"), ("pinpointhq.", "Company website"), ("breezy.hr", "Company website"),
]
# Friendly names for the job list's "Site" column, matched against the advert link's host.
SITE_NAMES = [
    ("linkedin.", "LinkedIn"), ("indeed.", "Indeed"), ("glassdoor.", "Glassdoor"), ("reed.co.uk", "Reed"),
    ("totaljobs.", "Totaljobs"), ("cv-library.", "CV-Library"), ("otta.", "Otta"),
    ("welcometothejungle.", "Welcome to the Jungle"), ("monster.", "Monster"), ("guardian.", "Guardian Jobs"),
    ("wellfound.", "Wellfound"), ("findajob.dwp.gov.uk", "Find a job (GOV.UK)"), ("adzuna.", "Adzuna"),
    ("jobsite.", "Jobsite"), ("cwjobs.", "CWJobs"), ("technojobs.", "Technojobs"), ("hays.", "Hays"),
    ("michaelpage.", "Michael Page"), ("roberthalf.", "Robert Half"),
    ("greenhouse.io", "Greenhouse"), ("lever.co", "Lever"), ("workable.com", "Workable"), ("ashbyhq.com", "Ashby"),
    ("smartrecruiters.", "SmartRecruiters"), ("myworkdayjobs.", "Workday"), ("teamtailor.", "Teamtailor"),
    ("recruitee.", "Recruitee"), ("bamboohr.", "BambooHR"), ("personio.", "Personio"), ("pinpointhq.", "Pinpoint"),
    ("breezy.hr", "Breezy"), ("jobvite.", "Jobvite"), ("icims.", "iCIMS"), ("successfactors.", "SuccessFactors"),
    ("taleo.", "Taleo"),
]


def site_name(url: str) -> str:
    """'https://www.linkedin.com/jobs/view/1' -> 'LinkedIn'; 'https://careers.acme.com/x' -> 'acme.com'."""
    host = urlparse(url or "").netloc.lower().split("@")[-1].split(":")[0]
    if not host:
        return ""
    known = next((name for domain, name in SITE_NAMES if domain in host), None)
    if known:
        return known
    parts = host.split(".")
    while len(parts) > 2 and parts[0] in ("www", "jobs", "careers", "career", "apply", "boards", "job", "work", "en", "uk"):
        parts = parts[1:]
    return ".".join(parts)


CURRENCY_SYMBOLS = {"GBP": "£", "USD": "$", "EUR": "€", "AUD": "A$", "CAD": "C$", "NZD": "NZ$"}
SALARY_UNITS = {"YEAR": "per year", "MONTH": "per month", "WEEK": "per week", "DAY": "per day", "HOUR": "per hour"}

FIELD_LABELS = {"title": "job title", "company": "company", "location": "location", "salary": "salary",
                "deadline": "closing date", "job_description": "job description", "source": "source"}


class ImportFailed(Exception):
    """Raised with a message that's safe and useful to show the user."""


@dataclass
class ImportResult:
    fields: dict
    found: list = field(default_factory=list)  # human-readable names of what was filled in
    used_structured_data: bool = False


# --- Public entry point ---------------------------------------------------

def import_from_url(url: str) -> ImportResult:
    url = normalise_url(url)
    adapter = next((fn for pattern, fn in SITE_ADAPTERS if re.match(pattern, url)), None)
    fields = adapter(url) if adapter else extract(fetch(url), url)
    fields["advert_url"] = url
    fill_from_text(fields)
    if not fields.get("source"):
        fields["source"] = guess_source(url)
    found = [label for key, label in FIELD_LABELS.items() if fields.get(key)]
    return ImportResult(fields=fields, found=found, used_structured_data=fields.pop("_structured", False))


def normalise_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ImportFailed("Paste a link to the job advert first.")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ImportFailed("That doesn't look like a web link.")
    # LinkedIn search/collection pages carry the job in ?currentJobId= — point at the job itself.
    if "linkedin." in parsed.netloc:
        job_id = parse_qs(parsed.query).get("currentJobId", [None])[0]
        if job_id and job_id.isdigit():
            return f"https://www.linkedin.com/jobs/view/{job_id}/"
    return url


def guess_source(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return next((source for domain, source in SOURCE_BY_DOMAIN if domain in host), "")


def fetch(url: str, want_json=False) -> str:
    accept = "application/json" if want_json else "text/html,application/xhtml+xml"
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en-GB,en;q=0.9"})
    host = urlparse(url).netloc
    try:
        with urlopen(req, timeout=TIMEOUT) as resp:
            allowed = ("application/json",) if want_json else ("text/html", "application/xhtml+xml")
            if resp.headers.get_content_type() not in allowed:
                raise ImportFailed("That link isn't a web page (it might be a PDF or file download).")
            raw = resp.read(MAX_BYTES)
            charset = resp.headers.get_content_charset()
    except HTTPError as e:
        if e.code in (401, 403, 429, 999):
            raise ImportFailed(f"{host} blocked the request (error {e.code}). Some sites, like LinkedIn and "
                               "Indeed, often refuse automated access. Paste the details in by hand instead.")
        if e.code in (404, 410):
            raise ImportFailed(f"The advert wasn't found (error {e.code}). It may have been taken down.")
        raise ImportFailed(f"{host} returned error {e.code}.")
    except URLError as e:
        raise ImportFailed(f"Couldn't reach {host}. Check the link and your internet connection. ({e.reason})")
    except (TimeoutError, OSError):
        raise ImportFailed(f"{host} took too long to respond.")
    if not charset:
        m = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', raw[:4096], re.I)
        charset = m.group(1).decode() if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


# --- Site adapters ----------------------------------------------------------
# For sites whose pages are built by JavaScript (so the HTML has no job text),
# but which publish the same advert as JSON at a public address.

def from_workable(url: str) -> dict:
    account, code = re.match(r"https?://apply\.workable\.com/([\w-]+)/j/(\w+)", url).groups()
    data = json.loads(fetch(f"https://apply.workable.com/api/v2/accounts/{account}/jobs/{code}", want_json=True))
    loc = data.get("location") or {}
    location = ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)
    if data.get("remote") or data.get("workplace") == "remote":
        location = f"Remote ({location})" if location else "Remote"
    sections = [("", data.get("description")), ("Requirements", data.get("requirements")),
                ("Benefits", data.get("benefits"))]
    description = "\n\n".join(
        (f"{heading}\n\n" if heading else "") + html_to_text(parse_html(body)) for heading, body in sections if body)
    company = account.replace("-", " ").title()
    return {"title": data.get("title", ""), "company": company, "location": location,
            "job_description": description, "_structured": True}


SITE_ADAPTERS = [
    (r"https?://apply\.workable\.com/(?!j/)[\w-]+/j/\w+", from_workable),
]


# --- Extraction -----------------------------------------------------------

def extract(html: str, url: str = "") -> dict:
    root = parse_html(html)
    fields = {}
    posting = find_job_posting(root)
    if posting:
        fields = from_job_posting(posting)
        fields["_structured"] = True
    fallback = from_page(root, urlparse(url).netloc.lower())
    for key, value in fallback.items():
        if value and not fields.get(key):
            fields[key] = value
    return fields


def find_job_posting(root):
    for script in root.find_all("script"):
        if "ld+json" not in script.attrs.get("type", ""):
            continue
        try:
            data = json.loads(script.text().strip())
        except ValueError:
            continue
        for item in _walk_json(data):
            types = item.get("@type")
            types = types if isinstance(types, list) else [types]
            if "JobPosting" in types:
                return item
    return None


def _walk_json(data):
    if isinstance(data, list):
        for x in data:
            yield from _walk_json(x)
    elif isinstance(data, dict):
        yield data
        if "@graph" in data:
            yield from _walk_json(data["@graph"])


def _name(value):
    if isinstance(value, dict):
        return (value.get("name") or "").strip()
    return value.strip() if isinstance(value, str) else ""


def from_job_posting(p: dict) -> dict:
    description = p.get("description") or ""
    if "&lt;" in description:  # some sites double-escape the HTML
        description = unescape(description)
    return {
        "title": unescape(_name(p.get("title"))),
        "company": unescape(_name(p.get("hiringOrganization"))),
        "location": format_location(p),
        "salary": format_salary(p.get("baseSalary")),
        "deadline": _date(p.get("validThrough")),
        "job_description": html_to_text(parse_html(description)) if description else "",
    }


def format_location(p: dict) -> str:
    places = []
    locations = p.get("jobLocation") or []
    for loc in locations if isinstance(locations, list) else [locations]:
        addr = loc.get("address", loc) if isinstance(loc, dict) else loc
        if isinstance(addr, str):
            text = addr
        elif isinstance(addr, dict):
            country = _name(addr.get("addressCountry"))
            parts = [_name(addr.get("addressLocality")), _name(addr.get("addressRegion"))]
            parts = [x for x in parts if x] or [country]
            text = ", ".join(x for x in parts if x)
        else:
            text = ""
        if text and text not in places:
            places.append(text)
    location = "; ".join(places[:4]) + (" + more" if len(places) > 4 else "")
    if "TELECOMMUTE" in str(p.get("jobLocationType", "")).upper():
        location = f"Remote ({location})" if location else "Remote"
    return unescape(location)


def format_salary(base) -> str:
    if not isinstance(base, dict):
        return base.strip() if isinstance(base, str) else ""
    symbol = CURRENCY_SYMBOLS.get(base.get("currency", ""), (base.get("currency") or "") + " ")
    value = base.get("value")
    unit = ""
    if isinstance(value, dict):
        unit = SALARY_UNITS.get(str(value.get("unitText", "")).upper(), "")
        low, high = value.get("minValue"), value.get("maxValue")
        if low is None and high is None:
            low = value.get("value")
    else:
        low, high = value, None

    def money(x):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return ""
        return f"{symbol}{x:,.0f}" if x >= 100 else f"{symbol}{x:,.2f}"

    amounts = [m for m in (money(low), money(high)) if m]
    if not amounts or all(float(v or 0) == 0 for v in (low, high) if v is not None):
        return ""
    text = " – ".join(dict.fromkeys(amounts))  # dedupe when min == max
    return f"{text} {unit}".strip()


def _date(value) -> str:
    m = re.match(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return m.group(0) if m else ""


# --- Salary and closing date from the advert's own words ------------------
# Most pages (LinkedIn especially) carry no structured salary or closing date, but the
# advert text often says "Salary: up to £50,000" or "Closing date: 30 November 2026".

def fill_from_text(fields: dict, today=None) -> dict:
    """Fill a blank salary/deadline from the job description text. Never overwrites."""
    text = fields.get("job_description") or ""
    if text and not fields.get("salary"):
        fields["salary"] = salary_from_text(text)
    if text and not fields.get("deadline"):
        fields["deadline"] = deadline_from_text(text, today)
    return fields


_NUM = r"\d[\d,]*(?:\.\d+)?"
_MONEY = rf"[£$€]\s?{_NUM}\s?[kK]?(?![\w£$€])"
_UNIT = (r"(?:per\s+(?:annum|year|month|week|day|hour)|p\.?\s?a\.?(?!\w)|pro[\s-]rata|a\s+(?:year|month|week|day)"
         r"|an\s+hour|/\s?(?:yr|year|annum|day|hr|hour))")
_MONEY_RANGE = re.compile(
    rf"(?:up\s+to\s+|from\s+|circa\s+|c\.\s?)?{_MONEY}(?:\s*(?:-|–|—|to)\s*(?:[£$€]\s?)?{_NUM}\s?[kK]?(?![\w£$€]))?"
    rf"(?:\s*\+\s*(?:bonus|benefits|car allowance|package))?(?:\s*{_UNIT})?(?!\s*(?:million|billion|bn|m)\b)", re.I)
_SALARY_LABEL = re.compile(
    r"^[\W_]*(?:base\s+|basic\s+|starting\s+)?(?:salary|pay|compensation|remuneration|day\s+rate|rate|package)"
    r"(?:\s+(?:range|band|and\s+benefits))?\s*(?::|-|–|—|\bis\b)\s*(.+)$", re.I | re.M)


def salary_from_text(text: str) -> str:
    """'Salary: Up to £50,000 + benefits' -> that value; else the first salary-like amount, or ''."""
    for m in _SALARY_LABEL.finditer(text):
        value = re.sub(r"\s+", " ", m.group(1)).strip(" .;*")
        if re.search(r"\d", value) and len(value) <= 120:
            return value
    for m in _MONEY_RANGE.finditer(text):
        if _looks_like_pay(m.group(0)):
            return re.sub(r"\s+", " ", m.group(0)).strip()
    return ""


def _looks_like_pay(s: str) -> bool:
    """A figure of a plausible size for its pay period (yearly unless it says otherwise)."""
    unit = re.search(r"(day|hour|hr|week|month)\b", s, re.I)
    low, high = {"hour": (8, 500), "hr": (8, 500), "day": (80, 3_000), "week": (300, 15_000),
                 "month": (1_000, 80_000)}.get(unit.group(1).lower() if unit else "", (15_000, 1_000_000))
    values = []
    for num, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s?([kK]?)", s):
        try:
            values.append(float(num.replace(",", "")) * (1000 if k else 1))
        except ValueError:
            pass
    return any(low <= v <= high for v in values)


_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?[\s-]+{_MONTH}\b\.?,?(?:[\s-]+(\d{{4}}))?", re.I), "dmy"),
    (re.compile(rf"\b{_MONTH}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b,?(?:\s+(\d{{4}}))?", re.I), "mdy"),
    (re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4}|\d{2})\b"), "dmy_num"),  # UK order
]
_DEADLINE_CUE = re.compile(
    r"closing\s+date|closes|closing|close\s+on|deadline|apply\s+(?:by|before)|open\s+until"
    r"|applications?\s+(?:must\s+be\s+(?:received|submitted)|by)", re.I)


def deadline_from_text(text: str, today=None) -> str:
    """'Closing date: 30 November 2026' -> '2026-11-30'. Only dates next to a closing-date cue count."""
    today = today or date.today()
    for line in text.splitlines():
        for cue in _DEADLINE_CUE.finditer(line):
            found = _first_date(line[cue.end():cue.end() + 80], today)
            if found:
                return found
    return ""


def _first_date(s: str, today) -> str:
    hits = []
    for pattern, order in _DATE_PATTERNS:
        m = pattern.search(s)
        if not m:
            continue
        g = m.groups()
        try:
            if order == "ymd":
                y, mo, d = int(g[0]), int(g[1]), int(g[2])
            elif order == "dmy":
                d, mo, y = int(g[0]), _MONTHS[g[1][:3].lower()], int(g[2]) if g[2] else None
            elif order == "mdy":
                mo, d, y = _MONTHS[g[0][:3].lower()], int(g[1]), int(g[2]) if g[2] else None
            else:
                d, mo, y = int(g[0]), int(g[1]), int(g[2])
                y = y + 2000 if y < 100 else y
            if y is None:  # "closes 5 December": the next one, allowing for a recently passed date
                y = today.year
                if date(y, mo, d) < date.fromordinal(today.toordinal() - 60):
                    y += 1
            hits.append((m.start(), date(y, mo, d).isoformat()))
        except (ValueError, KeyError):
            continue
    return min(hits)[1] if hits else ""


def from_page(root, host="") -> dict:
    meta = {}
    for tag in root.find_all("meta"):
        key = tag.attrs.get("property") or tag.attrs.get("name")
        if key and tag.attrs.get("content"):
            meta.setdefault(key.lower(), unescape(tag.attrs["content"]).strip())
    page_title = next((t.text().strip() for t in root.find_all("title")), "")
    h1 = next((t.text().strip() for t in root.find_all("h1") if t.text().strip()), "")

    title, company = split_title(page_title)
    title = h1 or meta.get("og:title") or title
    content = marked_description(root) or main_content(root)
    location = ""
    if "greenhouse.io" in host:  # Greenhouse puts the location in og:description
        location = meta.get("og:description", "")[:120]
    if "linkedin." in host:  # LinkedIn's public job page "top card"
        title = _first_text(root, "topcard__title") or title
        company = _first_text(root, "topcard__org-name-link") or company
        location = next((t for n in root.find_marked("topcard__flavor--bullet")
                         if "num-applicants" not in n.attrs.get("class", "")
                         for t in [re.sub(r"\s+", " ", n.text()).strip()] if t), "")
    return {
        "title": re.sub(r"\s+", " ", title)[:200],
        "company": company or "",
        "location": location,
        "job_description": html_to_text(content) if content is not None else "",
    }


# class/id fragments that job sites use for the advert body, most specific first
DESCRIPTION_MARKERS = ("description__text", "jobdescriptiontext", "job-description", "job_description",
                       "jobdescription", "posting-description", "vacancy-description", "job-details")


def marked_description(root):
    for marker in DESCRIPTION_MARKERS:
        for node in root.find_marked(marker):
            if node.tag not in SKIP and len(node.text().strip()) >= 200:
                return node
    return None


def _first_text(root, marker):
    node = next(root.find_marked(marker), None)
    return re.sub(r"\s+", " ", node.text()).strip() if node else ""


def split_title(text: str):
    """Pull title/company from common <title> patterns, e.g. 'Job Application for X at Y'."""
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s*[|–—-]\s*(LinkedIn( Jobs)?|Indeed.*|Glassdoor|Workable|Lever)$", "", text, flags=re.I)
    m = re.match(r"^(?:Job Application for |Apply for )?(.+?) (?:at|@) (.+)$", text, re.I)
    if m:  # company may be followed by " — Location" or " | Site"
        return m.group(1), re.split(r" [—|] ", m.group(2))[0]
    m = re.match(r"^(.+?) hiring (.+?)(?: in .+)?$", text)  # LinkedIn: "Acme hiring Designer in London"
    if m:
        return m.group(2), m.group(1)
    return text, ""


# --- Minimal HTML tree (stdlib only) --------------------------------------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "aside", "button", "iframe",
        "template", "select", "head"}
PARAGRAPH = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote", "pre", "section"}
BLOCK = PARAGRAPH | {"div", "li", "tr", "dl", "dt", "dd", "article", "main", "hr"}
CONTAINERS = {"div", "section", "article", "main", "td", "body"}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag, self.attrs, self.children, self.parent = tag, attrs or {}, [], parent

    def find_all(self, tag):
        for child in self.children:
            if isinstance(child, Node):
                if child.tag == tag:
                    yield child
                yield from child.find_all(tag)

    def text(self):
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def find_marked(self, *needles):
        """Elements whose class or id contains any of the given substrings."""
        for node in self.iter():
            marks = (node.attrs.get("class", "") + " " + node.attrs.get("id", "")).lower()
            if any(n in marks for n in needles):
                yield node

    def iter(self):
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.iter()


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.current = Node("root")

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "li") and self.current.tag == tag:  # implicitly closed by a sibling
            self.current = self.current.parent
        node = Node(tag, {k: v or "" for k, v in attrs}, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.current.children.append(Node(tag, {k: v or "" for k, v in attrs}, self.current))

    def handle_endtag(self, tag):
        node = self.current
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:  # ignore stray closing tags
            self.current = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def parse_html(html: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def main_content(root):
    """The smallest container holding most of the page's paragraph and bullet text."""
    totals = {}

    def walk(node):
        if node.tag in SKIP:
            return 0
        total = 0
        for child in node.children:
            if isinstance(child, Node):
                total += walk(child)
        if node.tag in ("p", "li"):
            own = len(node.text().strip())
            total += own if own >= 25 else 0
        totals[id(node)] = total
        return total

    grand_total = walk(root)
    if grand_total < 200:
        return None
    best = root
    while True:  # descend while a single child container still holds 70%+ of the text
        nxt = next((c for c in best.children if isinstance(c, Node)
                    and totals.get(id(c), 0) >= 0.7 * grand_total), None)
        if nxt is None:
            return best
        best = nxt


PARA_BREAK, LINE_BREAK = "\x00", "\x01"


def html_to_text(node: Node) -> str:
    parts = []

    def walk(n, in_li=False):
        if isinstance(n, str):
            parts.append(re.sub(r"\s+", " ", n))
            return
        if n.tag in SKIP:
            return
        if n.tag == "br":
            parts.append(LINE_BREAK)
            return
        if in_li and n.tag in ("p", "div"):
            gap = " "  # <li><p>text</p></li> stays one bullet line
        else:
            gap = PARA_BREAK if n.tag in PARAGRAPH else LINE_BREAK if n.tag in BLOCK else ""
        parts.append(gap)
        if n.tag == "li":
            parts.append("- ")
        for child in n.children:
            walk(child, in_li or n.tag == "li")
        parts.append(gap)

    walk(node)
    # A run of breaks (plus any whitespace between them) becomes a blank line if any
    # of them was a paragraph break, otherwise a single newline.
    text = re.sub(r"[\s\x00\x01]*[\x00\x01][\s\x00\x01]*",
                  lambda m: "\n\n" if PARA_BREAK in m.group(0) else "\n", "".join(parts))
    lines = [re.sub(r" {2,}", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
