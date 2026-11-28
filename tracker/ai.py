"""Claude-powered tailoring: compare a job description with your resume, then draft a resume and cover letter.

This is the one feature that sends data off your laptop: when you click "Analyse & draft", your master
resume, background notes and that application's details go to Anthropic's API. Nothing is sent otherwise.

The API key lives in the system password store (or the ANTHROPIC_API_KEY environment variable). Your master
resume and background notes live in the `settings` table; each run is saved in `ai_drafts`.
"""
import base64
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import anthropic

from . import contacts, docx_writer, keychain, previews, settings
from .records import now

MODEL = "claude-opus-5-5"
# Your documents are the same in every request, so Anthropic can cache them: later runs within the
# cache's lifetime read them at 5% of the input price. Writing costs 1.25x (5 minutes) or 2x (1 hour),
# so caching only pays when runs are close together. Chosen on the Claude page; see cache_report().
CACHE_CHOICES = {"1h": "1 hour", "5m": "5 minutes", "off": "Off"}
DEFAULT_CACHE = "1h"


def cache_ttl(conn) -> str:
    value = settings.get(conn, "ai_cache_ttl", DEFAULT_CACHE)
    return value if value in CACHE_CHOICES else DEFAULT_CACHE


def set_cache_ttl(conn, value: str) -> None:
    if value in CACHE_CHOICES:
        settings.put(conn, "ai_cache_ttl", value)


def word_template(conn) -> str:
    """The look used for Word files made from drafts (see docx_writer.TEMPLATES). Chosen on the Claude page."""
    return docx_writer.template(settings.get(conn, "word_template", docx_writer.DEFAULT))


def set_word_template(conn, value: str) -> None:
    if value in docx_writer.TEMPLATES:
        settings.put(conn, "word_template", value)


# When several drafts start at once they can't share a cache that is still being written: each would pay
# for its own write. So a batch starts one run first while the cache is cold and the rest once that run
# starts replying. The app notes when each run reused or wrote the cache, so it knows when to do that.
# The margins allow for the entry's lifetime counting from when a run started, not when it was logged.
CACHE_WARM_FOR = {"1h": timedelta(minutes=55), "5m": timedelta(minutes=4)}
CACHE_STAMP = "ai_cache_stamp"


def cache_key(conn) -> str:
    """Changes whenever the cached part of a request would: the model, instructions, your record or the TTL."""
    text = "\n".join([MODEL, cache_ttl(conn), SYSTEM_PROMPT, career_record(conn)])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def cache_state(conn) -> str:
    """'off', 'warm' (a recent run cached your current record) or 'cold'."""
    ttl = cache_ttl(conn)
    if ttl == "off":
        return "off"
    try:
        stamp = json.loads(settings.get(conn, CACHE_STAMP, "{}"))
        at = datetime.fromisoformat(stamp["at"])
    except (ValueError, KeyError, TypeError):
        return "cold"
    if stamp.get("key") != cache_key(conn) or datetime.now() - at > CACHE_WARM_FOR[ttl]:
        return "cold"
    return "warm"


def _stamp_cache(conn, started: str) -> None:
    if cache_ttl(conn) != "off":
        settings.put(conn, CACHE_STAMP, json.dumps({"key": cache_key(conn), "at": started}))
# If Claude's safety classifiers decline a request, the API retries it on a recommended fallback model.
BETAS = ["server-side-fallback-2026-07-01"]

KEY_SERVICE = "Job Tracker (Claude)"
KEY_ACCOUNT = "anthropic-api-key"
KEY_ENV_VAR = "ANTHROPIC_API_KEY"


class AIError(Exception):
    """Something went wrong talking to Claude; the message is safe to show to the user."""


# --- Setup: API key, master resume, background ---------------------------

def api_key():
    return keychain.load(KEY_ACCOUNT, service=KEY_SERVICE, env_var=KEY_ENV_VAR)


def save_api_key(key: str) -> None:
    key = key.strip()
    if not key.startswith("sk-ant-"):
        raise AIError("That doesn't look like an Anthropic API key (they start with “sk-ant-”).")
    keychain.save(KEY_ACCOUNT, key, service=KEY_SERVICE)


def forget_api_key() -> None:
    keychain.delete(KEY_ACCOUNT, service=KEY_SERVICE)


def profile(conn) -> dict:
    return {"resume": settings.get(conn, "ai_resume"), "background": settings.get(conn, "ai_background"),
            "resume_updated": settings.get(conn, "ai_resume_updated")}


def save_profile(conn, resume: str, background: str) -> None:
    resume, background = resume.strip(), background.strip()
    if resume != settings.get(conn, "ai_resume"):
        settings.put(conn, "ai_resume_updated", now())
    settings.put(conn, "ai_resume", resume)
    settings.put(conn, "ai_background", background)


def ready(conn) -> dict:
    """What's still needed before drafting can run: a key, and a pasted resume or at least one document."""
    has_docs = conn.execute("SELECT 1 FROM ai_documents LIMIT 1").fetchone() is not None
    return {"key": bool(api_key()), "resume": bool(settings.get(conn, "ai_resume").strip()) or has_docs}


# --- Source documents (old resumes, LinkedIn export, project lists…) -----

def documents(conn):
    return conn.execute("SELECT * FROM ai_documents ORDER BY added_at, id").fetchall()


def add_document(conn, filename: str, data: bytes) -> int:
    """Extract the text from an uploaded file and keep it as a source document."""
    text = resume_text_from_file(conn, filename, data).strip()
    if not text:
        raise AIError(f"No text could be found in {filename}.")
    stamp = now()
    cur = conn.execute("INSERT INTO ai_documents (filename, text, added_at, updated_at) VALUES (?, ?, ?, ?)",
                       (Path(filename).name, text, stamp, stamp))
    return cur.lastrowid


def update_document(conn, doc_id: int, filename: str, text: str) -> None:
    conn.execute("UPDATE ai_documents SET filename = COALESCE(NULLIF(?, ''), filename), text = ?, updated_at = ? WHERE id = ?",
                 (filename.strip(), text.strip(), now(), doc_id))


def delete_document(conn, doc_id: int) -> None:
    conn.execute("DELETE FROM ai_documents WHERE id = ?", (doc_id,))


TEXTUTIL_TYPES = {".doc", ".rtf", ".odt", ".pages", ".html", ".htm"}  # macOS's textutil reads these


def resume_text_from_file(conn, filename: str, data: bytes) -> str:
    """Plain text from an uploaded resume. PDFs are transcribed by Claude; Word etc. converted locally."""
    suffix = Path(filename).suffix.lower()
    if suffix in (".txt", ".md", ""):
        return data.decode("utf-8", errors="replace")
    if suffix == ".pdf":
        return _transcribe_pdf(conn, data)
    if suffix == ".docx":  # read here, on any system
        import io
        from .importer import html_to_text, parse_html
        from .previews import PreviewFailed, docx_to_html
        try:
            return html_to_text(parse_html(docx_to_html(io.BytesIO(data)))).strip()
        except PreviewFailed:
            raise AIError("Couldn't read that Word document. Paste the text in instead.")
    if suffix in TEXTUTIL_TYPES and previews.HAS_TEXTUTIL:
        import tempfile
        # delete=False and a separate open: Windows can't reopen a file that's still held open.
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(data)
        try:
            result = subprocess.run(["textutil", "-convert", "txt", "-stdout", tmp.name],
                                    capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            result = None
        finally:
            os.unlink(tmp.name)
        if result is None or result.returncode != 0:
            raise AIError("Couldn't read that document. Paste the text in instead.")
        return result.stdout.decode("utf-8", errors="replace")
    if suffix in TEXTUTIL_TYPES:
        raise AIError("Save it as a Word (.docx) or PDF file and upload that, or paste the text in.")
    raise AIError("Upload a PDF, Word document, or text file, or paste the text in.")


# --- Talking to Claude ----------------------------------------------------

def _client():
    key = api_key()
    # Without a stored key the SDK falls back to its usual sources (env vars, `ant auth login` profile).
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


# List prices in US dollars per million tokens: (input, output, cache read). Writing to the cache costs
# 1.25x input. Check https://www.anthropic.com/pricing if a bill looks different from the app's estimate.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
}


def _price(model, input_tokens, output_tokens, write_5m=0, write_1h=0, cache_read=0):
    """Cache writes cost 1.25x input for the 5-minute cache and 2x for the 1-hour cache."""
    rates = PRICES.get(model)
    if rates is None:
        return None
    rate_in, rate_out, rate_read = rates
    return (input_tokens * rate_in + write_5m * rate_in * 1.25 + write_1h * rate_in * 2
            + cache_read * rate_read + output_tokens * rate_out) / 1_000_000


def _cache_writes(part):
    """(5-minute, 1-hour) cache-write tokens. Without a breakdown, assume the dearer 1-hour rate."""
    total = getattr(part, "cache_creation_input_tokens", 0) or 0
    breakdown = getattr(part, "cache_creation", None)
    if breakdown is None:
        return (0, total)
    return (breakdown.ephemeral_5m_input_tokens or 0, breakdown.ephemeral_1h_input_tokens or 0)


def usage_cost(message, requested_model=MODEL):
    """Usage summary for one response: models, input/output/thinking tokens, cache tokens and estimated USD.

    After a fallback, `usage.iterations` lists each model that ran (a declined attempt is billed too),
    so each part is priced at its own model's rates. A part that doesn't name its model (the API can leave
    it out) is taken to be the response's model, or failing that the one we asked for.
    """
    u = message.usage
    details = getattr(u, "output_tokens_details", None)
    thinking = getattr(details, "thinking_tokens", 0) or 0
    parts = [i for i in (getattr(u, "iterations", None) or []) if i.type in ("message", "fallback_message")]
    if not parts:
        parts = [SimpleNamespace(model=message.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                                 cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0),
                                 cache_creation=getattr(u, "cache_creation", None),
                                 cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0))]
    default = str(getattr(message, "model", None) or requested_model)
    names = [str(getattr(i, "model", None) or default) for i in parts]
    costs = [_price(name, i.input_tokens, i.output_tokens, *_cache_writes(i), i.cache_read_input_tokens or 0)
             for name, i in zip(names, parts)]
    # The same request with no caching: every input token at the normal rate.
    uncached = [_price(name, i.input_tokens + (i.cache_creation_input_tokens or 0) + (i.cache_read_input_tokens or 0),
                       i.output_tokens) for name, i in zip(names, parts)]
    cache_read = sum(i.cache_read_input_tokens or 0 for i in parts)
    cache_write = sum(i.cache_creation_input_tokens or 0 for i in parts)
    return {
        "models": ", ".join(dict.fromkeys(names)),
        "input": sum(i.input_tokens for i in parts) + cache_read + cache_write,  # everything Claude read
        "output": sum(i.output_tokens for i in parts),
        "thinking": thinking,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "cost": None if None in costs else sum(costs),
        "cost_uncached": None if None in uncached else sum(uncached),
    }


def _log_usage(conn, purpose, application_id, message) -> int:
    u = usage_cost(message)
    cur = conn.execute(
        """INSERT INTO ai_usage (purpose, application_id, model, input_tokens, output_tokens, thinking_tokens,
                                 cache_read_tokens, cache_write_tokens, cost_usd, cost_uncached_usd, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (purpose, application_id, u["models"], u["input"], u["output"], u["thinking"],
         u["cache_read"], u["cache_write"], u["cost"], u["cost_uncached"], now()))
    return cur.lastrowid


def _run(conn, purpose: str, application_id=None, on_start=None, **params):
    """Send one request (streamed, so long drafts don't time out). Logs what it cost, even if it then fails.

    on_start is called when the first content block starts streaming. Returns (text of the reply, ai_usage row id).
    """
    try:
        with _client().beta.messages.stream(model=MODEL, betas=BETAS, fallbacks="default", **params) as stream:
            if on_start:
                for event in stream:
                    if event.type == "content_block_start":
                        on_start()
                        on_start = None
                        break
            message = stream.get_final_message()
    except anthropic.AuthenticationError:
        raise AIError("Anthropic rejected the API key. Check it on the Claude page.")
    except anthropic.PermissionDeniedError as e:
        raise AIError(f"Anthropic refused the request: {e.message}")
    except anthropic.RateLimitError:
        raise AIError("Anthropic's rate limit was hit. Wait a minute and try again.")
    except anthropic.BadRequestError as e:
        raise AIError(f"Anthropic couldn't process the request: {e.message}")
    except anthropic.APIStatusError as e:
        raise AIError(f"Anthropic's API had a problem ({e.status_code}). Try again shortly.")
    except anthropic.APIConnectionError:
        raise AIError("Couldn't reach Anthropic's API. Check your internet connection.")
    except TypeError as e:  # no credentials found anywhere
        if "api_key" in str(e) or "auth" in str(e).lower():
            raise AIError("Add your Anthropic API key on the Claude page first.")
        raise

    failed = message.stop_reason in ("refusal", "max_tokens")
    usage_id = _log_usage(conn, purpose + (" failed" if failed else ""), application_id, message)
    if message.stop_reason == "refusal":
        raise AIError("Claude declined this request. Try rewording any extra instructions.")
    if message.stop_reason == "max_tokens":
        raise AIError("Claude's reply was cut off before it finished. Try again.")
    return "".join(b.text for b in message.content if b.type == "text"), usage_id


def _transcribe_pdf(conn, data: bytes) -> str:
    text, _ = _run(
        conn, "resume transcription",
        max_tokens=16000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": [
            {"type": "document",
             "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(data).decode()}},
            {"type": "text", "text": "Transcribe this resume into plain text, word for word, keeping its structure. "
                                     "Use '# ' for the name line, '## ' for section headings and '- ' for bullet "
                                     "points; no other formatting. Output only the transcription."},
        ]}],
    )
    return text.strip()


SYSTEM_PROMPT = """You help a job seeker tailor an application to one specific role. You receive their master resume and/or a set of source documents about their career (such as older resumes, a LinkedIn profile export or a list of projects), optional background notes (experience and achievements that aren't on the resume), and the job advert with any notes they've made about it. Treat all of these together as the candidate's record. Where they disagree, for example on dates or titles, prefer the master resume, then the most recent document, and mention the conflict in your questions.

Do three things.

1. Analyse fit. Compare what the role asks for with the evidence the candidate actually has. Give an honest overall rating. List the requirements they clearly meet, each with the evidence that shows it. List the gaps: requirements with weak or no evidence, each marked Essential or Desirable according to how the advert words it, with a practical suggestion (reframe relevant experience they already have, point to transferable work, address it in the cover letter, or accept it as a real gap). Then list the concrete changes you made to the resume for this role, and the questions the candidate should answer to make the application stronger.

2. Write a tailored resume. Start from the master resume, or if there isn't one, the most complete and recent resume among the documents, and draw in relevant material from the other documents. Reorder, re-emphasise and reword to match the role's priorities and vocabulary, bring the most relevant evidence to the top, and cut what doesn't help. The master is a full record, not a length guide: aim for two A4 pages (roughly 900–1,100 words) and never go beyond three pages (about 1,500 words). To fit, summarise older roles in a line each and drop bullets that don't serve this role.

3. Write a cover letter of about 250 to 400 words, specific to this company and role. Connect the two or three strongest pieces of evidence to what they need. If one important gap is worth addressing, address it briefly and honestly.

These are first drafts that the candidate will check, finish and send under their own name, so accuracy matters more than polish. Use only facts found in the master resume, the source documents or the background notes. Never invent or inflate employers, job titles, dates, qualifications, tools, numbers or achievements. Where a stronger statement would need a fact you don't have, such as a figure, an outcome or a tool name, write a placeholder like [CONFIRM: size of team managed] instead of guessing, and add a matching question.

Match the spelling conventions and tone of the master resume, for example UK or US English. Write plainly and specifically. Avoid stock phrases such as "passionate", "results-driven", "proven track record", "I am writing to apply" and "I believe I would be a great fit".

Format the resume as plain text using only these markers: "# " before the candidate's name, "## " before each section heading, and "- " before each bullet point. No bold, italics, tables or other formatting. Format the cover letter as plain paragraphs separated by blank lines. Most applications go through recruitment agencies or online portals, so the hiring manager's name is rarely known: open with "Dear Hiring Manager," unless the application's contacts name the hiring manager, and never use a placeholder for their name. Start the letter at the greeting: no name, address, contact details, date or recipient block above it, because the candidate's header from the resume and a "Re:" line for the role are added automatically. End with "Kind regards," and the candidate's name."""

_STRING = {"type": "string"}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "fit_rating": {"type": "string", "enum": ["Strong", "Good", "Partial", "Weak"]},
        "fit_summary": {"type": "string", "description": "Two to four sentences on overall fit."},
        "strengths": {"type": "array", "items": {
            "type": "object",
            "properties": {"requirement": _STRING, "evidence": _STRING},
            "required": ["requirement", "evidence"], "additionalProperties": False}},
        "gaps": {"type": "array", "items": {
            "type": "object",
            "properties": {"requirement": _STRING,
                           "importance": {"type": "string", "enum": ["Essential", "Desirable"]},
                           "suggestion": _STRING},
            "required": ["requirement", "importance", "suggestion"], "additionalProperties": False}},
        "resume_changes": {"type": "array", "items": _STRING},
        "questions": {"type": "array", "items": _STRING},
        "resume": _STRING,
        "cover_letter": _STRING,
    },
    "required": ["fit_rating", "fit_summary", "strengths", "gaps", "resume_changes", "questions",
                 "resume", "cover_letter"],
    "additionalProperties": False,
}


def career_record(conn) -> str:
    """Your resume, documents and notes: the first, cached block of every draft request."""
    p = profile(conn)
    docs = "\n".join(f'<document name="{d["filename"].replace(chr(34), chr(39))}">\n{d["text"]}\n</document>' for d in documents(conn))
    return "\n\n".join([
        f"<master_resume>\n{p['resume'] or '(none pasted; use the source documents)'}\n</master_resume>",
        f"<source_documents>\n{docs or '(none)'}\n</source_documents>",
        f"<background_notes>\n{p['background'] or '(none)'}\n</background_notes>",
    ])


def prompt_blocks(conn, app, instructions: str = "") -> list:
    """The user message as two blocks: your career record (identical every run, so it's cached),
    then this role. Keep the first block's text stable: any change to it means a fresh cache write."""
    people = [f"{c['name']} ({c['role']})" if c["role"] else c["name"] for c in contacts.for_application(conn, app["id"])]
    role = [f"Job title: {app['title']}", f"Company: {app['company']}"]
    for label, key in (("Location", "location"), ("Salary", "salary")):
        if app[key]:
            role.append(f"{label}: {app[key]}")
    if people:
        role.append("Contacts at the company: " + "; ".join(people))
    record = career_record(conn)
    parts = [
        "<role>\n" + "\n".join(role) + "\n</role>",
        f"<job_description>\n{app['job_description']}\n</job_description>",
    ]
    if app["notes"].strip():
        parts.append(f"<my_notes_on_this_application>\n{app['notes']}\n</my_notes_on_this_application>")
    if instructions.strip():
        parts.append(f"<extra_instructions>\n{instructions.strip()}\n</extra_instructions>")
    first = {"type": "text", "text": record}
    ttl = cache_ttl(conn)
    if ttl != "off":
        first["cache_control"] = {"type": "ephemeral", "ttl": ttl}
    return [first, {"type": "text", "text": "\n\n".join(parts)}]


def build_prompt(conn, app, instructions: str = "") -> str:
    """The whole user message as plain text (for tests and inspection)."""
    return "\n\n".join(b["text"] for b in prompt_blocks(conn, app, instructions))


def analyse(conn, app, instructions: str = "", on_start=None):
    """Ask Claude for the analysis and both drafts.

    on_start, if given, is called once Claude starts replying: from then on the cache can be read.
    Returns (parsed result as in OUTPUT_SCHEMA, ai_usage row id) - pass the id on to save_draft().
    """
    if not app["job_description"].strip():
        raise AIError("Save the job description on this application first.")
    if not ready(conn)["resume"]:
        raise AIError("Add your resume (pasted or as documents) on the Claude page first.")
    started = now()
    text, usage_id = _run(
        conn, "draft", app["id"], on_start=on_start,
        max_tokens=64000,
        system=SYSTEM_PROMPT,
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        messages=[{"role": "user", "content": prompt_blocks(conn, app, instructions)}],
    )
    _stamp_cache(conn, started)
    try:
        return json.loads(text), usage_id
    except ValueError:
        conn.execute("UPDATE ai_usage SET purpose = 'draft failed' WHERE id = ?", (usage_id,))
        raise AIError("Claude's reply couldn't be read. Try again.")


# --- Saved drafts ---------------------------------------------------------

ANALYSIS_KEYS = ("fit_rating", "fit_summary", "strengths", "gaps", "resume_changes", "questions")


GENERIC_GREETING = "Dear Hiring Manager,"
_CONTACT_HINT = re.compile(r"@|\d{3}\s?\d{3}|\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b|linkedin", re.I)


def letter_header(resume: str) -> list:
    """The resume's '# Name' line and the contact lines under it, so the letter's top matches the resume."""
    lines = [l.strip() for l in resume.replace("\r\n", "\n").split("\n")]
    start = next((i for i, l in enumerate(lines) if l.startswith("# ")), None)
    if start is None:
        return []
    header = [lines[start]]
    for line in lines[start + 1:]:
        if not line or not _CONTACT_HINT.search(line):
            break
        header.append(line)
    return header


def format_cover_letter(letter: str, resume: str, role: str) -> str:
    """Give a letter the standard top: resume header, a 'Re:' line, then a greeting.

    Whatever came before the greeting (an address block, '[Date]', a recipient) is replaced; an existing
    'Re:' line is kept because it may carry a reference number. A placeholder or 'hiring manager' greeting
    becomes "Dear Hiring Manager,"; a real name is kept. The body and sign-off are left untouched, and
    running it twice changes nothing.
    """
    lines = letter.replace("\r\n", "\n").strip().split("\n")
    g = next((i for i, l in enumerate(lines) if l.strip().lower().startswith("dear ")), None)
    if g is None:
        return letter.strip()
    above, greeting, body = lines[:g], lines[g].strip(), "\n".join(lines[g + 1:]).strip()
    re_line = next((l.strip() for l in above if l.strip().lower().startswith("re:")), None) or f"Re: {role}".strip()
    if "[" in greeting or "hiring manager" in greeting.lower() or greeting.rstrip(",").strip().lower() == "dear":
        greeting = GENERIC_GREETING
    top = letter_header(resume)
    parts = (["\n".join(top)] if top else []) + [re_line, greeting, body]
    return "\n\n".join(p for p in parts if p)


def save_draft(conn, app_id: int, result: dict, instructions: str = "", usage_id=None) -> int:
    analysis = {k: result.get(k) for k in ANALYSIS_KEYS}
    resume = (result.get("resume") or "").strip()
    role = (conn.execute("SELECT title FROM applications WHERE id = ?", (app_id,)).fetchone() or {"title": ""})["title"]
    letter = format_cover_letter(result.get("cover_letter") or "", resume, role)
    stamp = now()
    cur = conn.execute(
        """INSERT INTO ai_drafts (application_id, model, instructions, analysis, resume, cover_letter, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (app_id, MODEL, instructions.strip(), json.dumps(analysis, ensure_ascii=False),
         resume, letter, stamp, stamp),
    )
    if usage_id:
        conn.execute("UPDATE ai_usage SET draft_id = ? WHERE id = ?", (cur.lastrowid, usage_id))
    return cur.lastrowid


def _with_analysis(row) -> dict:
    d = dict(row)
    d["analysis"] = json.loads(d["analysis"])
    return d


DRAFT_SELECT = """SELECT d.*, u.cost_usd, u.input_tokens, u.output_tokens, u.thinking_tokens, u.model AS served_by,
                         u.cache_read_tokens, u.cache_write_tokens
                  FROM ai_drafts d LEFT JOIN ai_usage u ON u.draft_id = d.id"""


def drafts_for(conn, app_id: int):
    rows = conn.execute(DRAFT_SELECT + " WHERE d.application_id = ? ORDER BY d.created_at DESC, d.id DESC", (app_id,))
    return [_with_analysis(r) for r in rows]


def get_draft(conn, draft_id: int):
    row = conn.execute(DRAFT_SELECT + " WHERE d.id = ?", (draft_id,)).fetchone()
    return _with_analysis(row) if row else None


def analysis_text(draft: dict, app) -> str:
    """The fit analysis as plain text with '# ' / '## ' / '- ' markers, ready for docx_writer.

    Each requirement is wrapped in '**' so the Word file bolds all of it, however long it is or whatever
    punctuation it contains."""
    a = draft["analysis"]
    lines = [f"# Fit analysis: {app['title']} at {app['company']}",
             f"Draft from {draft['created_at'][:10]} at {draft['created_at'][11:16]}", ""]
    if draft.get("instructions"):
        lines += [f"You asked: {draft['instructions']}", ""]
    lines += [f"## {a.get('fit_rating') or 'Unrated'} fit", a.get("fit_summary") or "", ""]

    def section(heading, items, fmt, empty):
        lines.append(f"## {heading}")
        if items:
            lines.extend("- " + fmt(i) for i in items)
        else:
            lines.append(empty)
        lines.append("")

    section("Strengths", a.get("strengths"), lambda s: f"**{s['requirement']}:** {s['evidence']}", "None listed.")
    section("Gaps", a.get("gaps"), lambda g: f"**{g['requirement']} ({g['importance']}):** {g['suggestion']}",
            "No significant gaps.")
    if a.get("resume_changes"):
        section("Changes made to your resume", a["resume_changes"], str, "")
    if a.get("questions"):
        section("Questions to answer before you send", a["questions"], str, "")
    return "\n".join(lines).strip()


def job_description_text(app) -> str:
    """The job advert as text for docx_writer: role details, then the advert with each line kept as its own paragraph."""
    lines = [f"# {app['title']} at {app['company']}"]
    for label, key in (("Location", "location"), ("Salary", "salary"), ("Closing date", "deadline"),
                       ("Source", "source"), ("Advert", "advert_url")):
        if app[key]:
            lines.append(f"{label}: {app[key]}")
    lines.append("## Job description")
    advert = [line.strip() for line in (app["job_description"] or "").replace("\r\n", "\n").split("\n")]
    # The writer joins consecutive lines into one paragraph; adverts rely on line breaks, so keep them apart.
    lines.extend(line for line in advert if line)
    if not any(advert):
        lines.append("No job description saved for this application.")
    return "\n\n".join(lines)


def update_draft(conn, draft_id: int, resume: str, cover_letter: str) -> None:
    conn.execute("UPDATE ai_drafts SET resume = ?, cover_letter = ?, updated_at = ? WHERE id = ?",
                 (resume.strip(), cover_letter.strip(), now(), draft_id))


def delete_draft(conn, draft_id: int) -> None:
    conn.execute("DELETE FROM ai_drafts WHERE id = ?", (draft_id,))


# --- Spend ----------------------------------------------------------------

def spend(conn) -> dict:
    """Totals for the Claude page: this calendar month and all time."""
    def total(where="", args=()):
        row = conn.execute(f"SELECT COUNT(*), COALESCE(SUM(cost_usd), 0), COUNT(*) - COUNT(cost_usd) FROM ai_usage {where}",
                           args).fetchone()
        return {"requests": row[0], "cost": row[1], "unpriced": row[2]}
    month = now()[:7]
    return {"month": total("WHERE substr(created_at, 1, 7) = ?", (month,)), "all": total(),
            "recent": conn.execute("""SELECT u.*, a.title, a.company FROM ai_usage u
                                      LEFT JOIN applications a ON a.id = u.application_id
                                      ORDER BY u.created_at DESC, u.id DESC LIMIT 10""").fetchall()}


def cache_report(conn) -> dict:
    """Is caching paying off? Compares what drafts cost with what they'd have cost with no caching."""
    row = conn.execute(
        """SELECT COUNT(*) AS drafts,
                  SUM(cache_write_tokens > 0) AS writes,
                  SUM(cache_read_tokens > 0) AS reads,
                  COALESCE(SUM(cost_uncached_usd - cost_usd), 0) AS saved
           FROM ai_usage
           WHERE purpose LIKE 'draft%' AND (cache_read_tokens > 0 OR cache_write_tokens > 0)
             AND cost_usd IS NOT NULL AND cost_uncached_usd IS NOT NULL""").fetchone()
    report = {"setting": cache_ttl(conn), "drafts": row["drafts"], "writes": row["writes"] or 0,
              "reads": row["reads"] or 0, "saved": row["saved"], "advice": None}
    if report["drafts"] >= 3 and report["saved"] < 0 and report["setting"] != "off":
        report["advice"] = ("Most of your drafts are run on their own, so storing the cache costs more than "
                            "reusing it saves. Turning caching off would be cheaper.")
    return report
