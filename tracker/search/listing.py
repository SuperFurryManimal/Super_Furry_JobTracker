"""A job listing from any source, and the rules that classify it.

Pure functions (no network, no database) so they're easy to test:
- area():       near you (your chosen area) / remote / elsewhere in the UK
- work_type():  permanent or contract, plus day rate and IR35 status for contracts
- is_it_role(): keeps general job boards to IT roles
- fingerprint(): spots the same job listed on several sites
"""
import hashlib
import re
from dataclasses import dataclass, field
from html import unescape


@dataclass
class Listing:
    source: str               # source key, e.g. 'reed'
    title: str
    url: str
    company: str = ""
    location: str = ""
    salary: str = ""
    description: str = ""     # plain text
    posted_on: str = ""       # 'YYYY-MM-DD'
    work_type: str = ""       # set by the source when it knows; otherwise worked out from the text
    remote: bool = False      # the source says it's remote
    near: bool = False        # found by searching around your area (Reed, Adzuna)


# --- Area ----------------------------------------------------------------------

AREAS = {
    "near": "Near you",
    "remote": "Remote (UK)",
    "uk": "Elsewhere in the UK",
    "unknown": "Location not given",
}
# Display and sort order: near you first, then remote, rest of the UK.
AREA_ORDER = ("near", "remote", "uk", "unknown")

# A UK postcode area/district typed in the settings: "S", "LS", "S1", "DN12".
POSTCODE_TOKEN = re.compile(r"^([A-Z]{1,2})(\d{1,2})?$")
# A full postcode ("S1 2HE"), or a location that is just a district ("LS1"): a bare "S3" inside other text
# is more likely to be AWS S3 than Sheffield.
POSTCODE = re.compile(r"\b([A-Z]{1,2})(\d{1,2})[A-Z]?\s*\d[A-Z]{2}\b")
DISTRICT_ONLY = re.compile(r"^\s*([A-Z]{1,2})(\d{1,2})[A-Z]?\s*$")


@dataclass(frozen=True)
class Home:
    """Where "near you" is: place names (towns, cities, counties) and postcode areas or districts."""
    places: tuple = ()
    postcodes: tuple = ()  # (area, district or None): ("S", None) is every S postcode, ("LS", 1) just LS1

    @classmethod
    def parse(cls, *texts) -> "Home":
        places, postcodes = [], []
        for text in texts:
            for part in re.split(r"[,;\n]+", text or ""):
                part = " ".join(part.split())
                if not part:
                    continue
                m = POSTCODE_TOKEN.match(part.upper())
                if m:
                    postcodes.append((m.group(1), int(m.group(2)) if m.group(2) else None))
                else:
                    places.append(part.lower())
        return cls(tuple(dict.fromkeys(places)), tuple(dict.fromkeys(postcodes)))

    def __bool__(self):
        return bool(self.places or self.postcodes)

    def contains(self, location: str) -> bool:
        loc = (location or "").lower()
        if _has_place(loc, self.places):
            return True
        if self.postcodes:
            upper = (location or "").upper()
            for prefix, num in POSTCODE.findall(upper) + DISTRICT_ONLY.findall(upper):
                if any(prefix == a and (d is None or d == int(num)) for a, d in self.postcodes):
                    return True
        return False


UK_WORDS = re.compile(r"\b(uk|united kingdom|great britain|england|scotland|wales|northern ireland|britain|gb|"
                      r"london|manchester|birmingham|sheffield|leeds|bradford|wakefield|huddersfield|halifax|rotherham|"
                      r"doncaster|barnsley|harrogate|bristol|edinburgh|glasgow|cardiff|belfast|newcastle|"
                      r"liverpool|nottingham|leicester|(?<!new )york|hull|cambridge|oxford|reading|milton keynes|"
                      r"brighton|southampton|coventry|derby|chesterfield|lincoln|stoke|preston|lancaster|"
                      r"scarborough|middlesbrough|sunderland|durham|exeter|plymouth|norwich|"
                      r"ipswich|aberdeen|dundee|swansea|bath|gloucester|cheltenham|swindon|northampton|"
                      r"peterborough|luton|watford|guildford|basingstoke|crawley|telford|wolverhampton|"
                      r"worksop|chester|warrington|wigan|bolton|stockport|salford|blackburn|burnley|"
                      r"yorkshire|lancashire|midlands|north west|north east|south east|south west|east anglia|"
                      r"home counties|kent|surrey|essex|sussex|hampshire|berkshire|devon|cornwall|cumbria|wiltshire|dorset|"
                      r"somerset|gloucestershire|oxfordshire|buckinghamshire|hertfordshire|bedfordshire|"
                      r"cambridgeshire|norfolk|suffolk|lincolnshire|nottinghamshire|derbyshire|leicestershire|"
                      r"northamptonshire|warwickshire|worcestershire|herefordshire|shropshire|staffordshire|"
                      r"cheshire|merseyside|greater manchester|tyne and wear|northumberland|county durham|"
                      r"teesside|wirral|isle of wight|channel islands|jersey|guernsey|"
                      r"\d+ locations?)\b")
REMOTE_WORDS = re.compile(r"\b(remote|work from home|working from home|home[- ]?working|home[- ]based|wfh|"
                          r"fully distributed|anywhere)\b")
# For remote jobs: wording that means a UK resident can't take it.
NOT_FOR_UK = re.compile(r"\b(us only|usa only|us-only|united states only|must be (based|located) in the (us|usa|united states)|"
                        r"americas only|latam only|canada only|apac only|australia only|india only|"
                        r"us citizens? only|us time ?zones? only)\b")
# Places that share a name with UK towns ("Birmingham, AL", "Cambridge, MA") or are clearly abroad.
US_STATE = re.compile(r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|"
                      r"NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")
ABROAD_WORDS = re.compile(r"\b(usa|united states|u\.s\.|canada|ontario|mexico|brazil|india|bangalore|bengaluru|"
                          r"germany|berlin|munich|france|paris|spain|madrid|barcelona|netherlands|amsterdam|poland|"
                          r"portugal|lisbon|(?<!northern )ireland|dublin|australia|sydney|singapore|new zealand|"
                          r"philippines|south africa|israel|tel aviv|dubai|uae|japan|china|hong kong|switzerland|"
                          r"zurich|geneva|lugano|sweden|stockholm|norway|oslo|denmark|copenhagen|finland|helsinki|"
                          r"belgium|brussels|austria|vienna|italy|milan|rome|czechia|czech republic|prague|romania|"
                          r"bucharest|ukraine|kyiv|estonia|tallinn|latvia|lithuania|greece|athens|turkey|istanbul|"
                          r"egypt|nigeria|lagos|kenya|nairobi|argentina|buenos aires|chile|colombia|toronto|"
                          r"vancouver|montreal|san francisco|seattle|austin|boston|chicago|los angeles|new york|"
                          r"adelaide|melbourne|brisbane|auckland|wellington, nz|luxembourg|malta|cyprus)\b")
# "Adelaide, AU", "Remote, US": a trailing country code that isn't the UK's.
COUNTRY_CODE = re.compile(r",\s*(AU|US|USA|CA|DE|FR|IN|NL|ES|IE|SG|CH|IT|PL|PT|SE|DK|NO|FI|BE|AT|NZ|ZA|AE|JP|CN|HK|"
                          r"IL|BR|MX|AR|RO|UA|CZ|GR|TR)\s*$")
EXPLICIT_UK = re.compile(r"\b(uk|united kingdom|england|scotland|wales|northern ireland|great britain|gb)\b")
# Remote wording that does include the UK.
REMOTE_OK_FOR_UK = re.compile(r"\b(uk|united kingdom|europe|emea|gmt|bst|cet|worldwide|anywhere|global|"
                              r"international|eu)\b")


def _has_place(text, places):
    return any(re.search(r"(?<![a-z])" + re.escape(p) + r"(?![a-z])", text) for p in places)


def area(location: str, remote: bool = False, text: str = "", assume_uk: bool = False,
         home: Home = Home(), near: bool = False) -> str:
    """Which area a job is in. Returns 'abroad' for jobs a UK resident can't take (callers drop those).

    `assume_uk`: the source only lists UK jobs, so a place we don't recognise is still in the UK.
    `home`: your area (from the Job search settings). `near`: the source already searched around it.

    A job near you that allows remote work counts as near you: being local is the stronger signal.
    """
    loc = (location or "").lower()
    if near or home.contains(location):
        return "near"
    is_remote = remote or bool(REMOTE_WORDS.search(loc))
    if is_remote:
        if NOT_FOR_UK.search(loc) or NOT_FOR_UK.search((text or "").lower()[:3000]):
            return "abroad"
        # A remote job with no location stated, or one naming the UK/Europe/worldwide, is open to you.
        stripped = REMOTE_WORDS.sub("", loc).strip(" ,;/()-–")
        if not stripped or REMOTE_OK_FOR_UK.search(loc) or UK_WORDS.search(loc):
            return "remote"
        return "abroad"  # e.g. "Remote - USA", "Remote (Germany)"
    looks_abroad = US_STATE.search(location or "") or COUNTRY_CODE.search(location or "") or ABROAD_WORDS.search(loc)
    if UK_WORDS.search(loc) or POSTCODE.search((location or "").upper()):
        return "abroad" if looks_abroad and not EXPLICIT_UK.search(loc) else "uk"
    if not loc.strip():
        return "unknown"
    return "uk" if assume_uk and not looks_abroad else "abroad"


# --- Permanent or contract ---------------------------------------------------

CONTRACT_WORDS = re.compile(r"\b(contract(or)?|day rate|per day|p/?d\b|/day|daily rate|ir35|freelance|interim|"
                            r"fixed[- ]term|ftc|temporary|temp\b|\d+[- ]months?\b(?! notice))", re.I)
PERMANENT_WORDS = re.compile(r"\b(permanent|perm\b|full[- ]time permanent)", re.I)
DAY_RATE = re.compile(r"£\s?(\d{2,4}(?:\.\d{2})?)(?:\s?(?:-|–|to)\s?£?\s?(\d{2,4}(?:\.\d{2})?))?\s*"
                      r"(?:per day|p/?d\b|/\s?day|a day|daily)", re.I)
BARE_RATE = re.compile(r"£\s?(\d{3,4})(?![\d,.]|\s?k\b|\s?(?:per|p\.?a|a)\s?(?:year|annum|hour|hr|week|month))"
                       r"(?:\s?(?:-|–|to)\s?£?\s?(\d{3,4})(?![\d,.]|\s?k\b))?", re.I)
IR35 = re.compile(r"\b(inside|outside)\s+(?:of\s+)?ir35\b", re.I)


def work_details(title: str, salary: str, description: str, hint: str = "") -> dict:
    """{'work_type', 'day_rate', 'ir35'} from what the advert says. `hint` is the source's own label, if any."""
    text = " ".join((title or "", salary or "", (description or "")[:4000]))
    rate = DAY_RATE.search(" ".join((salary or "", title or "", (description or "")[:4000])))
    day_rate = ""
    if rate:
        low, high = rate.group(1), rate.group(2)
        day_rate = f"£{low}" + (f" – £{high}" if high and high != low else "") + " per day"
    bare = None if rate else BARE_RATE.search(" ".join((salary or "", (description or "")[:4000])))
    ir = IR35.search(text)
    ir35 = ir.group(1).lower() if ir else ""

    hint = (hint or "").lower()
    if hint in ("permanent", "contract"):
        work = hint
    elif day_rate or ir35:
        work = "contract"
    else:
        # Title and salary wording beats the description, which often mentions both.
        head = " ".join((title or "", salary or ""))
        if CONTRACT_WORDS.search(head) and not PERMANENT_WORDS.search(head):
            work = "contract"
        elif PERMANENT_WORDS.search(head):
            work = "permanent"
        else:
            perm, contract = PERMANENT_WORDS.search(text), CONTRACT_WORDS.search(text)
            work = "permanent" if perm and not contract else "contract" if contract and not perm else ""
    if work == "contract" and not day_rate and bare:
        # "£480 Inside IR35": a lone three- or four-figure sum on a contract is a day rate.
        low, high = bare.group(1), bare.group(2)
        if 100 <= int(low) <= 1500 and (not high or 100 <= int(high) <= 1500):
            day_rate = f"£{low}" + (f" – £{high}" if high and high != low else "") + " per day"
    return {"work_type": work, "day_rate": day_rate if work == "contract" else "", "ir35": ir35 if work == "contract" else ""}


# --- Is it an IT role? -----------------------------------------------------------

IT_TITLE = re.compile(
    r"\b(software|developer|develop(ment)? engineer|programmer|devops|dev ?sec ?ops|sre|site reliability|"
    r"platform engineer|cloud|aws|azure|gcp|kubernetes|infrastructure|network(s|ing)? (engineer|analyst|architect|"
    r"administrator|manager)|systems? (engineer|administrator|analyst|architect|support|manager)|sysadmin|"
    r"data (engineer|scientist|analyst|architect|platform|manager)|analytics engineer|machine learning|ml engineer|"
    r"\bai\b|artificial intelligence|cyber|security (engineer|analyst|architect|operations)|soc analyst|"
    r"penetration tester|pen tester|information security|infosec|it (support|technician|manager|engineer|"
    r"analyst|administrator|specialist|officer|lead|director|service|operations|project|consultant)|"
    r"service desk|help ?desk|desktop support|1st line|2nd line|3rd line|first line|second line|third line|"
    r"technical (support|lead|architect|analyst|consultant)|solutions? architect|enterprise architect|"
    r"(qa|test|automation) (engineer|analyst|lead)|tester|sdet|front[- ]?end|back[- ]?end|full[- ]?stack|"
    r"web (developer|designer|engineer)|mobile (developer|engineer)|ios|android|python|java\b|javascript|"
    r"typescript|react|node(\.js)?|\.net|c#|c\+\+|golang|\bgo developer|rust|ruby|php|scala|kotlin|swift|"
    r"sql|database|dba|erp|crm|dynamics|salesforce|servicenow|sap\b|sharepoint|power (bi|platform)|"
    r"bi (developer|analyst)|business intelligence|digital (product|delivery|services?|transformation)|"
    r"product (manager|owner|designer)|delivery manager|scrum master|agile|ux|ui designer|user researcher|"
    r"service designer|content designer|interaction designer|tech(nical)? lead|cto|head of (it|technology|"
    r"engineering|data|digital|cyber)|engineering manager|ict|it\b|digital data and technology|ddat|"
    r"firmware|embedded|linux|unix|windows (engineer|administrator)|vmware|citrix|m365|microsoft 365|"
    r"office 365|identity|iam\b|gis|telecoms?|computing|computer)\b", re.I)
# Titles that match the words above but aren't IT jobs.
NOT_IT_TITLE = re.compile(
    r"\b(sales (engineer|executive|manager)|civil engineer|structural engineer|mechanical engineer|"
    r"electrical engineer|maintenance engineer|field service engineer|gas engineer|plumb|hvac|building services|"
    r"site engineer|quantity surveyor|nurse|care (assistant|worker)|teacher|teaching assistant|chef|driver|"
    r"warehouse|cleaner|recruitment consultant|business development|account (manager|executive)|"
    r"social worker|support worker|youth worker|estate agent|mortgage|insurance|telesales|retail)\b", re.I)


def is_it_role(title: str) -> bool:
    title = title or ""
    return bool(IT_TITLE.search(title)) and not NOT_IT_TITLE.search(title)


# --- Dedupe -------------------------------------------------------------------------

COMPANY_NOISE = re.compile(r"\b(ltd|limited|plc|llp|llc|inc|group|uk|the|holdings|recruitment|recruiting|"
                           r"solutions|services|technology|technologies|consulting|co)\b")
TITLE_NOISE = re.compile(r"\b(remote|hybrid|on[- ]?site|urgent|new|immediate start|uk|outside ir35|inside ir35|"
                         r"contract|permanent|perm|ftc|\d+ months?)\b")


def norm(text: str, noise=None) -> str:
    t = unescape(text or "").lower()
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)
    if noise is not None:
        t = noise.sub(" ", t)
    t = re.sub(r"[^a-z0-9+#]+", " ", t)
    return " ".join(t.split())


def fingerprint(title: str, company: str, area_key: str) -> str:
    """Same job on two sites → same fingerprint. Agencies re-advertising a role get their own (different company)."""
    key = "|".join((norm(title, TITLE_NOISE), norm(company, COMPANY_NOISE), area_key))
    return hashlib.sha1(key.encode()).hexdigest()[:20]


# --- Small text helpers for sources ---------------------------------------------------

def clean_text(html_or_text: str, limit: int = 4000) -> str:
    """HTML or plain text -> plain text, collapsed and trimmed."""
    from ..importer import html_to_text, parse_html
    s = html_or_text or ""
    if "<" in s and ">" in s:
        s = html_to_text(parse_html(s))
    s = unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s).strip()
    return s[:limit]


def money_range(low, high, unit: str = "per year") -> str:
    def fmt(x):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return ""
        return f"£{x:,.0f}" if x else ""
    a, b = fmt(low), fmt(high)
    if not a and not b:
        return ""
    text = " – ".join(dict.fromkeys(x for x in (a, b) if x))
    return f"{text} {unit}".strip()
