"""Tests for job search (offline: saved responses in tests/fixtures/search, network calls mocked).

The remote-API and RSS fixtures are real responses saved on 12 Nov 2026. Reed, Adzuna, Hacker News
and the Civil Service Jobs alert are built by hand from the documented formats (no key / no sample email).
"""
import os
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app, db, importer, search  # noqa: E402
from tracker.search import alerts, http, sources  # noqa: E402
from tracker.search.listing import Home, Listing, area, fingerprint, is_it_role, work_details  # noqa: E402

FIX = Path(__file__).with_name("fixtures") / "search"


def fixture(name):
    text = (FIX / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


class AreaTest(unittest.TestCase):
    HOME = Home.parse("Sheffield, Leeds", "Rotherham, South Yorkshire, DN, LS1")

    def test_near_you(self):
        for loc in ("Sheffield", "Rotherham", "Doncaster DN1 3BU", "South Yorkshire", "Meadowhall, Sheffield",
                    "Leeds", "LS1", "Leeds LS1 5DR", "Barnsley, South Yorkshire"):
            self.assertEqual(area(loc, home=self.HOME), "near", loc)
        for loc in ("Bradford", "Leeds LS11 5DR".replace("Leeds ", ""), "London"):
            self.assertNotEqual(area(loc, home=self.HOME), "near", loc)  # LS11 isn't LS1
        self.assertEqual(area("Bristol", near=True), "near")  # the source searched around your area
        self.assertEqual(area("Sheffield"), "uk")  # no area set: just somewhere in the UK

    def test_parse_home(self):
        h = Home.parse("Bristol, Bath ;  bs\nBA1, Weston-super-Mare")
        self.assertEqual(h.places, ("bristol", "bath", "weston-super-mare"))
        self.assertEqual(h.postcodes, (("BS", None), ("BA", 1)))
        self.assertFalse(Home.parse(" , "))

    def test_local_beats_remote(self):
        self.assertEqual(area("Sheffield (hybrid) or remote", home=self.HOME), "near")
        self.assertEqual(area("Leeds or Remote", home=self.HOME), "near")

    def test_remote(self):
        for loc in ("Remote", "Remote (UK)", "Remote (Worldwide)", "Remote (France, Germany, Netherlands, Spain, UK)",
                    "Anywhere in the World", "Remote - EMEA", "Homeworking"):
            self.assertEqual(area(loc), "remote", loc)
        self.assertEqual(area("", remote=True), "remote")

    def test_not_open_to_uk(self):
        for loc in ("Remote (USA only)", "Remote (United States only (approved states))", "Remote (Menlo Park)",
                    "Remote (Germany)", "New York, NY", "Birmingham, AL", "Cambridge, MA", "Denver, US",
                    "Dublin, Ireland", "Berlin"):
            self.assertEqual(area(loc, remote=loc.startswith("Remote")), "abroad", loc)

    def test_rest_of_uk(self):
        for loc in ("London", "Birmingham", "Belfast, Northern Ireland", "Corsham, Wiltshire", "United Kingdom, Uxbridge"):
            self.assertEqual(area(loc), "uk", loc)
        # A UK-only source's unfamiliar town is still in the UK; from a worldwide source it isn't assumed.
        self.assertEqual(area("Little Snoring", assume_uk=True), "uk")
        self.assertEqual(area("Little Snoring"), "abroad")
        self.assertEqual(area("Adelaide, AU", assume_uk=True), "abroad")
        self.assertEqual(area("Lugano", assume_uk=True), "abroad")
        self.assertEqual(area(""), "unknown")

    def test_aws_s3_is_not_a_postcode(self):
        self.assertNotEqual(area("Experience with AWS S3", home=Home.parse("S")), "near")


class WorkTypeTest(unittest.TestCase):
    def test_day_rate_and_ir35(self):
        d = work_details("Copilot AI Engineer", "", "Hybrid - Regional Offices £480 Inside IR35 November start Contract - 2 Months")
        self.assertEqual(d, {"work_type": "contract", "day_rate": "£480 per day", "ir35": "inside"})
        d = work_details("DevOps Engineer", "£550 - £600 per day", "Outside IR35, 6 months")
        self.assertEqual(d, {"work_type": "contract", "day_rate": "£550 – £600 per day", "ir35": "outside"})

    def test_permanent(self):
        self.assertEqual(work_details("Software Engineer", "£50,000 per year", "Permanent, full time")["work_type"], "permanent")
        self.assertEqual(work_details("Developer (Permanent)", "", "We also hire contractors")["work_type"], "permanent")

    def test_source_hint_and_unknown(self):
        self.assertEqual(work_details("Engineer", "", "", hint="contract")["work_type"], "contract")
        self.assertEqual(work_details("Data Engineer", "£45,000", "Join our team")["work_type"], "")

    def test_salary_is_not_a_day_rate(self):
        self.assertEqual(work_details("Developer", "£45,000 per year", "")["day_rate"], "")
        self.assertEqual(work_details("Contract Developer", "£45k", "6 month contract")["day_rate"], "")
        self.assertEqual(work_details("Contract Developer", "£600 per week", "")["day_rate"], "")
        self.assertEqual(work_details("Contract Developer", "£400-£450", "Outside IR35")["day_rate"], "£400 – £450 per day")


class ITRoleTest(unittest.TestCase):
    def test_it_titles(self):
        for t in ("Senior Python Developer", "DevOps Engineer", "IT Support Technician", "Data Engineer",
                  "Cyber Security Analyst", "2nd Line Support Engineer", "Senior Delivery Manager",
                  "Infrastructure Engineer", "Tier III Service Desk Engineer", "Azure Cloud Architect"):
            self.assertTrue(is_it_role(t), t)

    def test_not_it(self):
        for t in ("Inside Sales Contractor", "Civil Engineer", "Sales Engineer", "Youth Worker", "Project Support Officer",
                  "SMB Account Executive (Growth)", "Care Assistant", "Mechanical Engineer"):
            self.assertFalse(is_it_role(t), t)


class FingerprintTest(unittest.TestCase):
    def test_same_job_different_sites(self):
        a = fingerprint("Senior Software Engineer (Hybrid)", "Acme Ltd", "near")
        b = fingerprint("Senior Software Engineer - Hybrid", "ACME Limited", "near")
        self.assertEqual(a, b)

    def test_different_jobs(self):
        self.assertNotEqual(fingerprint("Software Engineer", "Acme", "near"), fingerprint("Data Engineer", "Acme", "near"))
        self.assertNotEqual(fingerprint("Software Engineer", "Acme", "near"), fingerprint("Software Engineer", "Acme", "uk"))


class ParserTest(unittest.TestCase):
    def assertListings(self, items, source):
        self.assertTrue(items, f"{source}: nothing parsed")
        for it in items:
            self.assertEqual(it.source, source)
            self.assertTrue(it.title and it.url.startswith("http"), it)

    def test_remote_apis(self):
        r = sources.parse_remotive(fixture("remotive.json"))
        self.assertListings(r, "remotive")
        self.assertEqual(r[1].title, "Tier III Service Desk Engineer")
        self.assertEqual(r[1].location, "Remote (Worldwide)")
        self.assertEqual(r[1].posted_on, "2026-11-07")
        self.assertListings(sources.parse_jobicy(fixture("jobicy.json")), "jobicy")
        self.assertListings(sources.parse_workingnomads(fixture("workingnomads.json")), "workingnomads")
        ok = sources.parse_remoteok(fixture("remoteok.json"))
        self.assertListings(ok, "remoteok")
        self.assertEqual(len(ok), 3)  # the legal notice is skipped
        h = sources.parse_himalayas(fixture("himalayas.json"))
        for it in h:  # jobs restricted to countries without the UK are skipped
            self.assertIn(it.location, ("Remote (UK)", "Remote (worldwide)"))

    def test_itjobboard(self):
        items = sources.parse_itjobboard(fixture("itjobboard.xml"))
        self.assertListings(items, "itjobboard")
        first = items[0]
        self.assertEqual((first.title, first.company), ("Copilot AI Engineer", "Square One Resources"))
        self.assertFalse(first.description.startswith("Square One"))
        self.assertEqual(work_details(first.title, first.salary, first.description)["ir35"], "inside")

    def test_madgex(self):
        items = sources.parse_madgex(fixture("cleared_jobs.xml"), "cleared_jobs")
        self.assertListings(items, "cleared_jobs")
        first = items[0]
        self.assertEqual(first.company, "Kaze Digital & Data Limited")
        self.assertEqual(first.title, "Data Scientists x5")
        self.assertEqual(first.salary, "Up to £65,000 per annum + benefits")
        self.assertEqual(first.location, "Corsham, Wiltshire")
        self.assertTrue(first.description.startswith("We are looking for 5x"))
        self.assertNotIn("?", first.url)  # tracking parameters removed
        cyber = sources.parse_madgex(fixture("cyber_jobsite.xml"), "cyber_jobsite")
        self.assertListings(cyber, "cyber_jobsite")
        self.assertEqual([c.location for c in cyber[:2]], ["United Kingdom, Uxbridge", "United Kingdom, Cardiff"])

    def test_wwr_and_python_org(self):
        w = sources.parse_wwr(fixture("wwr.xml"))
        self.assertListings(w, "wwr")
        self.assertEqual(w[0].company, "BDF EXPERTS")
        p = sources.parse_python_org(fixture("python_org.xml"))
        self.assertListings(p, "python_org")
        self.assertEqual((p[0].title, p[0].company, p[0].location), ("Senior Python Developer", "Eliassen Group", "Denver, US"))

    def test_reed(self):
        data = {"results": [
            {"jobId": 1, "employerName": "Acme", "jobTitle": "Python Developer", "locationName": "Sheffield",
             "minimumSalary": 45000.0, "maximumSalary": 55000.0, "date": "10/11/2026",
             "jobDescription": "Build things in Python &amp; Django", "jobUrl": "https://www.reed.co.uk/jobs/python-developer/1"},
            {"jobId": 2, "employerName": "Agency", "jobTitle": "DevOps Contractor", "locationName": "Leeds",
             "minimumSalary": 500.0, "maximumSalary": 550.0, "date": "11/11/2026", "jobDescription": "Outside IR35",
             "jobUrl": "https://www.reed.co.uk/jobs/devops/2"}]}
        a, b = sources.parse_reed(data)
        self.assertEqual((a.salary, a.posted_on, a.description), ("£45,000 – £55,000 per year", "2026-11-10",
                                                                   "Build things in Python & Django"))
        self.assertEqual(b.salary, "£500 – £550 per day")
        self.assertEqual(work_details(b.title, b.salary, b.description)["day_rate"], "£500 – £550 per day")

    def test_adzuna(self):
        data = {"results": [{
            "title": "<strong>Data</strong> Engineer", "redirect_url": "https://www.adzuna.co.uk/jobs/land/ad/1",
            "company": {"display_name": "Globex"}, "created": "2026-11-09T10:00:00Z", "contract_type": "contract",
            "location": {"display_name": "Sheffield, South Yorkshire", "area": ["UK", "Yorkshire And The Humber", "South Yorkshire", "Sheffield"]},
            "salary_min": 60000, "salary_max": 60000, "salary_is_predicted": "1", "description": "Pipelines…"}]}
        (a,) = sources.parse_adzuna(data)
        self.assertEqual(a.title, "Data Engineer")
        self.assertEqual(a.salary, "")  # Adzuna's estimated salaries are left out
        self.assertEqual(a.work_type, "contract")
        self.assertEqual(area(a.location), "uk")
        self.assertEqual(area(a.location, home=Home.parse("Sheffield")), "near")
        self.assertTrue(sources.parse_adzuna(data, near=True)[0].near)

    def test_hn(self):
        found = {"hits": [{"objectID": "9", "title": "Ask HN: Who wants to be hired? (November 2026)"},
                          {"objectID": "8", "title": "Ask HN: Who is hiring? (November 2026)"}]}
        self.assertEqual(sources.latest_hiring_thread(found), "8")
        thread = {"children": [
            {"id": 1, "author": "a", "created_at": "2026-11-02T16:00:00Z",
             "text": "<p>Acme | Senior Backend Engineer | Leeds, UK or REMOTE (UK) | Full-time</p><p>We build things.</p>"},
            {"id": 2, "author": "b", "text": "<p>Initech | Engineer | San Francisco | Onsite</p>"},
            {"id": 3, "author": None, "text": "[flagged]"}]}
        a, b = sources.parse_hn_thread(thread)
        self.assertEqual((a.company, a.title), ("Acme", "Senior Backend Engineer"))
        self.assertEqual(area(a.location, a.remote, home=Home.parse("Leeds")), "near")
        self.assertEqual(area(a.location, a.remote), "remote")
        self.assertEqual(a.url, "https://news.ycombinator.com/item?id=1")
        self.assertEqual(area(b.location, b.remote), "unknown")  # no UK place → not shown near you

    def test_rss_survives_odd_markup(self):
        xml = "<rss><channel><item><title>A &amp; B</title><link>https://x.example/1</link></item>" \
              "<item><title><![CDATA[C < D]]></title><link>https://x.example/2</link></item></channel></rss>"
        self.assertEqual([i["title"] for i in sources.rss_items(xml)], ["A & B", "C < D"])


def alert_email(html):
    msg = EmailMessage()
    msg["From"] = "Civil Service Jobs <noreply@civilservicejobs.service.gov.uk>"
    msg["To"] = "me@example.com"
    msg["Subject"] = "Civil Service Jobs: new jobs matching your search"
    msg["Date"] = "Wed, 11 Nov 2026 08:00:00 +0000"
    msg["Message-ID"] = "<alert-1@example>"
    msg.set_content("See the HTML version.")
    msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


ALERT_HTML = """<html><body><p>Here are new jobs matching your saved search.</p>
<table>
<tr><td><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?SID=abc&amp;jcode=1934567">Senior Software Developer</a><br>
HM Revenue and Customs<br>Location: Leeds, Sheffield<br>Salary: £52,000 - £60,000<br>Closing date: 30 November 2026</td></tr>
<tr><td><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?SID=def&amp;jcode=1934999">Policy Advisor</a><br>
Department for Education<br>Location: Sheffield<br>Salary: £38,000</td></tr>
</table>
<p><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?unsubscribe=1">Unsubscribe</a></p></body></html>"""


class AlertTest(unittest.TestCase):
    def test_parse_alert(self):
        items = alerts.parse_alert(alert_email(ALERT_HTML), "2026-11-11 08:00:00")
        self.assertEqual(len(items), 2)
        a = items[0]
        self.assertEqual(a.title, "Senior Software Developer")
        self.assertEqual(a.company, "HM Revenue and Customs")
        self.assertEqual(a.location, "Leeds, Sheffield")
        self.assertEqual(a.salary, "£52,000 - £60,000")
        self.assertEqual(a.url, "https://www.civilservicejobs.service.gov.uk/csr/jobs.cgi?jcode=1934567")
        self.assertEqual(a.posted_on, "2026-11-11")
        self.assertEqual(area(a.location, home=Home.parse("Sheffield")), "near")

    def test_details_before_link_layout(self):
        html = """<html><body><p>Your job alert</p>
<div>Department for Work and Pensions</div><div>Location: Leeds</div><div>Salary: £45,000</div>
<div><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?jcode=2000001">Lead Developer</a></div>
<div>Ministry of Justice</div><div>Location: Sheffield</div>
<div><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?jcode=2000002">Data Architect</a></div>
</body></html>"""
        a, b = alerts.parse_alert(alert_email(html))
        self.assertEqual((a.title, a.location, a.salary), ("Lead Developer", "Leeds", "£45,000"))
        self.assertEqual((b.title, b.location, b.company), ("Data Architect", "Sheffield", "Ministry of Justice"))

    def test_non_job_links_ignored(self):
        html = '<p><a href="https://www.civilservicejobs.service.gov.uk/csr/index.cgi?unsubscribe=1">Unsubscribe</a></p>'
        self.assertEqual(alerts.parse_alert(alert_email(html)), [])


class HttpTest(unittest.TestCase):
    def setUp(self):
        http.reset()

    def test_refusal_raises_blocked(self):
        err = HTTPError("https://x.example/feed", 403, "Forbidden", {}, io.BytesIO(b""))
        with mock.patch.object(http, "urlopen", side_effect=err), mock.patch.object(http, "_robots_for", return_value=None):
            with self.assertRaises(http.Blocked):
                http.get("https://x.example/feed")

    def test_robots_disallow(self):
        from urllib import robotparser
        rp = robotparser.RobotFileParser()
        rp.parse(["User-agent: *", "Disallow: /jobs"])
        with mock.patch.object(http, "_robots_for", return_value=rp), mock.patch.object(http, "urlopen") as op:
            with self.assertRaises(http.Blocked):
                http.get("https://x.example/jobs/1")
            op.assert_not_called()

    def test_honest_user_agent(self):
        seen = {}

        class Resp(io.BytesIO):
            headers = type("H", (), {"get_content_charset": lambda self: "utf-8"})()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout):
            seen["ua"] = req.get_header("User-agent")
            return Resp(b"{}")
        with mock.patch.object(http, "urlopen", side_effect=fake):
            http.get_json("https://api.example/x", robots=False)
        self.assertTrue(seen["ua"].startswith("JobTracker/"))


def fake_source(key, listings, **kw):
    return sources.Source(key, key.title(), "API", "https://example.com", lambda ctx: listings, **kw)


class StoreAndPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = create_app(self.tmp / "data", seed_if_new=False)
        self.client = self.app.test_client()
        self.conn = db.connect(self.app.config["DB_PATH"])
        self.listings = [
            Listing("reed", "Senior Python Developer", "https://reed.example/1", company="Acme Ltd", location="Sheffield",
                    salary="£50,000 – £60,000 per year", description="Permanent role", posted_on="2026-11-10"),
            Listing("adzuna", "Senior Python Developer (Hybrid)", "https://adzuna.example/9", company="ACME Limited",
                    location="Sheffield, South Yorkshire", description="A longer description of the role.",
                    posted_on="2026-11-09"),
            Listing("reed", "Cloud Engineer", "https://reed.example/2", company="Globex", location="Leeds",
                    salary="£500 per day", description="Outside IR35"),
            Listing("reed", "Civil Engineer", "https://reed.example/3", company="Builders", location="Sheffield"),
            Listing("remoteok", "Backend Engineer", "https://remoteok.example/4", company="Far", location="Remote (USA only)",
                    remote=True),
            Listing("remoteok", "Platform Engineer", "https://remoteok.example/5", company="Near", location="Remote (UK)",
                    remote=True),
        ]
        fakes = [fake_source("reed", self.listings[:4]), fake_source("adzuna", [], it_only=True),
                 fake_source("remoteok", self.listings[4:])]
        search.save_area(self.conn, "Sheffield, Leeds", "", 20)
        self.conn.commit()
        self.patches = [mock.patch.object(search, "SOURCES", fakes),
                        mock.patch.object(search, "BY_KEY", {s.key: s for s in fakes})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.conn.close()
        shutil.rmtree(self.tmp)

    def rows(self, **kw):
        return {r["title"]: r for r in search.results(self.conn, days=0, **kw)}

    def test_store_merges_filters_and_classifies(self):
        counts = search.store(self.conn, self.listings)
        self.assertEqual(counts, {"added": 3, "seen": 1})
        rows = self.rows(where="uk")
        self.assertEqual(set(rows), {"Senior Python Developer", "Cloud Engineer", "Platform Engineer"})
        py = rows["Senior Python Developer"]
        self.assertEqual(set(py["links"]), {"reed", "adzuna"})
        self.assertEqual(py["posted_on"], "2026-11-09")  # earliest date wins
        self.assertEqual(py["work_type"], "permanent")
        cloud = rows["Cloud Engineer"]
        self.assertEqual((cloud["area"], cloud["work_type"], cloud["day_rate"], cloud["ir35"]),
                         ("near", "contract", "£500 per day", "outside"))
        # Near you comes first
        order = [r["title"] for r in search.results(self.conn, where="uk", days=0)]
        self.assertEqual(order[-1], "Platform Engineer")
        self.assertEqual(set(self.rows(where="near")), {"Senior Python Developer", "Cloud Engineer"})
        self.assertEqual(set(self.rows(work="contract")), {"Cloud Engineer"})
        self.assertEqual(set(self.rows(q="python")), {"Senior Python Developer"})

    def test_changing_your_area_sorts_listings_again(self):
        search.store(self.conn, self.listings)
        self.conn.commit()
        r = self.client.post("/search/sources/area", data={"places": "Bristol", "nearby": "LS", "radius": "15"})
        self.assertEqual(r.status_code, 302)
        page = self.client.get("/search/sources").get_data(as_text=True)
        self.assertIn('value="Bristol"', page)
        self.assertIn('value="15"', page)
        self.assertEqual(search.context(self.conn).places, ("Bristol",))
        rows = self.rows(where="uk")
        self.assertEqual(rows["Senior Python Developer"]["area"], "uk")  # Sheffield is no longer near you
        self.assertEqual(rows["Platform Engineer"]["area"], "remote")
        self.assertEqual(set(self.rows(where="near")), set())

    def test_dismissed_stays_dismissed(self):
        search.store(self.conn, self.listings)
        rid = self.rows()["Cloud Engineer"]["id"]
        search.dismiss(self.conn, rid)
        search.store(self.conn, self.listings)  # seen again on the next refresh
        self.assertNotIn("Cloud Engineer", self.rows())
        self.assertIn("Cloud Engineer", self.rows(show="dismissed"))

    def test_refresh_page_track_and_dismiss(self):
        c = self.client
        page = c.get("/search/").get_data(as_text=True)
        self.assertIn("No listings yet", page)
        r = c.post("/search/refresh", data={"next": "/search/?where=uk"})
        self.assertEqual(r.headers["Location"], "/search/?where=uk")
        page = c.get("/search/?where=uk").get_data(as_text=True)
        self.assertIn("Senior Python Developer", page)
        self.assertIn("Cloud Engineer", page)
        self.assertIn("outside IR35", page)
        self.assertNotIn("Civil Engineer", page)
        self.assertNotIn("Backend Engineer", page)  # US-only remote job
        self.assertIn('class="tag new"', page)

        rid = int(re.search(r'/search/(\d+)/track"', page).group(1))
        with mock.patch.object(importer, "import_from_url", side_effect=importer.ImportFailed("offline")):
            r = c.post(f"/search/{rid}/track")
        app_id = int(re.search(r"/applications/(\d+)", r.headers["Location"]).group(1))
        detail = c.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("Found in job search via", detail)
        self.assertIn("Saved", detail)
        tracked = c.get("/search/?show=tracked&where=uk").get_data(as_text=True)
        self.assertIn(f"/applications/{app_id}", tracked)

        # Tracking again reuses the same application
        with mock.patch.object(importer, "import_from_url", side_effect=importer.ImportFailed("offline")):
            r = c.post(f"/search/{rid}/track")
        self.assertIn(f"/applications/{app_id}", r.headers["Location"])

        other = int(re.findall(r'/search/(\d+)/dismiss"', c.get("/search/?where=uk").get_data(as_text=True))[0])
        c.post(f"/search/{other}/dismiss", data={"next": "/search/?where=uk"})
        self.assertIn(f"/search/{other}/dismiss", c.get("/search/?show=dismissed&where=uk").get_data(as_text=True))

    def test_unsafe_next_is_ignored(self):
        r = self.client.post("/search/refresh", data={"next": "https://evil.example/"})
        self.assertEqual(r.headers["Location"], "/search/")

    def test_blocked_source_pauses_and_others_continue(self):
        def blocked(ctx):
            raise http.Blocked("x.example refused the request (403).")
        fakes = [fake_source("reed", self.listings[:1]), sources.Source("bad", "Bad", "Feed", "https://x", blocked)]
        with mock.patch.object(search, "SOURCES", fakes), mock.patch.object(search, "BY_KEY", {s.key: s for s in fakes}):
            result = search.refresh(self.conn)
            self.assertEqual(result["added"], 1)
            self.assertIn("bad", result["errors"])
            row = self.conn.execute("SELECT * FROM search_sources WHERE key = 'bad'").fetchone()
            self.assertTrue(row["blocked_until"])
            # Not retried on the next refresh, and the fresh source isn't refetched either
            self.assertEqual(search.refresh(self.conn)["fetched"], [])
            self.assertEqual(search.refresh(self.conn, force=True)["fetched"], ["reed"])

    def test_sources_page(self):
        with mock.patch.object(search, "SOURCES", sources.SOURCES), mock.patch.object(search, "BY_KEY", sources.BY_KEY):
            page = self.client.get("/search/sources").get_data(as_text=True)
            self.assertIn("Civil Service Jobs (email alerts)", page)
            self.assertIn("Needs a key", page)
            r = self.client.post("/search/sources/remoteok/toggle", data={"enabled": "0"})
            self.assertEqual(r.status_code, 302)
            self.assertIn("Turn on", self.client.get("/search/sources").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
