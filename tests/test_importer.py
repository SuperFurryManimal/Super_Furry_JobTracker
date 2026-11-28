"""Tests for pulling job details from an advert page (offline: HTML is supplied directly)."""
import os
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app, importer  # noqa: E402

POSTING = {
    "@context": "https://schema.org", "@type": "JobPosting",
    "title": "Senior Data Engineer",
    "hiringOrganization": {"@type": "Organization", "name": "Acme &amp; Sons"},
    "jobLocation": [{"@type": "Place", "address": {"addressLocality": "London", "addressCountry": "GB"}},
                    {"@type": "Place", "address": {"addressLocality": "Leeds", "addressRegion": "West Yorkshire"}}],
    "baseSalary": {"@type": "MonetaryAmount", "currency": "GBP",
                   "value": {"@type": "QuantitativeValue", "minValue": 60000, "maxValue": 72500, "unitText": "YEAR"}},
    "validThrough": "2026-12-01T23:59:00Z",
    "description": "<p>Build pipelines.</p><h3>You'll need</h3><ul><li><p>Python</p></li><li>SQL</li></ul>",
}


def page_with_jsonld(data):
    return f"""<html><head><title>Ignore me</title>
    <script type="application/ld+json">{json.dumps(data)}</script></head><body><h1>Other</h1></body></html>"""


FALLBACK_PAGE = """<html><head><title>Job Application for Product Manager at Globex</title>
<meta property="og:description" content="Bristol, UK"></head>
<body><nav><p>Home · Careers · A very long navigation paragraph that should be ignored entirely</p></nav>
<div class="wrap"><h1>Product Manager</h1>
  <div class="content">
    <p>Globex is hiring a Product Manager to lead our payments roadmap and work with engineering.</p>
    <p>You will talk to customers every week and turn what you learn into clear priorities.</p>
    <ul><li>Five years of product management experience</li><li>Comfortable with data and SQL queries</li></ul>
  </div></div>
<footer><p>© Globex. All rights reserved. Privacy policy, cookie policy and terms.</p></footer></body></html>"""


class ExtractTest(unittest.TestCase):
    def test_json_ld(self):
        f = importer.extract(page_with_jsonld(POSTING))
        self.assertEqual(f["title"], "Senior Data Engineer")
        self.assertEqual(f["company"], "Acme & Sons")
        self.assertEqual(f["location"], "London; Leeds, West Yorkshire")
        self.assertEqual(f["salary"], "£60,000 – £72,500 per year")
        self.assertEqual(f["deadline"], "2026-12-01")
        self.assertEqual(f["job_description"], "Build pipelines.\n\nYou'll need\n\n- Python\n- SQL")

    def test_json_ld_in_graph_remote_and_escaped(self):
        posting = dict(POSTING, jobLocationType="TELECOMMUTE", jobLocation=None, baseSalary=None,
                       description="&lt;p&gt;Escaped&lt;/p&gt;")
        posting["@type"] = ["JobPosting"]
        f = importer.extract(page_with_jsonld({"@graph": [{"@type": "WebPage"}, posting]}))
        self.assertEqual(f["location"], "Remote")
        self.assertEqual(f["salary"], "")
        self.assertEqual(f["job_description"], "Escaped")

    def test_broken_json_ld_falls_back(self):
        html = FALLBACK_PAGE.replace("</head>", '<script type="application/ld+json">{not json</script></head>')
        self.assertEqual(importer.extract(html)["title"], "Product Manager")

    def test_fallback_page(self):
        f = importer.extract(FALLBACK_PAGE, "https://job-boards.greenhouse.io/globex/jobs/1")
        self.assertEqual(f["title"], "Product Manager")
        self.assertEqual(f["company"], "Globex")
        self.assertEqual(f["location"], "Bristol, UK")
        jd = f["job_description"]
        self.assertIn("payments roadmap", jd)
        self.assertIn("- Comfortable with data", jd)
        self.assertNotIn("navigation", jd)
        self.assertNotIn("rights reserved", jd)

    def test_linkedin_page_without_structured_data(self):
        html = """<html><head><title>Designer at Initech — London, UK | LinkedIn Jobs</title></head><body>
        <h1 class="top-card-layout__title topcard__title">Product Designer</h1>
        <a class="topcard__org-name-link">  Initech </a>
        <span class="topcard__flavor topcard__flavor--bullet"> London, England </span>
        <span class="num-applicants__caption topcard__flavor--bullet">Over 200 applicants</span>
        <section class="related"><p>Similar jobs: lots of other unrelated text here to confuse the extractor, repeated.
        Similar jobs: lots of other unrelated text here to confuse the extractor, repeated.</p>
        <p>More unrelated text that is long enough to count as a paragraph for scoring purposes, yes.</p></section>
        <div class="description__text description__text--rich"><p>Design delightful things for Initech customers,
        working closely with research and engineering teams across the product.</p>
        <p>Own the end-to-end design process from discovery to delivery and iterate quickly.</p>
        <button>Show more</button></div></body></html>"""
        f = importer.extract(html, "https://www.linkedin.com/jobs/view/1/")
        self.assertEqual((f["title"], f["company"], f["location"]), ("Product Designer", "Initech", "London, England"))
        self.assertTrue(f["job_description"].startswith("Design delightful things"))
        self.assertNotIn("Similar jobs", f["job_description"])
        self.assertNotIn("Show more", f["job_description"])

    def test_split_title(self):
        self.assertEqual(importer.split_title("Designer at Initech — London, UK | LinkedIn Jobs"), ("Designer", "Initech"))
        self.assertEqual(importer.split_title("Designer at Initech | LinkedIn"), ("Designer", "Initech"))
        self.assertEqual(importer.split_title("Initech hiring Designer in London | LinkedIn"), ("Designer", "Initech"))
        self.assertEqual(importer.split_title("Careers"), ("Careers", ""))

    def test_urls(self):
        self.assertEqual(importer.normalise_url("linkedin.com/jobs/collections/?currentJobId=123"),
                         "https://www.linkedin.com/jobs/view/123/")
        self.assertEqual(importer.guess_source("https://jobs.lever.co/x/y"), "Company website")
        self.assertEqual(importer.guess_source("https://uk.indeed.com/viewjob?jk=1"), "Indeed")
        with self.assertRaises(importer.ImportFailed):
            importer.normalise_url("ftp://example.com/x")


class ImportPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.client = create_app(self.tmp / "data", seed_if_new=False).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_prefills_form_and_warns_about_duplicates(self):
        url = "https://jobs.example.com/acme/123"
        with mock.patch.object(importer, "fetch", return_value=page_with_jsonld(POSTING)):
            page = self.client.get("/applications/new", query_string={"import_url": url}).get_data(as_text=True)
        self.assertIn('value="Senior Data Engineer"', page)
        self.assertIn("Build pipelines.", page)
        self.assertIn("Filled in job title, company", page)
        self.assertNotIn("already have this advert", page)

        self.client.post("/applications", data={"title": "Senior Data Engineer", "company": "Acme",
                                                "advert_url": url + "?utm_source=linkedin"})
        with mock.patch.object(importer, "fetch", return_value=page_with_jsonld(POSTING)):
            page = self.client.get("/applications/new", query_string={"import_url": url}).get_data(as_text=True)
        self.assertIn("already have this advert", page)

    def test_blocked_site_keeps_link(self):
        with mock.patch.object(importer, "fetch", side_effect=importer.ImportFailed("blocked the request")):
            page = self.client.get("/applications/new",
                                   query_string={"import_url": "https://www.linkedin.com/jobs/view/1/"}).get_data(as_text=True)
        self.assertIn("blocked the request", page)
        self.assertTrue(re.search(r'name="advert_url" value="https://www.linkedin.com/jobs/view/1/"', page))
        self.assertIn('value="LinkedIn"', page)


class AdvertTextTest(unittest.TestCase):
    """Salary and closing date read from the advert text when the page has no structured data."""
    TODAY = __import__("datetime").date(2026, 11, 12)

    def test_salary_from_labelled_line(self):
        text = "Location: Leeds City Centre (Hybrid)\nSalary: Up to £50,000 + benefits\n\nAbout us..."
        self.assertEqual(importer.salary_from_text(text), "Up to £50,000 + benefits")
        self.assertEqual(importer.salary_from_text("- Day rate: £550 per day (Inside IR35)"), "£550 per day (Inside IR35)")

    def test_salary_from_amount_in_prose(self):
        self.assertEqual(importer.salary_from_text("We offer £60,000 - £65,000 per annum and a bonus."),
                         "£60,000 - £65,000 per annum")
        self.assertEqual(importer.salary_from_text("Paying up to £75k depending on experience"), "up to £75k")

    def test_salary_ignores_non_pay_amounts(self):
        text = ("We paid over £400 million in compensation last year.\n- Health cash plan from £1 a month\n"
                "- Buy tech up to £1,000\n- Car Salary Sacrifice scheme\n- 6x salary death in service")
        self.assertEqual(importer.salary_from_text(text), "")

    def test_deadline(self):
        cases = {
            "Closing date: 30 November 2026": "2026-11-30",
            "Applications close on Friday 5th December.": "2026-12-05",
            "Deadline: 09/01/2027": "2027-01-09",
            "Please apply by January 12, 2027": "2027-01-12",
            "Closing date: 3 January": "2027-01-03",  # no year: the next one
            "We may close this advert early, so apply soon. Founded 12 May 1990.": "",
            "We aim to keep this advert open until the closing date.": "",
        }
        for text, expected in cases.items():
            self.assertEqual(importer.deadline_from_text(text, self.TODAY), expected, text)

    def test_fill_never_overwrites(self):
        fields = {"salary": "£70,000", "deadline": "2026-12-01",
                  "job_description": "Salary: £10\nClosing date: 1 January 2027"}
        self.assertEqual(importer.fill_from_text(dict(fields), self.TODAY), fields)

    def test_page_without_structured_data_gets_salary_and_deadline(self):
        html = """<html><head><title>Analyst at Hooli</title></head><body><div class="job-description">
        <p>Salary: £45,000 - £50,000</p><p>Closing date: 15 December 2026</p>
        <p>Hooli is hiring an analyst to work on reporting and forecasting across the business, with lots of data.</p>
        <p>You will build dashboards and present findings to leadership every month, so clear writing matters.</p>
        </div></body></html>"""
        with mock.patch.object(importer, "fetch", return_value=html):
            f = importer.import_from_url("https://careers.hooli.com/jobs/1").fields
        self.assertEqual((f["salary"], f["deadline"]), ("£45,000 - £50,000", "2026-12-15"))


class SiteNameTest(unittest.TestCase):
    def test_site_names(self):
        from tracker.importer import site_name
        cases = {
            "https://www.linkedin.com/jobs/view/123": "LinkedIn",
            "https://uk.indeed.com/viewjob?jk=1": "Indeed",
            "https://www.totaljobs.com/job/x": "Totaljobs",
            "https://boards.greenhouse.io/acme/jobs/1": "Greenhouse",
            "https://acme.wd3.myworkdayjobs.com/en-GB/x": "Workday",
            "https://careers.acme-rockets.co.uk/roles/42": "acme-rockets.co.uk",
            "https://www.northwind.studio/jobs": "northwind.studio",
            "https://jobs.example.com:8443/a": "example.com",
            "": "",
        }
        for url, expected in cases.items():
            self.assertEqual(site_name(url), expected, url)


if __name__ == "__main__":
    unittest.main()
