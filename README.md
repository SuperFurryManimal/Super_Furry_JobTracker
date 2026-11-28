# Job Tracker

A private, local-only tracker for job applications. It runs on your own computer (Windows or Mac), opens in your browser and keeps everything in one folder. It has no accounts and no cloud. It goes online only when you ask it to: to fetch an advert from a link (it contacts only that job site), to scan your email, to refresh job search listings (it contacts only the job sites you've switched on), or to have Claude tailor your resume (it sends that one application and your resume to Anthropic's API). Once you've used Claude, it also checks the dollar-to-pound exchange rate once a week (from frankfurter.dev, which sends nothing about you).

For each role you apply to, it keeps:

- the role details and the advert link
- a full copy of the job description
- the status history, with dates
- every document you sent or received
- recruiter and hiring manager contacts

It also has a Today list of what needs doing, a drag-and-drop board, job search across UK job boards, email import from Gmail, Claude fit ratings with tailored CVs and cover letters, and 19 themes.

**Made for UK job hunting.** The job search covers UK job boards and UK-friendly remote roles, and leans towards IT jobs (you can change the search terms). Everything else works for any job, anywhere.

---

**New to this?** Read the illustrated [Getting Started guide (PDF)](docs/Job-Tracker-Getting-Started.pdf): installing on Windows and Mac, everyday use, and setting up Claude, step by step.

## Install

### Windows (no setup needed)

1. Download **Job-Tracker-Windows.zip** from the [Releases page](../../releases/latest).
2. Unzip it, and move the **Job Tracker** folder somewhere handy, such as Documents.
3. Double-click **Job Tracker.exe**. The first time, Windows may say "Windows protected your PC", because the app isn't signed with a paid certificate: click **More info**, then **Run anyway**.
4. A small window opens and Job Tracker appears in your browser. Keep that window open while you use the app; close it to stop.

Your data is kept in `%LOCALAPPDATA%\Job Tracker`, separate from the app, so updating is just replacing the folder with the new one.

### Mac

1. Download this repository (**Code → Download ZIP**) and unzip it, or `git clone` it.
2. Double-click **start.command**. The first time, macOS may block it: right-click it, choose **Open**, then **Open** again.
3. It sets itself up (a minute or two, the first time only) and opens Job Tracker in your browser. Keep the Terminal window open while you use the app.

It needs `python3`. If you don't have it, macOS offers to install the developer tools when you first run it; accept, then double-click **start.command** again.

Your data is kept in the `data/` folder next to the code.

Stuck? An AI coding assistant such as Claude Code can set it up for you: open it in this folder and ask it to get Job Tracker running.

### Windows from the source code

If you'd rather run the code than the .exe: install Python 3.9 or newer from [python.org](https://www.python.org/downloads/) (tick **Add python.exe to PATH**), download this repository, and double-click **start.bat**.

### For developers

```bash
make start      # sets up .venv on the first run, then starts at http://localhost:5151
make test       # the automated tests (temporary folders only, never your data)
```

- Different port: `PORT=8080 make start`. Without `make`: `.venv/bin/python app.py`.
- The terminal shows a "development server" warning. That's expected and harmless here, because the app only listens on your own machine (`127.0.0.1`) and can't be reached from other computers.

## Start automatically at login (Mac, optional)

```bash
make autostart-on       # starts now, and every time you log in
make autostart-off      # turn it off again
make autostart-status   # is it running?
make open               # open http://localhost:5151 in your browser
```

This installs a macOS LaunchAgent, `~/Library/LaunchAgents/local.job-tracker.plist`, which runs the app in the background. macOS restarts it if it ever crashes. Output goes to `logs/job-tracker.log`. Then just bookmark http://localhost:5151; no terminal needed.

- While autostart is on, don't also run `make start`: the port is already taken.
- If you move the project folder, or update the code, run `make autostart-on` again.

On Windows, to start it at login: press Win+R, type `shell:startup`, and put a shortcut to **Job Tracker.exe** in the folder that opens.

## Backup

Your whole app state is the **`data/` folder**. Back it up in one of two ways:

```bash
make backup                              # writes backups/job-tracker-backup-<date>.zip
make backup TO=~/Dropbox/job-backups     # …or anywhere you like
```

This is safe to run while the app is open, because it takes a consistent snapshot of the database.

You can also just copy or sync the data folder itself, for example with Time Machine, File History, iCloud Drive or Dropbox. Copy it while the app is stopped, so the database isn't mid-write.

You can also download the same zip from inside the app: **Export → Everything**.

**To restore:** stop the app, then unzip the backup into the data folder. You only need `tracker.db` and `attachments/`. Then start the app again.

## Moving to another computer

Copy the data folder across (on Windows, `%LOCALAPPDATA%\Job Tracker`; from source, `data/`), then start the app. From source, `make start` notices if the Python environment doesn't work on the new machine and rebuilds it.

Attachment paths are stored *relative to* the `data/` folder, so nothing breaks when the folder moves.

## How the data is organised

```
job-tracker/
├── data/                          ← EVERYTHING personal lives here. Back this up.
│   ├── tracker.db                 ← the database (SQLite): records, history, contacts, file list, Claude drafts
│   └── attachments/
│       ├── 0001-northwind-studio-senior-product-designer/
│       │   ├── 2026-11-11_CV_Northwind.pdf
│       │   └── 2026-11-11_Cover_letter_v2.docx
│       └── 0002-harbour-analytics-backend-engineer-python/
│           └── …
├── backups/                       ← zips made by `make backup` (if you use the default location)
└── (app code: app.py, tracker/, tests/, Makefile…)
```

- **One folder per application** in `attachments/`. The folder name starts with the record's number, then the company and job title, so you can find files without the app if you ever need to. Files are prefixed with the date you added them, and are never renamed or overwritten after that.
- **The database** holds the records. For each attachment it stores the label you gave it and its path *inside* `data/` (for example `attachments/0001-…/2026-11-11_CV.pdf`), never a full path like `/Users/you/…`.
- **The exports** are easy to read without the app:
  - **CSV** is a spreadsheet of all records, one row each. The status history, contacts and attachment list are each squashed into one cell.
  - **The zip** contains the database, all files, the CSV, and a `records.json` with everything (including Trash) in a readable nested format.

## Using it

- **New application**: use the button at the top right. Paste the *whole* job description, so you still have it if the advert is taken down. The app records the date you saved it.
- **Start from a link**: on the New application page, paste the advert's link and click **Fetch details**. The app fills in what it can find: job title, company, location, salary, closing date, source and the full job description. Check it over and save. If you've already saved that advert, it warns you. For one-click capture, drag the **+ Job Tracker** button on that page to your browser's bookmarks bar, then click it while you're looking at any advert.
  - **How it works:** the app downloads the advert page itself; only that job site is contacted. Most job sites embed tidy "structured data" for Google Jobs, and the app reads that first. If there isn't any, it falls back to the page's title and main text.
  - **Tested on:** Greenhouse, Lever, Ashby, Workable (`apply.workable.com/<company>/j/…` links), LinkedIn public job pages and Reed.
  - **Indeed** (and sometimes LinkedIn) blocks automated access. You get a clear message, the link is still saved, and you paste the description in by hand.
  - **Pages that need a login, or are built entirely by JavaScript** (some Workday sites, for example), may only give you the title.
- **Status**: change it on the application page. Every change is logged with a date and optional note, for example "Applied 12 Oct → Interview 24 Oct". You can backdate a change. You can remove a mistaken entry with the × that appears when you hover over it. When you first mark a record **Applied**, the app fills in the "date applied" automatically, unless you already set it.
- **Attachments**: drag files onto the drop area, or click "choose files". Give each one a label, such as "CV — tailored for X", then click Upload. You can also add *links*, such as a portfolio or a shared doc.
- **Previewing attachments**: click any attachment (or its **Preview** button) to read it in a window on the same page. Use ← → to move between attachments and Esc to close. ⌘-click opens it in its own tab.
  - **PDFs and images** are shown as they are.
  - **Text files** (`.txt`, `.md`, `.csv` and so on) are shown as text.
  - **Word `.docx`** is converted to a clean, readable page: headings, bold and italics, bullet lists, tables and links. It's for reading; exact layout and images aren't kept, so use Download to see the real document.
  - **Older Word `.doc`, `.rtf` and `.odt`** are converted with macOS's built-in `textutil` on a Mac. On Windows they show a Download button.
  - **Emails (`.eml`)**:
    - The preview shows the subject, sender, recipients, date and the formatted message.
    - Any files attached to the email are listed and can be opened or downloaded on their own, for example an offer letter PDF sent by email.
    - Remote images are blocked until you click **Load images**, so senders can't track when you read it.
    - Scripts in emails and `.html` files never run.
  - **Anything else** (Pages, Excel, zip files…) shows a Download button.
- **Search**: the search box looks through job title, company, job description and notes. It matches word beginnings, so `terra` finds "Terraform". It combines with the status, company and date filters.
- **Sorting**: click a column heading. Click again to reverse the order.
- **Archived** records are hidden from the default list. Choose "All incl. archived" in the status filter to see them.

### Job search

**Job search** (top menu) lists IT jobs from 14 sources across the UK, with **jobs near you first**, then remote roles, then elsewhere in the UK. Set where “near you” is under **Job search → Sources & keys → Your area**: the towns or cities to search around, a radius, and optionally more towns, counties or postcode areas (such as `BS` or `BA1`) that count as near.

- **Refresh listings** fetches new jobs. It takes about 10–20 seconds. Each source is fetched at most every 1–12 hours, depending on what that site asks for. Searching and filtering never go online: they work on what the last refresh stored.
- **Filters:** a keyword, where (near you, remote, anywhere in the UK), permanent or contract, and how recently it was posted.
- **Contract roles** show the day rate, and inside or outside IR35 when the advert says so.
- **The same job on several sites** appears once, with every site it was found on.
- **Track** adds a listing to your applications as **Saved**, and fetches the full advert when the site allows it. **×** hides a listing for good, and it won't come back on later refreshes.

**Setup (optional, but recommended):** on **Job search → Sources & keys**:

1. Add free API keys for **Reed** ([reed.co.uk/developers](https://www.reed.co.uk/developers/jobseeker)) and **Adzuna** ([developer.adzuna.com](https://developer.adzuna.com/)). These cover the big UK job boards around your area. The keys are stored in your computer's password store (Keychain on a Mac, Credential Manager on Windows).
2. For **Civil Service jobs** (HMRC, DWP and every other department): Civil Service Jobs blocks automated searches. Instead, save searches for your area on its website with email alerts on, connect your email under **Import from email**, then press **Read alert emails**.

**What it won't do:** Indeed, LinkedIn, Totaljobs, CWJobs and Glassdoor block automated access, and their terms forbid it, so the app doesn't fetch from them. The app identifies itself honestly to the sites it does fetch from, follows their robots.txt rules, and leaves a site alone for a day if it refuses.

### Import from email

**Import from email** (top menu) scans your recent email for job applications. It finds:

- **application confirmations**, which become new records set to **Applied**
- **interview invitations and rejections**, which update records you already have

Nothing changes until you've reviewed it.

**One-time setup (Gmail):**

1. Make sure 2-Step Verification is on for your Google account.
2. Create an **App Password** at https://myaccount.google.com/apppasswords. Name it "Job Tracker".
3. In the app, open **Import from email** and enter your address and the 16-letter code. The app checks it with Gmail, then stores it in your computer's password store (**Keychain** on a Mac, **Credential Manager** on Windows). It's never stored in `data/`, the database or exports.

**Each time:**

1. Choose how many days to look back (10 by default), then click **Scan email**.
2. Review what was found. Untick anything that's wrong, and fix the company or title if needed.
3. Click **Import ticked**.

**What import does:**

- **New records** use the email's date as the date applied. The app also opens the advert link from the email, if there is one, to fill in the location, salary and full job description.
- **Status updates** never move a record backwards. A rejection or interview email for a job confirmed in the same scan updates that new record.
- **Every email used** is attached to its record as an `.eml` file. Double-click it to open it in Mail.
- **Unticked emails are dismissed.** Neither those nor imported ones are suggested again.

**Good to know:**

- **Read-only:** it never marks anything as read, or moves, deletes or sends anything.
- **Direct connection:** it talks only to Gmail.
- **All Mail:** it searches Gmail's *All Mail*, so archived and labelled emails count too. It skips emails you sent yourself.
- **Accuracy:** emails from common hiring systems are recognised well. That includes Greenhouse, Lever, Workable, Ashby, Workday, SmartRecruiters, LinkedIn and Indeed. One-off emails from small companies or recruiters are hit-and-miss, which is why everything goes through the review screen.
- **To disconnect:** click **Disconnect** on the page. This also deletes the saved password from the password store. You can revoke the App Password in your Google account at any time.
- **Other email providers:** open "Not Gmail?" on the setup form and enter the provider's IMAP server.

### Tailor with Claude

Claude can compare a job description with your resume and write first drafts for you to finish.

**One-off setup:** click **Claude** in the top bar.
1. Paste an Anthropic API key from [platform.claude.com](https://platform.claude.com/settings/keys). It's stored in your computer's password store. The `ANTHROPIC_API_KEY` environment variable works too.
2. Add your **career documents**. You can add as many files as you like: your current resume, older versions, a LinkedIn profile export, a list of projects. Claude reads all of them together. PDFs are transcribed by Claude, at a small cost each; Word (.docx) and text files are read on your computer for free (on a Mac, Pages and RTF too). Open any document on the page to check or correct its text.
3. Optionally, paste a **master resume**. If there is one, Claude uses it as the starting point for each tailored resume and treats the documents as extra material. You can also add **background notes**: achievements, numbers and projects that aren't written down anywhere, plus preferences such as "UK English, two pages max".

**For each application:** save the job description, then click **Analyse & draft** in the *Tailor with Claude* section. It takes a minute or two. You get:
- a **fit rating and summary**
- **strengths**, each with the evidence for it, and **gaps** marked Essential or Desirable, each with a suggestion
- the **changes** it made to your resume, and **questions** to answer before sending
- a **tailored resume** and a **cover letter**, as editable text

Edit the drafts in place and click **Save edits**. When you're happy with them, click **Add both to Attachments (.docx)** to save them as Word documents in the record's attachments. Finish the formatting in Word. To keep the analysis itself (fit, strengths, gaps, changes and questions), click **Download analysis (.docx)** under it. Each run is kept, so you can re-run with different instructions (for example, "lead with the data work") and compare the results.

- **Caching:** your career documents, master resume and notes are the same in every request, so Anthropic keeps them for an hour after each run. The first run in an hour pays twice the normal rate to store them. Runs after that within the hour reuse them at a twentieth of the normal price, which roughly halves the cost of those runs. Editing your documents starts a fresh cache. Caching only pays if you run drafts close together. The **Caching** panel on the Claude page shows whether it has saved or cost you money so far, and suggests turning it off if it's costing more. You can set it to 1 hour, 5 minutes or off.
- **Nothing is made up on purpose:** Claude is told to use only facts from your resume and notes. Where a stronger claim needs a fact it doesn't have, it writes `[CONFIRM: …]`. Search for `CONFIRM` before you send anything.
- **What's sent:** your master resume, the text of your career documents, your background notes, and that application's title, company, location, salary, job description, notes, and contact names and roles. Nothing is sent until you click the button.
- **Cost:** each run is billed in US dollars to your Anthropic account, from credit you add in the Console. The app shows costs in pounds with dollars alongside, e.g. "18p ($0.22)". It uses the European Central Bank's rate, checked weekly, and your card's rate may differ slightly. Each draft shows roughly what it cost, worked out from the token counts Anthropic reports. The Claude page shows this month's total, the all-time total and recent requests, including failed ones, because those can still be charged. These are estimates based on list prices (`PRICES` in `tracker/ai.py`); the Console's Usage page is the exact record.

### What the stats mean

| Stat | Meaning |
|---|---|
| Total | All applications not in the Trash |
| Applied this month | "Date applied" falls in the current calendar month |
| Active | Current status is Applied, Screening, Interview or Offer |
| Reached interview | Has *ever* had an Interview status, even if later rejected |
| Offers | Has ever had an Offer status |
| Rejections | Current status is Rejected |

### Nothing is lost by accident

- **Move to Trash** hides an application but keeps everything. You can restore it from the **Trash** page.
- **Delete forever** only exists inside the Trash, and asks for confirmation. It is the only action that removes files from disk.
- **Removing an attachment** hides it from the record, but the file stays on disk. You can restore it from "removed attachments" at the bottom of the Attachments section.
- Deleting a *contact* is permanent, but it asks first.

## Example records

The first time you start the app, it adds four example applications (marked `example`), so you can see how it looks. To remove them, either:

- click **Remove examples** on the main page, or
- run `make clear-examples`.

This only ever touches the example records. To bring them back, run `make seed`.

To start completely empty instead, run `.venv/bin/python app.py --no-seed` the very first time.

## Other commands

```bash
make test             # automated end-to-end test (uses a temporary folder, never your data)
```

To use a data folder somewhere else, for example inside a synced folder:

```bash
JOBTRACKER_DATA=~/Dropbox/job-tracker-data make start
```

## Decisions made (and why)

- **Python + Flask + SQLite.** Flask, the Anthropic SDK and `keyring` (for the system password store) are the only dependencies. There's no build step and no JavaScript framework: pages are plain HTML templates, with a small script for drag-and-drop and copy-link. Everything works without that script except drag-and-drop and the copy button.
- **Port 5151**, because macOS uses port 5000 for AirPlay.
- **Search** uses SQLite's built-in full-text index (FTS5), which updates automatically when you edit a record.
- **Status** is changed from the application page, not the edit form, so that every change is logged.
- **Any file type can be attached.** Only PDFs, plain text and images open in the browser; everything else downloads. This means an attached HTML or SVG file can't run inside the app.
- **Uploads are limited to 500 MB per upload.**
- **Dates** use your computer's local time.
- **Claude** (`anthropic` SDK, model Claude Opus 5.5 at high effort) returns one structured JSON reply holding the analysis and both drafts, so the page always gets every part. If Claude's safety filter declines a request, the API retries it on a fallback model. The SDK is pinned to 0.125.0 because it's the newest release that supports the Python 3.9 built into macOS.
- **The Windows app** is built by PyInstaller on GitHub Actions (`.github/workflows/build.yml`), which also runs the tests on Windows, Mac and Linux. It's a folder rather than a single .exe, because single-file builds unpack themselves on every start and are more often flagged by antivirus software.

## Code layout

| File | What it does |
|---|---|
| `app.py` | Starts the web server (`make start`) |
| `launcher.py` | Double-click start: picks a free port and opens your browser (used by the .exe and the start scripts) |
| `packaging/` | The PyInstaller recipe, icon and the note that goes in the Windows zip |
| `tracker/web.py` | The pages and buttons (HTTP routes) |
| `tracker/records.py` | Applications: create, edit, status history, filters, search, stats |
| `tracker/attachments.py` | Saving and finding files on disk |
| `tracker/contacts.py` | Contacts |
| `tracker/importer.py` | "Start from a link": fetching an advert and pulling out its details |
| `tracker/previews.py` | Previewing attachments in the app: Word conversion, email rendering, sandboxing |
| `tracker/mailbox.py` | Reading recent email over IMAP (read-only) |
| `tracker/email_parse.py` | Recognising confirmation / interview / rejection emails and pulling out company, title and link |
| `tracker/email_import.py` | Scan → review → import: matching emails to records and applying what you tick |
| `tracker/search/` | Job search: `sources.py` (one adapter per site), `listing.py` (area, perm/contract, IT-role and duplicate rules), `http.py` (polite fetching), `alerts.py` (Civil Service Jobs alert emails), `__init__.py` (refresh, store, track) |
| `tracker/web_search.py` | Job search pages |
| `tracker/ai.py`, `tracker/web_ai.py` | Tailor with Claude: master resume, the prompt and API call, saved drafts |
| `tracker/docx_writer.py` | Turns a draft into a simple Word document |
| `tracker/fx.py` | Weekly USD→GBP exchange rate for showing costs in pounds |
| `tracker/keychain.py`, `tracker/settings.py` | Saved passwords and API keys (the system password store, via `keyring`), and app preferences |
| `tracker/exports.py` | CSV and zip export |
| `tracker/backup.py` | `make backup` |
| `tracker/seed.py` | Example records |
| `tracker/migrations/` | Database tables. Each numbered file runs once, so older databases upgrade automatically |
| `tracker/templates/`, `tracker/static/` | HTML, CSS and JS |

## Building the Windows app yourself

GitHub builds it on every push (see the **Actions** tab; the zip is under each run's Artifacts) and publishes it as a Release when you push a tag such as `v1.0.0`. To build it by hand on a Windows PC with Python installed:

```bat
py -m venv .venv
.venv\Scripts\pip install -r requirements-build.txt
.venv\Scripts\pyinstaller packaging\job-tracker.spec
```

The app is then in `dist\Job Tracker\`. The same command on a Mac builds a Mac version, for testing.

## Credits

The Claude mark in the top bar is from [@lobehub/icons](https://github.com/lobehub/lobe-icons) (MIT).

## Licence

MIT: see [LICENSE](LICENSE). The Claude mark is under its own MIT licence (see Credits).
