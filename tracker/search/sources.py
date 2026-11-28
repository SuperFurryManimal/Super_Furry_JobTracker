"""The job sources: one small adapter per site.

Each adapter has a pure parse_*() function (tested against saved responses in tests/fixtures/search)
and a fetch function that calls the site.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Callable

from . import http
from .listing import Listing, clean_text, money_range

DEFAULT_RADIUS = 20  # miles around each place you search near
DEFAULT_TERMS = ("software developer", "software engineer", "devops", "data engineer", "IT support",
                 "cyber security", "infrastructure engineer")


@dataclass
class Context:
    terms: tuple = DEFAULT_TERMS
    reed_key: str = ""
    adzuna_id: str = ""
    adzuna_key: str = ""
    places: tuple = ()     # towns or cities to search around (Job search settings)
    radius: int = DEFAULT_RADIUS


@dataclass
class Source:
    key: str
    name: str
    kind: str            # 'API', 'Feed' or 'Email alerts'
    home: str            # the site, for the Sources page
    fetch: Callable      # (Context) -> list[Listing]; None for email alerts
    it_only: bool = False  # True: the source only lists IT jobs, so skip the IT-title filter
    uk_only: bool = False  # True: the source only lists UK jobs, so unrecognised towns count as UK
    every_hours: float = 1  # don't fetch more often than this
    needs: tuple = ()    # Context fields that must be set (API keys)
    note: str = ""


# --- Date helpers -----------------------------------------------------------------

def iso_date(value) -> str:
    """Any common date format -> 'YYYY-MM-DD' (or '' if unreadable)."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        try:
            return datetime.fromtimestamp(int(value), tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    s = str(value).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})$", s)  # Reed: dd/mm/yyyy
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    try:
        return parsedate_to_datetime(s).date().isoformat()  # RSS: 'Wed, 11 Nov 2026 00:00:00 +0000'
    except (TypeError, ValueError, IndexError):
        return ""


# --- Reed (official API, free key) ------------------------------------------------------

def parse_reed(data, near=False) -> list:
    out = []
    for r in (data or {}).get("results", []):
        low, high = r.get("minimumSalary"), r.get("maximumSalary")
        # Reed gives contract rates in the same fields; anything under £2,000 is a day rate.
        per_day = any(isinstance(x, (int, float)) and 0 < x < 2000 for x in (low, high))
        out.append(Listing(
            source="reed", title=unescape(r.get("jobTitle") or ""), url=r.get("jobUrl") or "",
            company=unescape(r.get("employerName") or ""), location=r.get("locationName") or "",
            salary=money_range(low, high, "per day" if per_day else "per year"),
            description=clean_text(r.get("jobDescription") or "", 1500), posted_on=iso_date(r.get("date")),
            near=near))
    return out


def fetch_reed(ctx: Context) -> list:
    out = []
    for place in ctx.places or (None,):  # no area set: search the whole UK
        where = {"locationName": place, "distanceFromLocation": ctx.radius} if place else {}
        for term in ctx.terms:
            data = http.get_json("https://www.reed.co.uk/api/1.0/search",
                                 {"keywords": term, **where, "resultsToTake": 100},
                                 robots=False, auth=(ctx.reed_key, ""))
            out += parse_reed(data, near=bool(place))
    return out


# --- Adzuna (official API, free app id + key) -----------------------------------------------

def parse_adzuna(data, near=False) -> list:
    out = []
    for r in (data or {}).get("results", []):
        loc = r.get("location") or {}
        areas = [a for a in (loc.get("area") or []) if a != "UK"]
        location = loc.get("display_name") or ""
        # The area list ("Yorkshire And The Humber", "South Yorkshire", "Sheffield") makes classification reliable.
        for a in reversed(areas):
            if a.lower() not in location.lower():
                location = f"{location}, {a}" if location else a
        predicted = str(r.get("salary_is_predicted", "0")) == "1"
        low, high = r.get("salary_min"), r.get("salary_max")
        per_day = any(isinstance(x, (int, float)) and 0 < x < 2000 for x in (low, high))
        out.append(Listing(
            source="adzuna", title=clean_text(r.get("title") or "", 200), url=r.get("redirect_url") or "",
            company=unescape((r.get("company") or {}).get("display_name") or ""), location=location,
            salary="" if predicted else money_range(low, high, "per day" if per_day else "per year"),
            description=clean_text(r.get("description") or "", 1500), posted_on=iso_date(r.get("created")),
            work_type={"permanent": "permanent", "contract": "contract"}.get(r.get("contract_type") or "", ""),
            near=near))
    return out


def fetch_adzuna(ctx: Context) -> list:
    base = "https://api.adzuna.com/v1/api/jobs/gb/search/{page}"
    common = {"app_id": ctx.adzuna_id, "app_key": ctx.adzuna_key, "results_per_page": 50,
              "category": "it-jobs", "sort_by": "date", "max_days_old": 30, "content-type": "application/json"}
    queries = [({"where": place, "distance": round(ctx.radius * 1.609)}, 2, True) for place in ctx.places]
    queries += [({"what": "remote"}, 1, False), ({}, 1, False)]  # UK-wide: remote roles, then the newest IT jobs
    out = []
    for extra, pages, near in queries:
        for page in range(1, pages + 1):
            data = http.get_json(base.format(page=page), {**common, **extra}, robots=False)
            out += parse_adzuna(data, near=near)
            if len(data.get("results", [])) < common["results_per_page"]:
                break
    return out


# --- Hacker News "Who is hiring?" (official APIs) --------------------------------------------

def latest_hiring_thread(search_data) -> str:
    for hit in (search_data or {}).get("hits", []):
        if (hit.get("title") or "").lower().startswith("ask hn: who is hiring"):
            return str(hit.get("objectID"))
    return ""


def parse_hn_thread(item) -> list:
    """Top-level comments follow a loose convention: 'Company | Role | Location | Remote | Salary'."""
    from .listing import REMOTE_WORDS, UK_WORDS, is_it_role
    out = []
    for c in (item or {}).get("children", []):
        text = clean_text(c.get("text") or "", 3000)
        if not text or c.get("author") is None:
            continue  # deleted/flagged
        first = text.split("\n", 1)[0]
        parts = [p.strip() for p in first.split("|") if p.strip()]
        if len(parts) < 2:
            continue
        company = re.sub(r"\s*\(.*?\)\s*$", "", parts[0])[:80]
        role = next((p for p in parts[1:] if is_it_role(p)), parts[1])
        places = [p for p in parts[1:] if p is not role and (UK_WORDS.search(p.lower()) or REMOTE_WORDS.search(p.lower()))]
        out.append(Listing(
            source="hn", title=role[:150], company=company, location="; ".join(places)[:150],
            url=f"https://news.ycombinator.com/item?id={c.get('id')}", description=text[:2000],
            posted_on=iso_date(c.get("created_at")),
            remote=any(REMOTE_WORDS.search(p.lower()) for p in places)))
    return out


def fetch_hn(ctx: Context) -> list:
    found = http.get_json("https://hn.algolia.com/api/v1/search_by_date",
                          {"tags": "story,author_whoishiring", "hitsPerPage": 5}, robots=False)
    thread = latest_hiring_thread(found)
    if not thread:
        return []
    return parse_hn_thread(http.get_json(f"https://hn.algolia.com/api/v1/items/{thread}", robots=False))


# --- Remote job APIs ------------------------------------------------------------------------

def _remote_location(text) -> str:
    text = clean_text(str(text or ""), 200)
    return f"Remote ({text})" if text and "remote" not in text.lower() else (text or "Remote")


def parse_remoteok(data) -> list:
    out = []
    for r in (data or [])[1:] if isinstance(data, list) else []:  # first item is the legal notice
        if not isinstance(r, dict) or not r.get("position"):
            continue
        out.append(Listing(
            source="remoteok", title=unescape(r.get("position") or ""), company=unescape(r.get("company") or ""),
            url=r.get("url") or "", location=_remote_location(r.get("location")), remote=True,
            salary=money_range(r.get("salary_min") or None, r.get("salary_max") or None).replace("£", "$"),
            description=clean_text(r.get("description") or "", 1500), posted_on=iso_date(r.get("date"))))
    return out


def parse_remotive(data) -> list:
    return [Listing(
        source="remotive", title=unescape(r.get("title") or ""), company=unescape(r.get("company_name") or ""),
        url=r.get("url") or "", location=_remote_location(r.get("candidate_required_location")), remote=True,
        salary=(r.get("salary") or "").strip(), description=clean_text(r.get("description") or "", 1500),
        posted_on=iso_date(r.get("publication_date")),
        work_type="contract" if r.get("job_type") in ("contract", "freelance") else "")
        for r in (data or {}).get("jobs", [])]


def parse_workingnomads(data) -> list:
    return [Listing(
        source="workingnomads", title=unescape(r.get("title") or ""), company=unescape(r.get("company_name") or ""),
        url=r.get("url") or "", location=_remote_location(r.get("location")), remote=True,
        description=clean_text(r.get("description") or "", 1500), posted_on=iso_date(r.get("pub_date")))
        for r in (data or []) if isinstance(r, dict)]


def parse_himalayas(data) -> list:
    out = []
    for r in (data or {}).get("jobs", []):
        countries = r.get("locationRestrictions") or []
        if countries and not any(c in ("United Kingdom", "UK") for c in countries):
            continue  # restricted to countries that don't include the UK
        low, high, cur = r.get("minSalary"), r.get("maxSalary"), r.get("currency") or ""
        salary = money_range(low, high).replace("£", {"USD": "$", "EUR": "€", "GBP": "£"}.get(cur, cur + " "))
        out.append(Listing(
            source="himalayas", title=unescape(r.get("title") or ""), company=unescape(r.get("companyName") or ""),
            url=r.get("guid") or r.get("applicationLink") or "", remote=True,
            location="Remote (UK)" if countries else "Remote (worldwide)", salary=salary,
            description=clean_text(r.get("excerpt") or r.get("description") or "", 1500),
            posted_on=iso_date(r.get("pubDate")),
            work_type="contract" if "contract" in str(r.get("employmentType") or "").lower() else ""))
    return out


def parse_jobicy(data) -> list:
    return [Listing(
        source="jobicy", title=unescape(r.get("jobTitle") or ""), company=unescape(r.get("companyName") or ""),
        url=r.get("url") or "", location=_remote_location(r.get("jobGeo")), remote=True,
        description=clean_text(r.get("jobExcerpt") or r.get("jobDescription") or "", 1500),
        posted_on=iso_date(r.get("pubDate")),
        work_type="contract" if "contract" in str(r.get("jobType") or "").lower() else "")
        for r in (data or {}).get("jobs", [])]


def fetch_remoteok(ctx):
    return parse_remoteok(http.get_json("https://remoteok.com/api", robots=False))


def fetch_remotive(ctx):
    return parse_remotive(http.get_json("https://remotive.com/api/remote-jobs", robots=False))


def fetch_workingnomads(ctx):
    return parse_workingnomads(http.get_json("https://www.workingnomads.com/api/exposed_jobs/", robots=False))


def fetch_himalayas(ctx):
    return parse_himalayas(http.get_json("https://himalayas.app/jobs/api", {"limit": 100}, robots=False))


def fetch_jobicy(ctx):
    return parse_jobicy(http.get_json("https://jobicy.com/api/v2/remote-jobs", {"count": 100, "geo": "uk"}, robots=False))


# --- RSS feeds -------------------------------------------------------------------------------

def rss_items(xml: str) -> list:
    """[{tag: text}] for each <item>. Regex-based so one malformed entity doesn't lose the whole feed."""
    items = []
    for block in re.findall(r"<item(?:\s[^>]*)?>(.*?)</item>", xml or "", re.S):
        fields = {}
        for tag, body in re.findall(r"<([A-Za-z][\w:.-]*)(?:\s[^>]*)?>(.*?)</\1>", block, re.S):
            body = re.sub(r"^\s*<!\[CDATA\[(.*)\]\]>\s*$", r"\1", body, flags=re.S)
            fields.setdefault(tag.lower(), unescape(body.strip()))
        items.append(fields)
    return items


def parse_itjobboard(xml) -> list:
    out = []
    for it in rss_items(xml):
        desc = clean_text(it.get("description", ""), 2000)
        company = it.get("companyname", "")
        if company and desc.startswith(company):
            desc = desc[len(company):].strip()
        out.append(Listing(source="itjobboard", title=it.get("title", ""), url=it.get("link", ""),
                           company=company, location=it.get("location", ""), description=desc,
                           posted_on=iso_date(it.get("pubdate"))))
    return out


def parse_wwr(xml) -> list:
    out = []
    for it in rss_items(xml):
        company, _, title = it.get("title", "").partition(": ")
        if not title:
            company, title = "", company
        out.append(Listing(source="wwr", title=title, company=company, url=it.get("link", ""), remote=True,
                           location=_remote_location(it.get("region")), posted_on=iso_date(it.get("pubdate")),
                           description=clean_text(it.get("description", ""), 1500)))
    return out


def parse_python_org(xml) -> list:
    out = []
    for it in rss_items(xml):
        title, _, company = it.get("title", "").rpartition(", ")
        desc = clean_text(it.get("description", ""), 2000)
        location, _, rest = desc.partition("\n")  # the description starts with the location line
        if len(location) > 80:
            location, rest = "", desc
        out.append(Listing(source="python_org", title=title or company, company=company if title else "",
                           url=it.get("link", ""), location=location.strip(), description=rest.strip()))
    return out


def parse_madgex(xml, source) -> list:
    """Madgex boards: title 'Company: Job title'; description '{salary}: {company}: {summary}' + a last line
    holding the location."""
    out = []
    for it in rss_items(xml):
        company, _, title = it.get("title", "").partition(": ")
        if not title:
            company, title = "", company
        desc = clean_text(it.get("description", ""), 2000)
        body, _, last = desc.rpartition("\n")
        location = last.strip() if body and len(last) <= 80 else ""  # the location is the last line
        desc = re.sub(r"\s+", " ", body if location else desc).strip()
        salary, summary = "", desc
        if company and f": {company}:" in desc:
            salary, _, summary = desc.partition(f": {company}:")
        elif ": " in desc[:80]:
            salary, _, summary = desc.partition(": ")
        summary = summary.strip()
        out.append(Listing(source=source, title=title, company=company, url=it.get("link", "").split("?")[0],
                           salary=salary.strip(), location=location, description=summary,
                           posted_on=iso_date(it.get("pubdate"))))
    return out


def feed(url, parser):
    return lambda ctx: parser(http.get(url, accept="application/rss+xml, application/xml, text/xml"))


# --- The list ------------------------------------------------------------------------------

SOURCES = [
    Source("reed", "Reed", "API", "https://www.reed.co.uk", fetch_reed, needs=("reed_key",), every_hours=2, uk_only=True,
           note="Searches your terms around the places in your area (or the whole UK if none are set)."),
    Source("adzuna", "Adzuna", "API", "https://www.adzuna.co.uk", fetch_adzuna, it_only=True, uk_only=True,
           needs=("adzuna_id", "adzuna_key"), every_hours=2,
           note="IT category: around the places in your area, plus UK-wide remote and the newest UK IT jobs."),
    Source("cyber_jobsite", "Cyber Security Jobsite", "Feed", "https://www.cybersecurityjobsite.com",
           feed("https://www.cybersecurityjobsite.com/jobsrss/", lambda x: parse_madgex(x, "cyber_jobsite")),
           it_only=True, uk_only=True),
    Source("cleared_jobs", "Security Cleared Jobs", "Feed", "https://www.securityclearedjobs.com",
           feed("https://www.securityclearedjobs.com/jobsrss/", lambda x: parse_madgex(x, "cleared_jobs")), uk_only=True),
    Source("itjobboard", "IT Job Board", "Feed", "https://www.itjobboard.co.uk",
           feed("https://www.itjobboard.co.uk/rss/", parse_itjobboard), it_only=True, uk_only=True),
    Source("hn", "Hacker News: Who is hiring?", "API", "https://news.ycombinator.com", fetch_hn,
           every_hours=12, note="This month's thread; only UK and remote-friendly posts are kept."),
    Source("remoteok", "Remote OK", "API", "https://remoteok.com", fetch_remoteok, every_hours=6,
           note="Their terms ask for a link back: each listing links to its Remote OK page."),
    Source("remotive", "Remotive", "API", "https://remotive.com", fetch_remotive, every_hours=6,
           note="Asks for light use, so it's fetched at most every 6 hours."),
    Source("workingnomads", "Working Nomads", "API", "https://www.workingnomads.com", fetch_workingnomads,
           every_hours=6),
    Source("himalayas", "Himalayas", "API", "https://himalayas.app", fetch_himalayas, every_hours=6),
    Source("jobicy", "Jobicy", "API", "https://jobicy.com", fetch_jobicy, every_hours=6),
    Source("wwr", "We Work Remotely", "Feed", "https://weworkremotely.com",
           feed("https://weworkremotely.com/categories/remote-programming-jobs.rss", parse_wwr),
           it_only=True, every_hours=3),
    Source("python_org", "Python.org Jobs", "Feed", "https://www.python.org/jobs/",
           feed("https://www.python.org/jobs/feed/rss/", parse_python_org), it_only=True, every_hours=6),
    Source("csj_alerts", "Civil Service Jobs (email alerts)", "Email alerts", "https://www.civilservicejobs.service.gov.uk",
           None, every_hours=0, uk_only=True,
           note="Civil Service Jobs blocks automated searches, so this reads its job-alert emails instead. "
                "Covers HMRC, DWP and every other department."),
]
BY_KEY = {s.key: s for s in SOURCES}
