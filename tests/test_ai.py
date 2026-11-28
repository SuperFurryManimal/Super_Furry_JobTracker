"""Claude tailoring: setup, drafting (with Claude mocked out), editing, Word export."""
import os
import datetime
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import ai, create_app, db, docx_writer, fx, keychain, previews, settings  # noqa: E402

RESULT = {
    "fit_rating": "Good",
    "fit_summary": "Strong platform background; lighter on Terraform.",
    "strengths": [{"requirement": "Kubernetes", "evidence": "Ran 40 clusters at Initech"}],
    "gaps": [{"requirement": "Terraform", "importance": "Essential", "suggestion": "Mention the CDK work"}],
    "resume_changes": ["Moved Kubernetes work to the top"],
    "questions": ["How many engineers did you mentor?"],
    "resume": "# Sam Example\n## Experience\n- Ran 40 Kubernetes clusters at Initech\n- Mentored [CONFIRM: number] engineers",
    "cover_letter": "Dear Ada,\n\nI run Kubernetes platforms.\n\nSam",
}


class FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        yield SimpleNamespace(type="message_start")
        yield SimpleNamespace(type="content_block_start")

    def get_final_message(self):
        return self.message


def fake_usage(input_tokens=5000, output_tokens=10000, thinking=3000, iterations=None):
    return SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens, cache_creation_input_tokens=0,
                           cache_read_input_tokens=0, iterations=iterations,
                           output_tokens_details=SimpleNamespace(thinking_tokens=thinking))


def fake_client(stop_reason="end_turn", text=json.dumps(RESULT), calls=None, usage=None):
    message = SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)],
                              model=ai.MODEL, usage=usage or fake_usage())

    def stream(**params):
        if calls is not None:
            calls.append(params)
        return FakeStream(message)
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))


class ClaudeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # Registered first, so it runs last: after every connection below is closed (Windows can't
        # delete a database file that's still open).
        self.addCleanup(shutil.rmtree, self.tmp)
        self.data = self.tmp / "data"
        self.flask_app = create_app(self.data, seed_if_new=False)
        self.flask_app.config["AI_RUN_INLINE"] = True  # drafts finish within the request; see test_background_draft
        self.client = self.flask_app.test_client()
        self.vault = {}
        patches = [
            mock.patch.object(keychain, "save", lambda a, p, service=None: self.vault.__setitem__(a, p)),
            mock.patch.object(keychain, "load", lambda a, service=None, env_var=None: self.vault.get(a)),
            mock.patch.object(keychain, "delete", lambda a, service=None: self.vault.pop(a, None)),
            # No network in tests: a fixed exchange rate, fetched synchronously.
            mock.patch.object(fx, "_fetch", self.fake_fetch),
            mock.patch.object(fx, "refresh_if_stale", lambda conn, path: fx.update(path) if fx.is_stale(conn) else None),
        ]
        self.fetches = 0
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_fetch(self):
        self.fetches += 1
        return 0.8, "2026-11-10"

    def conn(self):
        conn = db.connect(self.data / "tracker.db")
        self.addCleanup(conn.close)
        return conn

    def create(self, **fields):
        base = {"title": "Platform Engineer", "company": "Acme Rockets", "location": "Leeds",
                "job_description": "Kubernetes and Terraform required.", "notes": "Referral from Bob."}
        base.update(fields)
        r = self.client.post("/applications", data=base)
        app_id = int(re.search(r"/applications/(\d+)", r.headers["Location"]).group(1))
        self.client.post(f"/applications/{app_id}/contacts", data={"name": "Ada Lovelace", "role": "Hiring manager"})
        return app_id

    def setup_claude(self):
        self.client.post("/claude/key", data={"api_key": "sk-ant-test-123"})
        self.client.post("/claude/profile", data={"resume": "# Sam Example\nKubernetes at Initech", "background": "UK English"})

    def test_setup_page_and_validation(self):
        self.assertIn("API key", self.client.get("/claude/").get_data(as_text=True))
        r = self.client.post("/claude/key", data={"api_key": "not-a-key"}, follow_redirects=True)
        self.assertIn("doesn&#39;t look like an Anthropic API key", r.get_data(as_text=True))
        self.assertEqual(self.vault, {})
        self.setup_claude()
        self.assertEqual(self.vault[ai.KEY_ACCOUNT], "sk-ant-test-123")
        page = self.client.get("/claude/").get_data(as_text=True)
        self.assertIn("Kubernetes at Initech", page)
        self.assertIn("Remove it", page)
        self.client.post("/claude/key/forget")
        self.assertEqual(self.vault, {})

    def test_detail_page_asks_for_setup_first(self):
        app_id = self.create()
        page = self.client.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("add your API key and resume", page)
        self.setup_claude()
        app_id2 = self.create(job_description="")
        self.assertIn("Save the job description above first", self.client.get(f"/applications/{app_id2}").get_data(as_text=True))

    def test_several_documents_build_the_record(self):
        from io import BytesIO
        self.client.post("/claude/key", data={"api_key": "sk-ant-test-123"})
        docx = docx_writer.build("# Sam Example\n## Experience\n- Led the Initech migration")
        pdf_calls = []
        with mock.patch.object(ai, "_client", return_value=fake_client(text="# Sam\nLinkedIn: 10 years in SRE", calls=pdf_calls)):
            r = self.client.post("/claude/documents", content_type="multipart/form-data", follow_redirects=True, data={
                "files": [(BytesIO(b"Projects: built a billing system"), "projects.txt"),
                          (BytesIO(docx), "resume-2023.docx"),
                          (BytesIO(b"%PDF-1.4 fake"), "linkedin.pdf"),
                          (BytesIO(b"\x00\x01"), "photo.png")]})
        page = r.get_data(as_text=True)
        self.assertIn("photo.png: Upload a PDF", page)  # one bad file doesn't stop the others
        self.assertIn("Added projects.txt, resume-2023.docx, linkedin.pdf", page)
        self.assertEqual(pdf_calls[0]["messages"][0]["content"][0]["type"], "document")
        docs = ai.documents(self.conn())
        self.assertEqual([d["filename"] for d in docs], ["projects.txt", "resume-2023.docx", "linkedin.pdf"])
        self.assertIn("Led the Initech migration", docs[1]["text"])  # Word read locally, on any system
        self.assertTrue(ai.ready(self.conn())["resume"])  # documents alone are enough

        # Fix up extracted text, remove one, and check what Claude would be sent.
        self.client.post(f"/claude/documents/{docs[0]['id']}", data={"filename": "Side projects", "text": "Built a billing system in Go"})
        self.client.post(f"/claude/documents/{docs[2]['id']}/delete")
        app_id = self.create()
        from tracker import records
        conn = self.conn()
        prompt = ai.build_prompt(conn, records.get(conn, app_id))
        self.assertIn('<document name="Side projects">\nBuilt a billing system in Go', prompt)
        self.assertIn('<document name="resume-2023.docx">', prompt)
        self.assertNotIn("LinkedIn", prompt)
        self.assertIn("(none pasted; use the source documents)", prompt)
        # The PDF transcription was logged as a cost.
        self.assertEqual(conn.execute("SELECT purpose FROM ai_usage").fetchone()[0], "resume transcription")

    def test_prompt_contains_everything_claude_needs(self):
        app_id = self.create()
        self.setup_claude()
        with self.flask_app.app_context():
            conn = self.conn()
            from tracker import records
            prompt = ai.build_prompt(conn, records.get(conn, app_id), "Lead with Kubernetes")
        for expected in ("Kubernetes at Initech", "UK English", "Acme Rockets", "Kubernetes and Terraform required.",
                         "Ada Lovelace (Hiring manager)", "Referral from Bob.", "Lead with Kubernetes"):
            self.assertIn(expected, prompt)

    def test_draft_edit_attach_delete(self):
        app_id = self.create()
        self.setup_claude()
        calls = []
        with mock.patch.object(ai, "_client", return_value=fake_client(calls=calls)):
            r = self.client.post(f"/claude/applications/{app_id}/draft", data={"instructions": "Be brief"},
                                 follow_redirects=True)
        page = r.get_data(as_text=True)
        self.assertIn("Good fit", page)
        self.assertIn("Mention the CDK work", page)
        self.assertIn("How many engineers did you mentor?", page)
        self.assertIn("[CONFIRM: number]", page)
        self.assertIn("You asked: Be brief", page)
        self.assertIn("Claude finished this draft", page)
        # The applications list shows the latest fit rating next to the Claude icon.
        self.assertIn('fit-tag pill fit-good">Good fit', self.client.get("/?view=table").get_data(as_text=True))
        # 5,000 in at $4/M + 10,000 out at $20/M = $0.22
        self.assertIn("cost about 18p ($0.22)", page)  # at the test rate of £0.80 per $1
        # The request asks for the model, structured JSON and the fallback opt-in.
        self.assertEqual(calls[0]["model"], ai.MODEL)
        self.assertEqual(calls[0]["fallbacks"], "default")
        self.assertEqual(calls[0]["output_config"]["format"]["schema"], ai.OUTPUT_SCHEMA)
        # Career record first and cached for an hour; the role-specific part after it, uncached.
        record, role = calls[0]["messages"][0]["content"]
        self.assertEqual(record["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        self.assertIn("Kubernetes at Initech", record["text"])
        self.assertNotIn("Acme Rockets", record["text"])
        self.assertNotIn("cache_control", role)
        self.assertIn("Acme Rockets", role["text"])

        draft_id = ai.drafts_for(self.conn(), app_id)[0]["id"]
        self.client.post(f"/claude/drafts/{draft_id}", data={"resume": "# Sam\n- Edited", "cover_letter": "Dear Ada"})
        draft = ai.get_draft(self.conn(), draft_id)
        self.assertEqual(draft["resume"], "# Sam\n- Edited")

        self.client.post(f"/claude/drafts/{draft_id}/attach",
                         data={"which": "both", "resume": "# Sam Example\n## Skills\n- Kubernetes & Go", "cover_letter": "Dear Ada"})
        rows = self.conn().execute("SELECT * FROM attachments WHERE application_id = ?", (app_id,)).fetchall()
        self.assertEqual(sorted(r["label"] for r in rows), ["Cover letter", "Resume (tailored)"])
        resume_file = next(r for r in rows if r["label"] == "Resume (tailored)")
        html = previews.docx_to_html(self.data / resume_file["stored_path"])
        self.assertIn("<h1>Sam Example</h1>", html)
        self.assertIn("<h2>Skills</h2>", html)
        self.assertIn("Kubernetes &amp; Go", html)
        self.assertEqual(ai.get_draft(self.conn(), draft_id)["resume"], "# Sam Example\n## Skills\n- Kubernetes & Go")

        r = self.client.get(f"/claude/drafts/{draft_id}/analysis.docx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("fit-analysis-", r.headers["Content-Disposition"])
        doc = re.sub(r"<[^>]+>", "", zipfile.ZipFile(io.BytesIO(r.data)).read("word/document.xml").decode())
        for text in ("Good fit", "Kubernetes: Ran 40 clusters at Initech", "Terraform (Essential): Mention the CDK work",
                     "Moved Kubernetes work to the top", "How many engineers did you mentor?"):
            self.assertIn(text, doc)
        self.assertEqual(self.client.get("/claude/drafts/9999/analysis.docx").status_code, 404)

        # The pack: posting from the form saves edits first, then zips all four documents.
        r = self.client.post(f"/claude/drafts/{draft_id}/pack.zip",
                             data={"resume": "# Sam Example\n- Packed edit", "cover_letter": "Dear Ada"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("application-pack-", r.headers["Content-Disposition"])
        pack = zipfile.ZipFile(io.BytesIO(r.data))
        names = sorted(pack.namelist())
        self.assertEqual([n.split("-")[0] for n in names], ["cover", "fit", "job", "resume"])
        text = {n.split("-")[0]: zipfile.ZipFile(io.BytesIO(pack.read(n))).read("word/document.xml").decode()
                for n in names}
        self.assertIn("Packed edit", text["resume"])
        self.assertIn("Dear Ada", text["cover"])
        self.assertIn("How many engineers did you mentor?", text["fit"])
        self.assertIn("Kubernetes and Terraform required.", text["job"])
        self.assertEqual(ai.get_draft(self.conn(), draft_id)["resume"], "# Sam Example\n- Packed edit")
        self.assertEqual(self.client.get(f"/claude/drafts/{draft_id}/pack.zip").status_code, 200)
        self.assertEqual(self.client.get("/claude/drafts/9999/pack.zip").status_code, 404)

        self.client.post(f"/claude/drafts/{draft_id}/delete")
        self.assertEqual(ai.drafts_for(self.conn(), app_id), [])
        self.assertEqual(len(self.conn().execute("SELECT * FROM attachments").fetchall()), 2)  # files kept

    def test_refusal_and_errors_are_shown_not_saved(self):
        app_id = self.create()
        self.setup_claude()
        for client, message in ((fake_client(stop_reason="refusal"), "Claude declined"),
                                (fake_client(stop_reason="max_tokens"), "cut off")):
            with mock.patch.object(ai, "_client", return_value=client):
                r = self.client.post(f"/claude/applications/{app_id}/draft", follow_redirects=True)
            self.assertIn(message, r.get_data(as_text=True))
        self.assertEqual(ai.drafts_for(self.conn(), app_id), [])
        # Failed runs can still be billed, so they're logged and counted.
        rows = self.conn().execute("SELECT purpose, cost_usd FROM ai_usage").fetchall()
        self.assertEqual([r["purpose"] for r in rows], ["draft failed", "draft failed"])
        self.assertIn("35p ($0.44)", self.client.get("/claude/").get_data(as_text=True))

    def test_background_draft(self):
        """The real path: the request returns at once, the page shows progress, and the header tracks it."""
        import threading
        from tracker import ai_jobs
        self.flask_app.config["AI_RUN_INLINE"] = False
        app_id = self.create()
        self.setup_claude()
        release = threading.Event()
        client = fake_client()
        real_stream = client.beta.messages.stream

        def slow_stream(**params):
            release.wait(5)
            return real_stream(**params)
        client.beta.messages.stream = slow_stream
        with mock.patch.object(ai, "_client", return_value=client):
            r = self.client.post(f"/claude/applications/{app_id}/draft", data={"instructions": "Be brief"},
                                 follow_redirects=True)
            page = r.get_data(as_text=True)
            self.assertIn("Claude is reading and drafting", page)
            self.assertIn("You asked: Be brief", page)
            self.assertIn("1 drafting", page)
            self.assertEqual(self.client.get(f"/claude/applications/{app_id}/job").json, {"status": "running"})
            r = self.client.post(f"/claude/applications/{app_id}/draft", follow_redirects=True)
            self.assertIn("already drafting", r.get_data(as_text=True))
            release.set()
            for t in threading.enumerate():
                if t.name == f"draft-{app_id}":
                    t.join(5)
        self.assertEqual(self.client.get(f"/claude/applications/{app_id}/job").json, {"status": "done"})
        self.assertIn("1 ready", self.client.get("/").get_data(as_text=True))
        page = self.client.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("Claude finished this draft", page)
        self.assertIn("Good fit", page)
        self.assertEqual(len(ai.drafts_for(self.conn(), app_id)), 1)
        # Opening the record clears it from the header.
        self.assertNotIn("1 ready", self.client.get("/").get_data(as_text=True))
        self.assertEqual(ai_jobs.overview(self.conn()), [])

    def test_batch_draft_from_home(self):
        """Tick several jobs on Today and Claude drafts each; ones without a job description are skipped."""
        a, b = self.create(title="Platform Engineer"), self.create(title="SRE Lead", company="Initech")
        c = self.create(title="Mystery Role", company="Hooli", job_description="")
        self.setup_claude()
        page = self.client.get("/?view=inbox").get_data(as_text=True)
        self.assertIn('name="app_ids" value="%d"' % a, page)
        self.assertIn("Mystery Role has no job description", page)
        self.assertIn("isn't cached right now", page)  # cold until something has run
        calls = []
        with mock.patch.object(ai, "_client", return_value=fake_client(calls=calls)):
            r = self.client.post("/claude/drafts/batch", data={"app_ids": [a, b, c, a], "next": "/?view=inbox"},
                                 follow_redirects=True)
        text = r.get_data(as_text=True)
        self.assertIn("Claude is drafting for 2 jobs", text)
        self.assertIn("Skipped Mystery Role (Hooli): it has no job description", text)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(ai.drafts_for(self.conn(), a)), 1)
        self.assertEqual(len(ai.drafts_for(self.conn(), b)), 1)
        self.assertIn("cached from a recent run", self.client.get("/?view=inbox").get_data(as_text=True))
        r = self.client.post("/claude/drafts/batch", data={"next": "/"}, follow_redirects=True)
        self.assertIn("Tick at least one job", r.get_data(as_text=True))

    def test_cache_state(self):
        conn = self.conn()
        self.setup_claude()
        self.assertEqual(ai.cache_state(conn), "cold")
        ai._stamp_cache(conn, ai.now())
        self.assertEqual(ai.cache_state(conn), "warm")
        ai.save_profile(conn, "# Sam Example\nNow with Terraform", "UK English")  # the cached text changed
        self.assertEqual(ai.cache_state(conn), "cold")
        ai._stamp_cache(conn, "2020-01-01 09:00:00")
        self.assertEqual(ai.cache_state(conn), "cold")  # expired
        ai.set_cache_ttl(conn, "off")
        self.assertEqual(ai.cache_state(conn), "off")

    def test_cold_batch_waits_for_first_run_to_start_replying(self):
        """With a cold cache, only the first run calls Claude until it starts streaming; then the rest go."""
        import threading
        from tracker import ai_jobs
        self.flask_app.config["AI_RUN_INLINE"] = False
        ids = [self.create(title=f"Role {i}") for i in range(3)]
        self.setup_claude()
        reply_started = threading.Event()
        lock, calls = threading.Lock(), []
        base = fake_client()
        real_stream = base.beta.messages.stream

        class GatedStream(FakeStream):
            def __iter__(self):
                reply_started.wait(5)
                yield from super().__iter__()

        def stream(**params):
            with lock:
                calls.append(params)
            return GatedStream(real_stream(**params).message)
        base.beta.messages.stream = stream
        with mock.patch.object(ai, "_client", return_value=base):
            r = self.client.post("/claude/drafts/batch", data={"app_ids": ids}, follow_redirects=True)
            self.assertIn("goes first", r.get_data(as_text=True))
            for _ in range(50):  # the first run is under way...
                if calls:
                    break
                threading.Event().wait(.02)
            threading.Event().wait(.2)
            self.assertEqual(len(calls), 1)  # ...and the others are held back
            reply_started.set()
            for name in ("draft-batch", "draft-"):  # the batch thread starts the rest, so wait for it first
                for t in threading.enumerate():
                    if t.name.startswith(name):
                        t.join(5)
        self.assertEqual(len(calls), 3)
        self.assertEqual([j["status"] for j in ai_jobs.overview(self.conn())], ["done"] * 3)

    def test_failed_draft_stays_until_dismissed_and_restart_ends_running(self):
        from tracker import ai_jobs
        app_id = self.create()
        self.setup_claude()
        with mock.patch.object(ai, "_client", return_value=fake_client(stop_reason="refusal")):
            self.client.post(f"/claude/applications/{app_id}/draft", data={"instructions": "Shout"})
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("1 failed", page)
        page = self.client.get(f"/applications/{app_id}").get_data(as_text=True)
        self.assertIn("Claude declined", page)
        self.assertIn(">Shout</textarea>", page)  # your instructions are kept for the retry
        job = ai_jobs.for_application(self.conn(), app_id)
        self.client.post(f"/claude/jobs/{job['id']}/dismiss")
        self.assertIsNone(ai_jobs.for_application(self.conn(), app_id))
        # A run still marked running when the app starts can never finish.
        conn = self.conn()
        conn.execute("INSERT INTO ai_jobs (application_id, status, started_at) VALUES (?, 'running', '2026-11-15 09:00:00')",
                     (app_id,))
        conn.commit()
        create_app(self.data, seed_if_new=False)
        self.assertIn("restarted", ai_jobs.for_application(self.conn(), app_id)["error"])

    def test_cover_letter_gets_resume_header_and_generic_greeting(self):
        resume = "# Sam Example\n1 High St, Leeds LS1 1AA • 07700 900123 • sam@example.com\nPlatform engineer\n\n## Profile\n- x"
        letter = ("Sam Example\n1 High St\n\n[Date]\n\n[Hiring manager's name]\nAcme\n\nRe: Platform Engineer (REF42)\n\n"
                  "Dear [Hiring manager's name],\n\nI run platforms.\n\nKind regards,\n\nSam Example")
        out = ai.format_cover_letter(letter, resume, "Platform Engineer")
        self.assertEqual(out, "# Sam Example\n1 High St, Leeds LS1 1AA • 07700 900123 • sam@example.com\n\n"
                              "Re: Platform Engineer (REF42)\n\nDear Hiring Manager,\n\nI run platforms.\n\n"
                              "Kind regards,\n\nSam Example")
        self.assertEqual(ai.format_cover_letter(out, resume, "Platform Engineer"), out)  # safe to run again
        # No Re: line gets one from the role; a real name is kept.
        out = ai.format_cover_letter("Dear Mr Smith,\n\nHello.", resume, "Platform Engineer")
        self.assertIn("\n\nRe: Platform Engineer\n\nDear Mr Smith,\n\nHello.", out)
        # Word output styles the name like the resume's.
        self.assertIn('<w:pStyle w:val="Title"/>', zipfile.ZipFile(io.BytesIO(docx_writer.build_letter(out))).read("word/document.xml").decode())

    def test_cost_after_fallback_prices_each_model(self):
        it = lambda t, model, i, o: SimpleNamespace(type=t, model=model, input_tokens=i, output_tokens=o,
                                                     cache_creation_input_tokens=0, cache_read_input_tokens=0)
        message = SimpleNamespace(model="claude-opus-5", usage=fake_usage(iterations=[
            it("message", "claude-opus-5-5", 5000, 200), it("fallback_message", "claude-opus-5", 5000, 8000)]))
        u = ai.usage_cost(message)
        self.assertEqual(u["models"], "claude-opus-5-5, claude-opus-5")
        self.assertEqual((u["input"], u["output"]), (10000, 8200))
        expected = (5000 * 4 + 200 * 20 + 5000 * 5 + 8000 * 25) / 1_000_000
        self.assertAlmostEqual(u["cost"], expected)
        # Replies that don't name their model are priced as the model we asked for.
        unnamed = SimpleNamespace(model=None, usage=fake_usage(iterations=[it("message", None, 5000, 10000)]))
        self.assertEqual(ai.usage_cost(unnamed)["models"], ai.MODEL)
        self.assertAlmostEqual(ai.usage_cost(unnamed)["cost"], 0.22)
        self.assertAlmostEqual(ai.usage_cost(SimpleNamespace(model=None, usage=fake_usage()))["cost"], 0.22)
        unknown = SimpleNamespace(model="claude-future-9", usage=fake_usage())
        self.assertIsNone(ai.usage_cost(unknown)["cost"])

    def test_caching_report_and_switch(self):
        app_id = self.create()
        self.setup_claude()
        self.assertIn("No drafts with caching yet", self.client.get("/claude/").get_data(as_text=True))
        # Three single runs, each storing 20,000 tokens and never reusing them: caching costs extra.
        writes_only = SimpleNamespace(input_tokens=3000, output_tokens=10000, cache_creation_input_tokens=20000,
                                      cache_read_input_tokens=0, iterations=None, output_tokens_details=None,
                                      cache_creation=SimpleNamespace(ephemeral_5m_input_tokens=0, ephemeral_1h_input_tokens=20000))
        with mock.patch.object(ai, "_client", return_value=fake_client(usage=writes_only)):
            for _ in range(3):
                self.client.post(f"/claude/applications/{app_id}/draft")
        report = ai.cache_report(self.conn())
        self.assertEqual((report["drafts"], report["writes"], report["reads"]), (3, 3, 0))
        self.assertAlmostEqual(report["saved"], -3 * 20000 * 4 / 1_000_000)  # the 2x write vs 1x normal
        page = self.client.get("/claude/").get_data(as_text=True)
        self.assertIn("Caching has cost you 19p ($0.24) more than not caching", page)
        self.assertIn("Turning caching off would be cheaper", page)

        # Turn it off: no cache marker is sent, and the advice goes away.
        self.client.post("/claude/cache", data={"ttl": "off"})
        calls = []
        with mock.patch.object(ai, "_client", return_value=fake_client(calls=calls)):
            self.client.post(f"/claude/applications/{app_id}/draft")
        self.assertNotIn("cache_control", calls[0]["messages"][0]["content"][0])
        self.assertNotIn("Turning caching off", self.client.get("/claude/").get_data(as_text=True))
        self.client.post("/claude/cache", data={"ttl": "bogus"})
        self.assertEqual(ai.cache_ttl(self.conn()), "off")

    def test_cache_tokens_are_priced_by_ttl(self):
        # 20,000 written to the 1-hour cache (2x $4/M), 3,000 uncached input, 10,000 output.
        write = SimpleNamespace(model=ai.MODEL, usage=SimpleNamespace(
            input_tokens=3000, output_tokens=10000, cache_creation_input_tokens=20000, cache_read_input_tokens=0,
            cache_creation=SimpleNamespace(ephemeral_5m_input_tokens=0, ephemeral_1h_input_tokens=20000),
            iterations=None, output_tokens_details=None))
        u = ai.usage_cost(write)
        self.assertAlmostEqual(u["cost"], (3000 * 4 + 20000 * 8 + 10000 * 20) / 1_000_000)
        self.assertEqual((u["input"], u["cache_write"], u["cache_read"]), (23000, 20000, 0))
        # Next run reads them at $0.20/M.
        read = SimpleNamespace(model=ai.MODEL, usage=SimpleNamespace(
            input_tokens=3000, output_tokens=10000, cache_creation_input_tokens=0, cache_read_input_tokens=20000,
            cache_creation=None, iterations=None, output_tokens_details=None))
        self.assertAlmostEqual(ai.usage_cost(read)["cost"], (3000 * 4 + 20000 * 0.2 + 10000 * 20) / 1_000_000)
        self.assertAlmostEqual(ai.usage_cost(read)["cost_uncached"], (23000 * 4 + 10000 * 20) / 1_000_000)

    def test_spend_page_totals_and_survive_draft_deletion(self):
        app_id = self.create()
        self.setup_claude()
        self.assertIn("Nothing yet", self.client.get("/claude/").get_data(as_text=True))
        with mock.patch.object(ai, "_client", return_value=fake_client()):
            self.client.post(f"/claude/applications/{app_id}/draft")
            self.client.post(f"/claude/applications/{app_id}/draft")
        draft_id = ai.drafts_for(self.conn(), app_id)[0]["id"]
        self.client.post(f"/claude/drafts/{draft_id}/delete")
        page = self.client.get("/claude/").get_data(as_text=True)
        self.assertIn("35p ($0.44)", page)
        self.assertIn("2 requests", page)
        self.assertIn("rate from 10 Nov 2026", page)
        self.assertIn("Platform Engineer at Acme Rockets", page)

    def test_exchange_rate_checked_weekly_and_only_once_claude_is_used(self):
        self.client.get("/claude/")
        self.assertEqual(self.fetches, 0)  # never used Claude: no network request
        self.assertIn("an approximate rate", self.client.get("/claude/").get_data(as_text=True))
        conn = self.conn()
        ai.save_draft(conn, self.create(), RESULT)
        conn.execute("INSERT INTO ai_usage (purpose, model, cost_usd, created_at) VALUES ('draft', 'm', 1.0, '2026-11-11 10:00:00')")
        conn.commit()
        self.client.get("/claude/")
        self.client.get("/claude/")
        self.assertEqual(self.fetches, 1)  # fresh for a week after that
        self.assertEqual(fx.current(self.conn()), {"rate": 0.8, "date": "2026-11-10"})
        # A week later it's checked again; a failed check keeps the old rate and waits before retrying.
        conn = self.conn()
        settings.put(conn, "fx_updated", "2020-01-01 00:00:00")
        settings.put(conn, "fx_attempted", "2020-01-01 00:00:00")
        conn.commit()
        with mock.patch.object(fx, "_fetch", side_effect=OSError("offline")):
            self.client.get("/claude/")
            self.client.get("/claude/")
        self.assertEqual(fx.current(self.conn())["rate"], 0.8)
        self.assertFalse(fx.is_stale(self.conn()))  # waiting RETRY_AFTER before the next attempt

    def test_money_format(self):
        self.assertEqual(fx.fmt(0.22, 0.8), "18p ($0.22)")
        self.assertEqual(fx.fmt(2.5, 0.75), "£1.88 ($2.50)")
        self.assertEqual(fx.fmt(0.001, 0.75), "<1p (<$0.01)")
        self.assertEqual(fx.fmt(0, 0.75), "0p ($0.00)")
        self.assertEqual(fx.fmt(None, 0.75), "unknown")

    def test_drafts_deleted_with_application_and_exported(self):
        app_id = self.create()
        conn = self.conn()
        ai.save_draft(conn, app_id, RESULT)
        conn.commit()
        from tracker import exports
        self.assertIn("claude_drafts", json.dumps(exports._full_records(conn)))
        self.client.post(f"/applications/{app_id}/trash")
        self.client.post(f"/applications/{app_id}/delete-forever")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ai_drafts").fetchone()[0], 0)

    def test_docx_is_a_valid_package(self):
        data = docx_writer.build("# Name\n\nPara one\ncontinues.\n\n- bullet <b>")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIn("word/document.xml", z.namelist())
            self.assertIn("&lt;b&gt;", z.read("word/document.xml").decode())

    def test_resume_docx_structure(self):
        resume = ("# Sam Example\n1 High St, Leeds LS1 1AA | sam@example.com\nPlatform Engineer | Kubernetes\n\n"
                  "## Experience\nInitech • software • Leeds\n\nLead Engineer • 2020 – Present\nRan the platform.\n"
                  "Platform work\n- Kubernetes: 40 clusters\n- Mentored [CONFIRM: how many] engineers\n\n"
                  "## Certifications\nCKA • CKAD")
        for look in docx_writer.TEMPLATES:
            with zipfile.ZipFile(io.BytesIO(docx_writer.build_resume(resume, look))) as z:
                doc = z.read("word/document.xml").decode()
                self.assertIn("word/footer1.xml", z.namelist())
                self.assertIn('<w:numFmt w:val="bullet"/>', z.read("word/numbering.xml").decode())
            self.assertIn('<w:pStyle w:val="Title"/>', doc)
            self.assertIn('<w:pStyle w:val="Subtitle"/></w:pPr><w:r><w:t xml:space="preserve">Platform Engineer | Kubernetes', doc)
            self.assertIn('<w:pStyle w:val="Employer"/>', doc)
            # Role on the left, dates on a right-aligned tab stop.
            self.assertRegex(doc, r'Heading2"/><w:tabs><w:tab w:val="right"[^>]*/></w:tabs></w:pPr>.*Lead Engineer.*<w:tab/>.*2020 – Present')
            self.assertIn('<w:pStyle w:val="Heading3"/></w:pPr><w:r><w:t xml:space="preserve">Platform work', doc)
            self.assertIn('<w:b/></w:rPr><w:t xml:space="preserve">Kubernetes: </w:t>', doc)
            self.assertIn('<w:highlight w:val="yellow"/></w:rPr><w:t xml:space="preserve">[CONFIRM: how many]', doc)
            # Outside Experience a '•' line stays a plain paragraph.
            self.assertIn('<w:pStyle w:val="BodyText"/></w:pPr><w:r><w:t xml:space="preserve">CKA • CKAD', doc)
        self.assertIn("<w:tbl>", zipfile.ZipFile(io.BytesIO(docx_writer.build_resume(resume, "sidebar"))).read("word/document.xml").decode())
        self.assertEqual(docx_writer.template("nonsense"), "modern")

    def test_letter_docx_structure(self):
        letter = "# Sam Example\nsam@example.com\n\nRe: Platform Engineer\n\nDear Hiring Manager,\n\nI run platforms.\n\nKind regards,\nSam Example"
        doc = zipfile.ZipFile(io.BytesIO(docx_writer.build_letter(letter, date=datetime.date(2026, 11, 7)))).read("word/document.xml").decode()
        for style, text in (("Date", "7 November 2026"), ("Subject", "Re: Platform Engineer"), ("BodyText", "I run platforms."),
                            ("Closing", "Kind regards,"), ("Signature", "Sam Example")):
            self.assertRegex(doc, f'{style}"/>[^<]*(<w:[a-z]+ [^>]*/>)*</w:pPr><w:r><w:t xml:space="preserve">{re.escape(text)}<')

    def test_word_template_setting(self):
        self.assertEqual(ai.word_template(self.conn()), "modern")
        self.client.post("/claude/word-template", data={"template": "sidebar"})
        self.assertEqual(ai.word_template(self.conn()), "sidebar")
        self.client.post("/claude/word-template", data={"template": "bogus"})
        self.assertEqual(ai.word_template(self.conn()), "sidebar")
        self.assertIn('value="sidebar" checked', self.client.get("/claude/").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
