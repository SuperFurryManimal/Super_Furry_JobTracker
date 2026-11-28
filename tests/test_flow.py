"""End-to-end test of the main flow against a throwaway data folder."""
import os
import csv
import io
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app  # noqa: E402


class FullFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.client = create_app(self.data, seed_if_new=False).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def create(self, **fields):
        base = {"title": "Platform Engineer", "company": "Acme Rockets", "location": "Leeds",
                "advert_url": "acme.example/jobs/42", "source": "LinkedIn",
                "job_description": "Kubernetes and Terraform wizardry required.", "notes": "Ask about on-call."}
        base.update(fields)
        r = self.client.post("/applications", data=base)
        self.assertEqual(r.status_code, 302)
        return int(re.search(r"/applications/(\d+)", r.headers["Location"]).group(1))

    def test_full_flow(self):
        c = self.client
        app_id = self.create()
        listing = c.get("/?view=table").get_data(as_text=True)
        self.assertIn("<th>Site</th>", listing)
        self.assertIn('title="Open the advert · LinkedIn">acme.example</a>', listing)
        page = c.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("Platform Engineer", page)
        self.assertIn("https://acme.example/jobs/42", page)  # scheme added
        self.assertIn("Copy link", page)

        # Attach two files with labels
        r = c.post(f"/applications/{app_id}/attachments", content_type="multipart/form-data", data={
            "files": [(io.BytesIO(b"%PDF-1.4 fake"), "My CV.pdf"), (io.BytesIO(b"Dear Acme"), "cover.txt")],
            "labels": ["CV — tailored for Acme", "Cover letter v2"],
        })
        self.assertEqual(r.status_code, 302)
        page = c.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("CV — tailored for Acme", page)
        att_ids = list(dict.fromkeys(int(x) for x in re.findall(r"/attachments/(\d+)/view\"", page)))
        self.assertEqual(len(att_ids), 2)
        r = c.get(f"/attachments/{att_ids[1]}/open")
        self.assertEqual(r.data, b"Dear Acme")
        r.close()
        stored = list((self.data / "attachments").rglob("*.*"))
        self.assertEqual(len(stored), 2)
        self.assertTrue(all(p.parent.name.startswith(f"{app_id:04d}-acme-rockets") for p in stored))

        # Change status twice (backdated) and check history + applied date
        c.post(f"/applications/{app_id}/status", data={"status": "Applied", "changed_on": "2026-10-12"})
        c.post(f"/applications/{app_id}/status", data={"status": "Interview", "changed_on": "2026-10-24", "note": "Panel"})
        page = c.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("12 Oct 2026", page)
        self.assertIn("24 Oct 2026", page)
        self.assertIn("Panel", page)

        # Search (job description text, prefix match) and filters
        self.create(title="Office Manager", company="Beta Ltd", job_description="Organising things")
        self.assertIn("Platform Engineer", c.get("/?q=terraf").get_data(as_text=True))
        self.assertNotIn("Office Manager", c.get("/?q=terraf").get_data(as_text=True))
        self.assertIn("Office Manager", c.get("/?q=organis").get_data(as_text=True))
        self.assertNotIn("Office Manager", c.get("/?status=Interview").get_data(as_text=True))
        self.assertIn("Office Manager", c.get("/?company=beta").get_data(as_text=True))
        self.assertNotIn("Platform Engineer", c.get("/?date_field=applied&date_from=2026-10-13").get_data(as_text=True))
        self.assertIn("Platform Engineer", c.get("/?date_field=applied&date_from=2026-10-01&date_to=2026-10-31").get_data(as_text=True))
        self.assertEqual(c.get("/?sort=status&direction=asc").status_code, 200)
        # Claude fit: filter by rating and sort best-first
        import json
        from tracker.db import connect
        db = connect(self.data / "tracker.db")
        beta = db.execute("SELECT id FROM applications WHERE company = 'Beta Ltd'").fetchone()[0]
        for aid, rating in ((app_id, "Partial"), (beta, "Strong")):
            db.execute("INSERT INTO ai_drafts (application_id, model, analysis, created_at, updated_at)"
                       " VALUES (?, 'test', ?, '2026-11-01', '2026-11-01')", (aid, json.dumps({"fit_rating": rating})))
        db.commit()
        db.close()
        page = c.get("/?fit=Strong").get_data(as_text=True)
        self.assertIn("Office Manager", page)
        self.assertNotIn("Platform Engineer", page)
        self.assertIn("Platform Engineer", c.get("/?fit=rated").get_data(as_text=True))
        self.assertNotIn("Platform Engineer", c.get("/?fit=good%2B").get_data(as_text=True))
        page = c.get("/?sort=fit&direction=desc").get_data(as_text=True)
        self.assertLess(page.index("Office Manager"), page.index("Platform Engineer"))
        page = c.get("/?sort=fit&direction=asc").get_data(as_text=True)
        self.assertLess(page.index("Platform Engineer"), page.index("Office Manager"))

        self.assertEqual(c.get('/?q="unbalanced (quote*').status_code, 200)  # odd input is safe

        # Edit the job description -> search index follows
        c.post(f"/applications/{app_id}/edit", data={"title": "Platform Engineer", "company": "Acme Rockets",
                                                     "job_description": "Now mostly Ansible."})
        self.assertNotIn("Platform Engineer", c.get("/?q=terraform").get_data(as_text=True))
        self.assertIn("Platform Engineer", c.get("/?q=ansible").get_data(as_text=True))

        # Exports
        rows = list(csv.DictReader(io.StringIO(c.get("/export/records.csv").get_data(as_text=True).lstrip("﻿"))))
        self.assertEqual(len(rows), 2)
        self.assertIn("Interview 2026-10-24", next(r for r in rows if r["id"] == str(app_id))["status_history"])
        r = c.get("/export/everything.zip")
        zf = zipfile.ZipFile(io.BytesIO(r.data))
        r.close()
        names = zf.namelist()
        self.assertIn("tracker.db", names)
        self.assertEqual(len([n for n in names if n.startswith("attachments/")]), 2)

        # Soft delete then restore
        c.post(f"/applications/{app_id}/trash")
        self.assertNotIn("Platform Engineer", c.get("/").get_data(as_text=True))
        self.assertIn("Platform Engineer", c.get("/trash").get_data(as_text=True))
        c.post(f"/applications/{app_id}/restore")
        self.assertIn("Platform Engineer", c.get("/").get_data(as_text=True))

        # "Restart" the app and move the data folder elsewhere: everything still there
        moved = self.tmp / "other-laptop" / "data"
        shutil.move(str(self.data), str(moved))
        c2 = create_app(moved).test_client()
        page = c2.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("Cover letter v2", page)
        r = c2.get(f"/attachments/{att_ids[0]}/download")
        self.assertEqual(r.data, b"%PDF-1.4 fake")
        r.close()

    def test_filters_are_remembered(self):
        c = self.client
        app_id = self.create()
        c.get("/?view=table&q=kubernetes&status=&company=&date_field=added&date_from=&date_to=")
        # Coming back without filters (nav link, view switch) restores them.
        r = c.get("/?view=table")
        self.assertEqual(r.status_code, 302)
        self.assertIn("q=kubernetes", r.headers["Location"])
        # The detail page's back link returns to the table layout.
        self.assertIn('href="/?view=table">← All applications', c.get(f"/applications/{app_id}").get_data(as_text=True))
        # Clear (an explicit, empty filter) forgets them.
        self.assertEqual(c.get("/?view=table&q=").status_code, 200)
        self.assertEqual(c.get("/?view=table").status_code, 200)
        # Job search works the same way.
        c.get("/search/?q=python&work=contract")
        r = c.get("/search/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("work=contract", r.headers["Location"])
        self.assertEqual(c.get("/search/?q=").status_code, 200)
        self.assertEqual(c.get("/search/").status_code, 200)

    def test_delete_forever_only_from_trash(self):
        app_id = self.create()
        self.assertEqual(self.client.post(f"/applications/{app_id}/delete-forever").status_code, 400)
        self.client.post(f"/applications/{app_id}/trash")
        self.client.post(f"/applications/{app_id}/delete-forever")
        self.assertEqual(self.client.get(f"/applications/{app_id}").status_code, 404)

    def test_examples_seed_and_clear(self):
        client = create_app(self.tmp / "seeded").test_client()
        self.assertIn("Northwind Studio", client.get("/").get_data(as_text=True))
        client.post("/examples/clear")
        page = client.get("/").get_data(as_text=True)
        self.assertNotIn("Northwind Studio", page)
        self.assertFalse(any((self.tmp / "seeded" / "attachments").iterdir()))


if __name__ == "__main__":
    unittest.main()
