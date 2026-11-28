"""The Today, Board and Split home pages, the Settings page, and the quick actions behind them."""
import os
import io
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import create_app, db, ui  # noqa: E402


def days(n):
    return (date.today() + timedelta(days=n)).isoformat()


class HomePagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.app = create_app(self.data, seed_if_new=False)
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def create(self, status="Saved", status_date=None, **fields):
        base = {"title": "Platform Engineer", "company": "Acme Rockets", "status": status}
        if status_date:
            base["status_date"] = status_date
        base.update(fields)
        r = self.client.post("/applications", data=base)
        self.assertEqual(r.status_code, 302)
        return int(re.search(r"/applications/(\d+)", r.headers["Location"]).group(1))

    def page(self, url="/"):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, url)
        return r.get_data(as_text=True)

    def conn(self):
        return db.connect(self.app.config["DB_PATH"])

    # --- Settings ------------------------------------------------------------

    def test_settings_choose_layout_and_theme(self):
        self.assertIn("<title>Today", self.page("/"))
        self.assertIn('data-theme="classic"', self.page("/"))
        self.client.post("/settings", data={"layout": "board", "theme": "ledger", "chase_days": "10", "board_lanes": "0"})
        home = self.page("/")
        self.assertIn("<title>Board", home)
        self.assertIn('data-theme="ledger"', home)
        settings = self.page("/settings")
        self.assertIn('value="ledger" checked', settings)
        self.assertIn('value="10" selected', settings)
        # Unknown values are ignored rather than stored.
        self.client.post("/settings", data={"layout": "nope", "theme": "<script>", "chase_days": "3"})
        self.assertIn('data-theme="ledger"', self.page("/"))
        self.assertIn('value="10" selected', self.page("/settings"))
        # Every layout and theme renders.
        for theme in ui.THEMES:
            self.client.post("/settings", data={"theme": theme})
            for layout in ui.LAYOUTS:
                self.assertIn(f'data-theme="{theme}"', self.page(f"/?view={layout}"))

    def test_starbase_console(self):
        # The Console link only shows in Starbase, and points back at the page you were on.
        self.assertNotIn("console-link", self.page("/settings"))
        self.client.post("/settings", data={"theme": "starbase"})
        self.assertIn('href="/console?next=/settings"', self.page("/settings"))
        # The console loads the app's own pages in its frame, never another site or another console.
        app_id = self.create()
        self.assertIn(f'data-src="/applications/{app_id}"', self.page(f"/console?next=/applications/{app_id}"))
        for bad in ("https://evil.example", "//evil.example", "/\\evil.example", "/console?next=/", "javascript:alert(1)"):
            self.assertIn('data-src="/"', self.page("/console?next=" + bad.replace("?", "%3F").replace("&", "%26")), bad)
        self.assertIn('data-src="/"', self.page("/console"))
        self.assertIn('data-theme="starbase"', self.page("/console"))
        # Phosphor has the console too, in its own look; other themes open it as Starbase.
        self.client.post("/settings", data={"theme": "phosphor"})
        self.assertIn('href="/console?next=/settings"', self.page("/settings"))
        self.assertIn('data-theme="phosphor"', self.page("/console"))
        self.client.post("/settings", data={"theme": "heatwave"})
        self.assertIn("console-link", self.page("/settings"))
        self.assertIn('data-theme="heatwave"', self.page("/console"))
        self.client.post("/settings", data={"theme": "classic"})
        self.assertNotIn("console-link", self.page("/settings"))
        self.assertIn('data-theme="starbase"', self.page("/console"))

    def test_search_and_sort_always_use_the_table(self):
        self.create()
        self.assertIn("<th>Site</th>", self.page("/?q=platform"))
        self.assertIn("<th>Site</th>", self.page("/?sort=title&direction=asc"))
        self.assertNotIn("<th>Site</th>", self.page("/"))

    # --- Today -----------------------------------------------------------------

    def test_today_groups(self):
        self.create(title="CGRC Lead", company="Elevation", deadline=days(4))
        self.create(title="Cyber Lead", company="Hays", deadline=days(30))
        self.create(title="Cyber Risk Lead", company="RiverSafe", status="Applied", status_date=days(-9))
        self.create(title="Service Desk Manager", company="Zenzero", status="Applied", status_date=days(-2))
        self.create(title="Cyber Security Lead has been sent", company="My Totaljobs", status="Applied",
                    status_date=days(-12))
        self.create(title="SDM – End User Computing", company="Channel 4", status="Applied")
        self.create(title="SDM - End User Computing", company="Channel4")
        page = self.page("/")
        section = lambda name: page.split(f">{name} <span", 1)[1].split("</section>", 1)[0]
        self.assertIn("CGRC Lead", section("Closing soon"))
        self.assertNotIn("Cyber Lead<", section("Closing soon"))
        self.assertIn("Cyber Risk Lead", section("Chase up"))
        self.assertIn("quiet for 9 days", section("Chase up"))
        self.assertNotIn("has been sent", section("Chase up"))  # junk only shows under Tidy up
        tidy = section("Tidy up")
        self.assertIn("has been sent", tidy)
        self.assertIn("SDM – End User Computing, saved twice", tidy)
        self.assertIn("Cyber Lead", section("New saves to review"))
        self.assertIn("Service Desk Manager", page.split("Waiting to hear back", 1)[1])
        self.assertIn("Closing dates ahead", page)

    def test_snooze_and_follow_up(self):
        quiet = self.create(title="Cyber Risk Lead", company="RiverSafe", status="Applied", status_date=days(-9))
        r = self.client.post(f"/applications/{quiet}/follow-up", data={"next": "/?view=inbox"})
        self.assertEqual(r.headers["Location"], "/?view=inbox")
        self.assertNotIn(">Chase up <span", self.page("/"))
        detail = self.page(f"/applications/{quiet}")
        self.assertIn(f"Followed up on {date.today():%d %b %Y}.", detail)

        saved = self.create(title="CGRC Lead", company="Elevation", deadline=days(2))
        self.client.post(f"/applications/{saved}/snooze", data={"days": "3"})
        self.assertNotIn(">Closing soon <span", self.page("/"))
        self.assertIn("CGRC Lead", self.page("/?view=board"))  # snooze only affects Today

    def test_status_change_returns_to_the_page_it_came_from(self):
        app_id = self.create()
        r = self.client.post(f"/applications/{app_id}/status", data={"status": "Applied", "next": "/?view=board&id=1"})
        self.assertEqual(r.headers["Location"], "/?view=board&id=1")
        for bad in ("https://evil.example/", "//evil.example/", "javascript:alert(1)"):
            r = self.client.post(f"/applications/{app_id}/status", data={"status": "Screening", "next": bad})
            self.assertEqual(r.headers["Location"], f"/applications/{app_id}")

    # --- Duplicates --------------------------------------------------------------

    def test_keep_both_stops_the_duplicate_warning(self):
        a = self.create(company="Channel 4")
        b = self.create(company="Channel4 Ltd")
        self.assertIn("saved twice", self.page("/"))
        self.client.post("/duplicates/dismiss", data={"first": b, "second": a})
        self.assertNotIn("saved twice", self.page("/"))

    def test_merge_moves_everything_and_files_survive_emptying_the_trash(self):
        keep = self.create(title="Cyber Security Lead", company="Hays", status="Applied", status_date=days(-4),
                           notes="Recruiter: Sam")
        other = self.create(title="Cyber Security Lead", company="Hays", salary="c. £70,000", deadline=days(20),
                            job_description="Lead the SOC.", notes="Leeds based")
        self.client.post(f"/applications/{other}/attachments", content_type="multipart/form-data",
                         data={"files": [(io.BytesIO(b"cv bytes"), "cv.pdf")], "labels": ["CV"]})
        self.client.post(f"/applications/{other}/contacts", data={"name": "Sam Recruiter"})

        r = self.client.post(f"/applications/{keep}/merge", data={"other": other})
        self.assertEqual(r.status_code, 302)
        conn = self.conn()
        k = conn.execute("SELECT * FROM applications WHERE id = ?", (keep,)).fetchone()
        o = conn.execute("SELECT * FROM applications WHERE id = ?", (other,)).fetchone()
        self.assertEqual(k["salary"], "c. £70,000")
        self.assertEqual(k["deadline"], days(20))
        self.assertEqual(k["job_description"], "Lead the SOC.")
        self.assertEqual(k["status"], "Applied")
        self.assertIn("Recruiter: Sam", k["notes"])
        self.assertIn("Leeds based", k["notes"])
        self.assertIsNotNone(o["deleted_at"])
        att = conn.execute("SELECT * FROM attachments WHERE application_id = ?", (keep,)).fetchone()
        self.assertTrue(att["stored_path"].startswith(f"attachments/{keep:04d}-"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM contacts WHERE application_id = ?", (keep,)).fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM status_history WHERE application_id = ?", (keep,)).fetchone()[0], 2)
        conn.close()

        self.client.post(f"/applications/{other}/delete-forever")
        r = self.client.get(f"/attachments/{att['id']}/download")
        self.assertEqual(r.data, b"cv bytes")
        r.close()
        self.assertNotIn("saved twice", self.page("/"))

    def test_merge_refuses_the_same_record(self):
        a = self.create()
        self.assertEqual(self.client.post(f"/applications/{a}/merge", data={"other": a}).status_code, 400)

    # --- Board and Split ---------------------------------------------------------------

    def test_board_columns_lanes_and_panel(self):
        cyber = self.create(title="Cyber Security Risk Manager", company="Initech")
        self.create(title="Service Desk Manager", company="Zenzero", status="Applied")
        lanes = self.page("/?view=board&lanes=1")
        self.assertIn('class="lane-label">Cyber &amp; GRC<', lanes)
        self.assertIn('class="lane-label">Service delivery<', lanes)
        self.assertIn('data-drop-status="Screening"', lanes)
        self.assertNotIn("lane-label", self.page("/?view=board&lanes=0"))
        panel = self.page(f"/?view=board&id={cyber}")
        self.assertIn('aria-label="Selected application"', panel)
        self.assertIn("→ Applied", panel)

    def test_split_view_tabs_and_notes(self):
        app_id = self.create(title="IT Delivery Manager", company="MPS", job_description="Run delivery.")
        page = self.page(f"/?view=split&id={app_id}")
        for tab in ("Overview", "Claude", "Files · 0", "Activity"):
            self.assertIn(f">{tab}</button>", page)
        self.assertIn("Run analysis and drafts", page)
        self.client.post(f"/applications/{app_id}/notes", data={"notes": "Ask about hybrid", "next": f"/?view=split&id={app_id}"})
        self.assertIn("Ask about hybrid", self.page(f"/?view=split&id={app_id}"))

    def test_track_guess(self):
        self.assertEqual(ui.track_for("CGRC Lead"), "cyber")
        self.assertEqual(ui.track_for("IT Service Delivery Manager"), "service")
        self.assertEqual(ui.track_for("Technical IT project Manager"), "it")
        self.assertEqual(ui.track_for("Delivery Driver"), "other")


if __name__ == "__main__":
    unittest.main()
