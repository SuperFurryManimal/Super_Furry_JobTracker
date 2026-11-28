"""Tests for previewing attachments inside the app."""
import os
import io
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from email import policy
from email.message import EmailMessage
from pathlib import Path
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app, previews  # noqa: E402

W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def make_docx() -> bytes:
    document = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document {W_NS}><w:body>
  <w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>Jane Doe</w:t></w:r></w:p>
  <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Experience</w:t></w:r></w:p>
  <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Lead Designer</w:t></w:r><w:r><w:t xml:space="preserve">, Acme &amp; Co &lt;2020&gt;</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>Shipped the design system</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>Ran research</w:t></w:r></w:p>
  <w:p><w:hyperlink r:id="rId9"><w:r><w:t>Portfolio</w:t></w:r></w:hyperlink></w:p>
  <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Skills</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Figma</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
</w:body></w:document>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId9" Type="hyperlink" Target="https://example.com/portfolio" TargetMode="External"/>
</Relationships>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", document)
        z.writestr("word/_rels/document.xml.rels", rels)
    return buf.getvalue()


def make_html_email() -> bytes:
    msg = EmailMessage()
    msg["From"] = "Priya Shah <priya@northwind.example>"
    msg["To"] = "me@example.com"
    msg["Subject"] = "Interview invitation — Senior Designer"
    msg["Date"] = "Mon, 09 Nov 2026 10:15:00 +0000"
    msg.set_content("Plain version")
    msg.add_alternative('<p>Hello! <img src="cid:logo123"> <img src="https://tracker.example/pixel.gif">'
                        '<script>alert(1)</script> <a href="https://northwind.example/book">Book a slot</a></p>',
                        subtype="html")
    msg.get_payload()[1].add_related(b"\x89PNG fakeimage", maintype="image", subtype="png", cid="<logo123>")
    msg.add_attachment(b"%PDF-1.4 offer", maintype="application", subtype="pdf", filename="Offer letter.pdf")
    return msg.as_bytes(policy=policy.SMTP)


def make_text_email() -> bytes:
    msg = EmailMessage()
    msg["From"], msg["Subject"] = "Tom <tom@agency.example>", "Quick update"
    msg.set_content("Hi,\nThe client loved you <3. Details: https://agency.example/job?id=1&src=x\nTom")
    return msg.as_bytes(policy=policy.SMTP)


class PreviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.client = create_app(self.tmp / "data", seed_if_new=False).test_client()
        r = self.client.post("/applications", data={"title": "Designer", "company": "Northwind"})
        self.app_id = int(r.headers["Location"].rsplit("/", 1)[1])

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def upload(self, name, data):
        self.client.post(f"/applications/{self.app_id}/attachments", content_type="multipart/form-data",
                         data={"files": [(io.BytesIO(data), name)], "labels": [name]})
        page = self.client.get(f"/applications/{self.app_id}").get_data(as_text=True)
        return int(re.findall(r"/attachments/(\d+)/view", page)[-1])

    def view(self, att_id, **args):
        r = self.client.get(f"/attachments/{att_id}/view", query_string={"embed": 1, **args})
        self.assertEqual(r.status_code, 200)
        return r

    def test_detail_page_has_viewer(self):
        self.upload("cv.txt", b"hello")
        page = self.client.get(f"/applications/{self.app_id}").get_data(as_text=True)
        self.assertIn('<dialog class="viewer"', page)
        self.assertIn("data-preview=", page)

    def test_pdf_image_text_and_unknown(self):
        r = self.view(self.upload("cv.pdf", b"%PDF-1.4 x"))
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertNotIn("attachment", r.headers.get("Content-Disposition", ""))
        r.close()
        self.assertIn("<img src=", self.view(self.upload("shot.png", b"\x89PNG x")).get_data(as_text=True))
        page = self.view(self.upload("notes.txt", "Café <b>notes</b>".encode())).get_data(as_text=True)
        self.assertIn("Café &lt;b&gt;notes&lt;/b&gt;", page)
        page = self.view(self.upload("deck.key", b"zzz")).get_data(as_text=True)
        self.assertIn("no preview for this type", page)

    def test_docx(self):
        page = self.view(self.upload("CV.docx", make_docx())).get_data(as_text=True)
        self.assertIn("<h1>Jane Doe</h1>", page)
        self.assertIn("<h2>Experience</h2>", page)
        self.assertIn("<strong>Lead Designer</strong>, Acme &amp; Co &lt;2020&gt;", page)
        self.assertIn("<ul>\n<li>Shipped the design system</li>\n<li>Ran research</li>\n</ul>", page)
        self.assertIn('href="https://example.com/portfolio"', page)
        self.assertIn("<td>Figma</td>", page)

    def test_broken_or_hostile_docx(self):
        page = self.view(self.upload("broken.docx", b"not a zip")).get_data(as_text=True)
        self.assertIn("valid Word", page)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')
        page = self.view(self.upload("bomb.docx", buf.getvalue())).get_data(as_text=True)
        self.assertIn("unexpected XML", page)

    def test_html_email(self):
        att = self.upload("invite.eml", make_html_email())
        page = self.view(att).get_data(as_text=True)
        self.assertIn("Interview invitation — Senior Designer", page)
        self.assertIn("Priya Shah &lt;priya@northwind.example&gt;", page)
        self.assertIn("Offer letter.pdf", page)
        self.assertIn("Remote images are blocked", page)
        self.assertIn('sandbox="allow-popups', page)

        body = self.client.get(f"/attachments/{att}/sandboxed")
        csp = body.headers["Content-Security-Policy"]
        self.assertTrue(csp.startswith("sandbox"))
        self.assertIn("img-src data:;", csp)              # remote images blocked
        self.assertNotIn("script-src", csp)                # default-src 'none' blocks scripts
        html = body.get_data(as_text=True)
        self.assertIn("data:image/png;base64,", html)      # embedded cid: image inlined
        self.assertIn('<base target="_blank">', html)
        self.assertIn("https:", self.client.get(f"/attachments/{att}/sandboxed?remote=1").headers["Content-Security-Policy"])

        index = re.search(rf"/attachments/{att}/email-part/(\d+)", page).group(1)
        part = self.client.get(f"/attachments/{att}/email-part/{index}")
        self.assertEqual(part.data, b"%PDF-1.4 offer")
        self.assertEqual(part.mimetype, "application/pdf")
        part.close()
        self.assertEqual(self.client.get(f"/attachments/{att}/email-part/999").status_code, 404)

    def test_plain_email_is_escaped_and_linkified(self):
        page = self.view(self.upload("update.eml", make_text_email())).get_data(as_text=True)
        self.assertIn("loved you &lt;3", page)
        self.assertIn('<a href="https://agency.example/job?id=1&amp;src=x" target="_blank"', page)
        self.assertNotIn("<iframe", page)

    @unittest.skipUnless(shutil.which("textutil"), "macOS textutil not available")
    def test_rtf_via_textutil(self):
        att = self.upload("letter.rtf", rb"{\rtf1\ansi Dear hiring manager, \b bold\b0  text.}")
        self.assertIn("preview-frame", self.view(att).get_data(as_text=True))
        body = self.client.get(f"/attachments/{att}/sandboxed")
        self.assertIn("Dear hiring manager", body.get_data(as_text=True))
        self.assertTrue(body.headers["Content-Security-Policy"].startswith("sandbox"))


if __name__ == "__main__":
    unittest.main()
