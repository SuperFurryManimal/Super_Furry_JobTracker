"""Turn attachments into something the browser can show inside the app.

  pdf / images     -> shown as-is
  text-like files  -> shown as text
  .eml emails      -> headers, body and a list of the email's own attachments
  .docx            -> converted to simple HTML here (no Word needed)
  .doc .rtf .odt   -> converted with macOS's built-in `textutil` (Mac only)
  .html            -> shown in a locked-down frame

Anything that came from outside (email bodies, HTML files, converted documents) is
served with a Content-Security-Policy "sandbox", so it can't run scripts, and remote
images (which senders use as tracking pixels) are blocked unless you ask for them.
"""
import base64
import html
import re
import shutil
import subprocess
import zipfile
from email import message_from_bytes, policy
from email.utils import getaddresses
from pathlib import Path
from xml.etree import ElementTree

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".yaml", ".yml", ".ini"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
TEXTUTIL_EXTENSIONS = {".doc", ".rtf", ".odt", ".rtfd", ".webarchive", ".wordml"}
MAX_TEXT_BYTES = 3 * 1024 * 1024
HAS_TEXTUTIL = shutil.which("textutil") is not None  # macOS only


def sandbox_csp(allow_remote_images=False) -> str:
    images = "data: https: http:" if allow_remote_images else "data:"
    return (f"sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; img-src {images}; "
            "style-src 'unsafe-inline'; font-src data:")


def kind(att, path: Path) -> str:
    ext = path.suffix.lower()
    mime = att["mime_type"] or ""
    if mime == "application/pdf" or ext == ".pdf":
        return "pdf"
    if mime in IMAGE_TYPES:
        return "image"
    if ext == ".eml" or mime == "message/rfc822":
        return "email"
    if ext == ".docx":
        return "docx"
    if ext in (".html", ".htm"):
        return "html"
    if ext in TEXTUTIL_EXTENSIONS and HAS_TEXTUTIL:
        return "textutil"
    if ext in TEXT_EXTENSIONS or mime.startswith("text/"):
        return "text"
    return "none"


def read_text(path: Path) -> str:
    raw = path.read_bytes()[:MAX_TEXT_BYTES]
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def linkify(text: str) -> str:
    """Escape text and turn bare URLs into links that open in a new tab."""
    escaped = html.escape(text)
    return re.sub(r"(https?://[^\s<>&\"]+(?:&amp;[^\s<>&\"]+)*)",
                  r'<a href="\1" target="_blank" rel="noopener noreferrer">\1</a>', escaped)


# --- Emails -----------------------------------------------------------------

def load_email(path: Path):
    return message_from_bytes(path.read_bytes(), policy=policy.default)


def email_summary(path: Path) -> dict:
    msg = load_email(path)

    def header(name):
        try:
            return str(msg.get(name, "") or "")
        except Exception:
            return ""

    def people(name):
        return ", ".join(f"{n} <{a}>" if n else a for n, a in getaddresses([header(name)]) if a)

    html_part = msg.get_body(preferencelist=("html",))
    plain_part = msg.get_body(preferencelist=("plain",))
    html_body = _part_text(html_part) if html_part else ""
    return {
        "subject": header("Subject") or "(no subject)",
        "from": people("From"), "to": people("To"), "cc": people("Cc"), "date": header("Date"),
        "has_html": bool(html_body.strip()),
        "has_remote_images": bool(re.search(r"""<img[^>]+src\s*=\s*["']?https?:""", html_body, re.I)),
        "text": _part_text(plain_part) if plain_part else "",
        "parts": email_attachments(msg),
    }


def email_attachments(msg):
    """The email's own attachments, numbered by their position in the message."""
    found = []
    for index, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if part.is_attachment() or (filename and part.get_content_maintype() != "text"):
            payload = part.get_payload(decode=True) or b""
            found.append({"index": index, "filename": filename or f"attachment-{index}",
                          "mime": part.get_content_type(), "size": len(payload)})
    return found


def email_part(path: Path, index: int):
    for i, part in enumerate(load_email(path).walk()):
        if i == index and not part.is_multipart():
            return part.get_filename() or f"attachment-{index}", part.get_content_type(), part.get_payload(decode=True) or b""
    return None


def email_html(path: Path) -> str:
    """The email's HTML body, with embedded (cid:) images inlined and links opening in a new tab."""
    msg = load_email(path)
    body = _part_text(msg.get_body(preferencelist=("html",)))
    images = {}
    for part in msg.walk():
        cid = (part.get("Content-ID") or "").strip("<> ")
        if cid and part.get_content_maintype() == "image":
            data = part.get_payload(decode=True) or b""
            images[cid] = f"data:{part.get_content_type()};base64,{base64.b64encode(data).decode()}"
    body = re.sub(r"cid:([^\"'\s>)]+)", lambda m: images.get(m.group(1), m.group(0)), body)
    return EMAIL_BASE + body


# Readable defaults for emails without their own styling; the email's styles still win.
EMAIL_BASE = ('<base target="_blank"><style>body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",'
              'Helvetica,Arial,sans-serif;color:#1d2330;margin:16px 20px}img{max-width:100%;height:auto}</style>')


def _part_text(part) -> str:
    if part is None:
        return ""
    try:
        return part.get_content()
    except (LookupError, UnicodeError, KeyError):
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


# --- Word documents ---------------------------------------------------------

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class PreviewFailed(Exception):
    pass


def _safe_xml(data: bytes):
    # Real Word files never contain a DTD; refusing them blocks "entity bomb" files.
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:
        raise PreviewFailed("This document contains unexpected XML and can't be previewed.")
    return ElementTree.fromstring(data)


def docx_to_html(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            document = _safe_xml(z.read("word/document.xml"))
            names = set(z.namelist())
            rels = _safe_xml(z.read("word/_rels/document.xml.rels")) if "word/_rels/document.xml.rels" in names else None
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError):
        raise PreviewFailed("This doesn't look like a valid Word (.docx) file.")
    links = {r.get("Id"): r.get("Target") for r in rels.iter(REL + "Relationship")} if rels is not None else {}

    out, in_list = [], False
    body = document.find(W + "body")
    for el in (body if body is not None else []):
        if el.tag == W + "p":
            style = _style(el)
            is_list = el.find(f"{W}pPr/{W}numPr") is not None or style.lower().startswith("list")
            content = _runs(el, links)
            if is_list:
                if not in_list:
                    out.append("<ul>")
                    in_list = True
                out.append(f"<li>{content}</li>")
                continue
            if in_list:
                out.append("</ul>")
                in_list = False
            heading = re.match(r"(?:heading\s*(\d)|title)$", style, re.I)
            # Title -> h1, Heading 1 -> h2, Heading 2 -> h3, deeper -> h4
            tag = (f"h{min(int(heading.group(1)) + 1, 4)}" if heading.group(1) else "h1") if heading else "p"
            out.append(f"<{tag}>{content}</{tag}>" if content.strip() else '<p class="gap"></p>')
        elif el.tag == W + "tbl":
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(_table(el, links))
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _style(p) -> str:
    s = p.find(f"{W}pPr/{W}pStyle")
    return s.get(W + "val", "") if s is not None else ""


def _on(rpr, name) -> bool:
    el = rpr.find(W + name) if rpr is not None else None
    return el is not None and el.get(W + "val", "true").lower() not in ("0", "false", "none")


def _runs(node, links) -> str:
    parts = []
    for child in node:
        if child.tag == W + "r":
            text = ""
            for t in child:
                if t.tag == W + "t":
                    text += html.escape(t.text or "")
                elif t.tag == W + "tab":
                    text += "&emsp;"
                elif t.tag in (W + "br", W + "cr"):
                    text += "<br>"
            rpr = child.find(W + "rPr")
            if text and _on(rpr, "b"):
                text = f"<strong>{text}</strong>"
            if text and _on(rpr, "i"):
                text = f"<em>{text}</em>"
            if text and _on(rpr, "u"):
                text = f"<u>{text}</u>"
            parts.append(text)
        elif child.tag == W + "hyperlink":
            target = links.get(child.get(R + "id"), "")
            inner = _runs(child, links)
            parts.append(f'<a href="{html.escape(target)}" target="_blank" rel="noopener noreferrer">{inner}</a>'
                         if target.startswith(("http://", "https://", "mailto:")) else inner)
        elif child.tag in (W + "ins", W + "smartTag", W + "sdt", W + "sdtContent", W + "fldSimple"):
            parts.append(_runs(child, links))
    return "".join(parts)


def _table(tbl, links) -> str:
    rows = []
    for tr in tbl.iter(W + "tr"):
        cells = ["<br>".join(_runs(p, links) for p in tc.iter(W + "p")) for tc in tr.findall(W + "tc")]
        rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


def textutil_html(path: Path) -> str:
    """Convert .doc/.rtf/.odt with macOS textutil. Output is shown in the sandboxed frame."""
    try:
        result = subprocess.run(["textutil", "-convert", "html", "-stdout", str(path)],
                                capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise PreviewFailed("Couldn't convert this document for preview.")
    if result.returncode != 0:
        raise PreviewFailed("Couldn't convert this document for preview.")
    return result.stdout.decode("utf-8", errors="replace")
