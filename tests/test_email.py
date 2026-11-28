"""Tests for importing applications from email, against a fake IMAP server (no real mailbox)."""
import os
import imaplib
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from unittest import mock
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app, email_import, email_parse, importer, keychain  # noqa: E402

ME = "me@example.com"
_counter = iter(range(1, 1000))


def make_email(sender, subject, text=None, html=None, days_ago=1.0):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, ME, subject
    msg["Date"] = format_datetime((datetime.now() - timedelta(days=days_ago)).astimezone())
    msg["Message-ID"] = f"<msg{next(_counter)}@example.test>"
    if text:
        msg.set_content(text)
    if html:
        if text:
            msg.add_alternative(html, subtype="html")
        else:
            msg.set_content(html, subtype="html")
    return msg.as_bytes(policy=policy.SMTP)


GREENHOUSE = make_email(
    "Acme Rockets <no-reply@us.greenhouse-mail.io>", "Thank you for applying to Acme Rockets",
    "Hi there,\n\nThank you for your interest in Acme Rockets! We wanted to let you know we received your "
    "application for Platform Engineer, and we are delighted that you would consider joining our team.\n", days_ago=6)
LINKEDIN = make_email(
    "LinkedIn <jobs-noreply@linkedin.com>", "Your application was sent to Globex",
    "Your application was sent to Globex\n\nSenior Product Designer\nGlobex · London (Hybrid)\n"
    "Applied on 5 November\n\nView job: https://www.linkedin.com/comm/jobs/view/4123456789/?trackingId=abc%3D\n",
    days_ago=5)
LEVER = make_email(
    "Initech <no-reply@hire.lever.co>", "Initech - Thank you for your application",
    html="<p>Hi,</p><p>Thank you for applying to the Data Analyst position at Initech. Our team will review "
         "your application shortly.</p><p><a href='https://jobs.lever.co/initech/0b1c2d3e-1111-2222-3333-444455556666'>"
         "View the posting</a></p>", days_ago=4)
WORKDAY = make_email(
    "Umbrella Careers <umbrella@myworkday.com>", "Thank you for applying",
    "Dear Candidate,\n\nThank you for applying for the position of Senior Accountant (R12345). "
    "We will review your application and be in touch.\n", days_ago=3)
INTERVIEW = make_email(
    "Jane Smith <jane@acmerockets.com>", "Interview invitation - Platform Engineer",
    "Hi,\n\nThanks for your application for the Platform Engineer role. We'd like to invite you to a video "
    "interview next week. Could you share your availability?\n\nJane\n", days_ago=2)
REJECTION = make_email(
    "Globex Talent <talent@globex.com>", "Update on your application",
    "Thank you for applying for the Senior Product Designer role at Globex. Unfortunately, we have decided to "
    "move forward with other candidates whose experience more closely matches our needs.\n", days_ago=1)
ALERT = make_email("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "30+ new jobs for Product Designer",
                   "Jobs you may be interested in: Product Designer at Hooli. Apply now.\n")
NEWSLETTER = make_email("Shop <news@shop.example>", "Your weekly deals", "Big savings on everything this week.\n")
SENT_BY_ME = make_email(ME, "Re: Interview invitation - Platform Engineer", "Thanks Jane, Tuesday works for me.\n")

ALL = [GREENHOUSE, LINKEDIN, LEVER, WORKDAY, INTERVIEW, REJECTION, ALERT, NEWSLETTER, SENT_BY_ME]


class FakeIMAP:
    """Speaks just enough of imaplib's API, with response shapes copied from real Gmail."""

    def __init__(self, messages, password="secret"):
        self.messages = {str(i + 1): raw for i, raw in enumerate(messages)}
        self.password = password
        self.fetched_full = []

    def __call__(self, host, port, timeout=None):
        return self

    def login(self, user, password):
        if password != self.password:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Google Mail]/All Mail"']

    def select(self, name, readonly=False):
        assert readonly, "mailbox must be opened read-only"
        self.selected = name
        return "OK", [str(len(self.messages)).encode()]

    def capability(self):
        return "OK", [b"IMAP4rev1 UNSELECT IDLE X-GM-EXT-1"]

    def uid(self, command, *args):
        if command == "search":
            self.search_args = args
            return "OK", [" ".join(self.messages).encode()]
        uids, what = args
        out = []
        for u in uids.split(","):
            raw = self.messages[u]
            if "HEADER.FIELDS" in what:
                header = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                out += [(f"{u} (UID {u} RFC822.SIZE {len(raw)} BODY[HEADER.FIELDS (MESSAGE-ID SUBJECT FROM DATE)] "
                         f"{{{len(header)}}}".encode(), header), b")"]
            else:
                self.fetched_full.append(u)
                out += [(f"{u} (BODY[] {{{len(raw)}}}".encode(), raw), f" UID {u})".encode()]
        return "OK", out

    def logout(self):
        pass


class ParseTest(unittest.TestCase):
    def analyse(self, raw):
        return email_parse.analyse(email_parse.parse_message(raw))

    def test_confirmations(self):
        f = self.analyse(GREENHOUSE)
        self.assertEqual((f.kind, f.company, f.title), ("confirmation", "Acme Rockets", "Platform Engineer"))
        f = self.analyse(LINKEDIN)
        self.assertEqual((f.kind, f.company, f.title, f.location),
                         ("confirmation", "Globex", "Senior Product Designer", "London (Hybrid)"))
        self.assertEqual(f.advert_url, "https://www.linkedin.com/jobs/view/4123456789/")
        f = self.analyse(LEVER)
        self.assertEqual((f.kind, f.company, f.title), ("confirmation", "Initech", "Data Analyst"))
        self.assertEqual(f.advert_url, "https://jobs.lever.co/initech/0b1c2d3e-1111-2222-3333-444455556666")
        f = self.analyse(WORKDAY)
        self.assertEqual((f.kind, f.company, f.title), ("confirmation", "Umbrella", "Senior Accountant"))

    def test_rejection_and_interview(self):
        f = self.analyse(REJECTION)
        self.assertEqual((f.kind, f.company, f.title), ("rejection", "Globex", "Senior Product Designer"))
        f = self.analyse(INTERVIEW)
        self.assertEqual((f.kind, f.title), ("interview", "Platform Engineer"))
        self.assertEqual(email_parse.norm_company(f.company), email_parse.norm_company("Acme Rockets Ltd"))

    def test_more_senders(self):
        cases = [
            ("Notion <no-reply@ashbyhq.com>", "Thanks for applying to Notion!",
             "Thank you for applying for the Software Engineer, AI Connections role at Notion.",
             ("confirmation", "Notion", "Software Engineer, AI Connections")),
            ("Hugging Face <noreply@candidates.workablemail.com>", "Thanks for applying to Hugging Face",
             "Your application for the Open-Source Machine Learning Engineer job was submitted successfully.",
             ("confirmation", "Hugging Face", "Open-Source Machine Learning Engineer")),
            ("Indeed <indeedapply@indeed.com>", "Indeed Application: Office Manager",
             "Your application has been submitted\n\nOffice Manager\nBeta Ltd - Leeds\n",
             ("confirmation", "Beta Ltd", "Office Manager")),
            ("Amazon <no-reply@amazon.jobs>", "Thank you for applying to Amazon",
             "Thank you for applying for Software Development Engineer II, Prime Video (ID: 2876543).",
             ("confirmation", "Amazon", "Software Development Engineer II, Prime Video")),
            ("Sam Lee <sam.lee@brightline.health>", "Next steps - Engineering Manager",
             "Thanks for your application to Brightline Health. We'd love to schedule a 30 minute call.",
             ("interview", "Brightline Health", "Engineering Manager")),
            ("Deliveroo <no-reply@us.greenhouse-mail.io>", "Important information about your application to Deliveroo",
             "Thank you for your interest in the Product Analyst position at Deliveroo. After careful consideration, "
             "we will not be progressing your application at this time.",
             ("rejection", "Deliveroo", "Product Analyst")),
        ]
        for sender, subject, body, expected in cases:
            with self.subTest(subject=subject):
                f = self.analyse(make_email(sender, subject, body))
                self.assertEqual((f.kind, f.company, f.title), expected)

    def test_ignores_alerts_and_unrelated(self):
        self.assertIsNone(self.analyse(make_email("Events <events@saas.example>", "Thank you for your interest in our webinar",
                                                  "Thank you for your interest in our webinar. The recording is attached.")))
        self.assertIsNone(self.analyse(ALERT))
        self.assertIsNone(self.analyse(NEWSLETTER))

    def test_cleaning(self):
        self.assertEqual(email_parse.clean_title("the Backend Engineer role - JR-20931"), "Backend Engineer")
        self.assertEqual(email_parse.clean_company("Acme Hiring Team"), "Acme")
        self.assertEqual(email_parse.clean_company("no-reply"), "")
        self.assertEqual(email_parse.company_from_sender("", "careers@mail.acme-robotics.co.uk"), "Acme Robotics")
        self.assertEqual(email_parse.company_from_sender("", "someone@gmail.com"), "")


class ImportFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.client = create_app(self.data, seed_if_new=False).test_client()
        self.vault = {}
        patches = [
            mock.patch.object(keychain, "save", lambda a, p: self.vault.__setitem__(a, p)),
            mock.patch.object(keychain, "load", lambda a: self.vault.get(a)),
            mock.patch.object(keychain, "delete", lambda a: self.vault.pop(a, None)),
            mock.patch.object(importer, "fetch", side_effect=importer.ImportFailed("offline in tests")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def connect(self, fake):
        with mock.patch("imaplib.IMAP4_SSL", fake):
            return self.client.post("/email/settings", data={"address": ME, "password": "secr et"},
                                    follow_redirects=True).get_data(as_text=True)

    def test_bad_password_is_reported(self):
        page = self.connect(FakeIMAP([], password="other"))
        self.assertIn("rejected the login", page)
        self.assertEqual(self.vault, {})

    def test_scan_review_apply(self):
        c = self.client
        c.post("/applications", data={"title": "Platform Engineer", "company": "Acme Rockets Ltd"})  # status Saved
        fake = FakeIMAP(ALL)
        self.assertIn("Connected", self.connect(fake))
        self.assertEqual(self.vault, {ME: "secret"})  # spaces stripped, stored in "Keychain"

        with mock.patch("imaplib.IMAP4_SSL", fake):
            page = c.post("/email/scan", data={"days": "10"}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("Found 6 new job emails", page)
        self.assertEqual(fake.selected, '"[Google Mail]/All Mail"')
        self.assertIn("newer_than:10d", fake.search_args[-1])
        self.assertEqual(len(fake.fetched_full), 8, "own sent email should not be downloaded")
        self.assertIn("Update status: Saved → Applied", page)          # Greenhouse matches the existing record
        self.assertIn("Add as a new application", page)               # LinkedIn, Lever, Workday
        self.assertIn('value="Senior Accountant"', page)
        self.assertIn("Will update the new application from", page)        # Globex rejection follows its confirmation

        ids = {m: int(i) for i, m in re.findall(r'name="pick" value="(\d+)"[^>]*>\s*</label>\s*<div class="cbody">'
                                                 r'\s*<div class="chead">\s*<span[^>]*>[^<]*</span>\s*<strong>([^<]*)', page)}
        picked = [ids[s] for s in ids if s != "Thank you for applying"]  # leave the Workday one unticked
        data = {"pick": [str(i) for i in picked], f"company_{ids['Initech - Thank you for your application']}": "Initech Corp"}
        page = c.post("/email/apply", data=data, follow_redirects=True).get_data(as_text=True)
        self.assertIn("added 2 applications", page)
        self.assertIn("updated 3 statuses", page)
        self.assertIn("dismissed 1", page)

        rows = {r["company"]: r for r in self.rows()}
        self.assertEqual(rows["Acme Rockets Ltd"]["status"], "Interview")
        self.assertEqual(rows["Globex"]["status"], "Rejected")
        self.assertEqual(rows["Globex"]["location"], "London (Hybrid)")
        self.assertEqual(rows["Globex"]["source"], "LinkedIn")
        self.assertEqual(rows["Initech Corp"]["title"], "Data Analyst")
        self.assertNotIn("Umbrella", rows)
        emails = list((self.data / "attachments").rglob("*.eml"))
        self.assertEqual(len(emails), 5)

        # Scanning again suggests nothing: every email was imported or dismissed.
        with mock.patch("imaplib.IMAP4_SSL", FakeIMAP(ALL)):
            page = c.post("/email/scan", data={"days": "10"}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("No new job emails", page)

        page = c.post("/email/forget", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Connect your email", page)
        self.assertEqual(self.vault, {})

    def rows(self):
        from tracker import db
        conn = db.connect(self.data / "tracker.db")
        try:
            return conn.execute("SELECT * FROM applications").fetchall()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
