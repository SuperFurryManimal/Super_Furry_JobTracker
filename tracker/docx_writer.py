"""Write plain-text drafts as properly styled Word (.docx) files, with no extra dependencies.

Understands the markers Claude is asked to use: '# ' name/title, '## ' section heading, '- ' bullet.
Three looks share one set of Word styles (Title, Heading 1-3, List Bullet, Body Text...), so a file can be
restyled in Word from the Styles pane and its headings show in the Navigation pane:

- build_resume(): name header, then sections. In an Experience section a line like
  'Employer • sector • town' is styled as the employer, 'Role • Feb 2023 – Present' puts the dates on a
  right-aligned tab stop, and a short line just before bullets becomes a sub-heading. Has a page-numbered footer.
- build_letter(): the same header, today's date, a bold 'Re:' line, and space to sign above the name.
- build(): any other document (fit analysis, job advert); consecutive lines join into one paragraph.

Bullets starting 'Label: ' (or '**label**', used by the fit analysis) get a bold label, and any '[CONFIRM: ...]' placeholder is highlighted yellow
so it can't slip into a sent application.
"""
import datetime
import io
import re
import zipfile
from xml.sax.saxutils import escape

W_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
PAGE_W, PAGE_H = 11906, 16838  # A4 in twips
LABEL_GAP = 140                # space between the sidebar's label column and its content

TEMPLATES = {
    "modern": dict(label="Modern", note="Left-aligned, coloured name and headings, accent bar under the header.",
                   font="Calibri", head_font="Calibri Light", size=21, accent="1F6F8B", muted="6B6B6B",
                   name_size=56, align="left", sep="   •   ", margin=950, heading="caps", bullet="▪",
                   justify=False, layout="single"),
    "classic": dict(label="Classic", note="Centred header, small-caps headings with a rule, justified text. "
                                          "The most conservative; suits corporate and public-sector roles.",
                    font="Cambria", head_font="Cambria", size=21, accent="1F3864", muted="595959",
                    name_size=40, align="center", sep="  |  ", margin=1000, heading="rule", bullet="•",
                    justify=True, layout="single"),
    "sidebar": dict(label="Sidebar", note="Section labels in a left-hand column. Built on a table, which some "
                                          "applicant tracking systems read badly.",
                    font="Calibri", head_font="Arial", size=20, accent="3D85C6", muted="666666",
                    name_size=44, align="left", sep="   •   ", margin=850, heading="label", bullet="•",
                    justify=False, layout="labels", label_w=1900),
}
DEFAULT = "modern"

CONTACT = re.compile(r"@|\d{3}\s?\d{3}|\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b|linkedin", re.I)
DATE = re.compile(r"\b(19|20)\d{2}\b|\bpresent\b", re.I)
CONFIRM = re.compile(r"(\[CONFIRM:[^\]]*\])")
LABEL = re.compile(r"^([^:\[\]]{2,60}):\s+(.+)$")
CLOSING = re.compile(r"^((kind|best|warm)\s+regards|regards|yours\s+(sincerely|faithfully)|many thanks)\s*,?$", re.I)
EXPERIENCE = re.compile(r"experience|employment|career history|work history", re.I)
BULLETS = ("- ", "* ", "• ")


def template(name) -> str:
    """A known template name, falling back to the default."""
    return name if name in TEMPLATES else DEFAULT


# ---------- runs and paragraphs ----------

def run(text, bold=None, italic=False, caps=False, color=None, size=None) -> str:
    """Text as runs. bold=False switches off bold inherited from the style."""
    props = ("<w:b/>" if bold else '<w:b w:val="0"/>' if bold is False else "") + ("<w:i/>" if italic else "") \
        + ("<w:caps/>" if caps else "") + (f'<w:color w:val="{color}"/>' if color else "") \
        + (f'<w:sz w:val="{size}"/>' if size else "")
    out = []
    for i, part in enumerate(CONFIRM.split(text)):
        if part:
            rpr = props + ('<w:highlight w:val="yellow"/>' if i % 2 else "")
            rpr = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
            out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    return "".join(out)


TAB = "<w:r><w:tab/></w:r>"


def para(runs, style=None, ppr="") -> str:
    st = f'<w:pStyle w:val="{style}"/>' if style else ""
    return f"<w:p><w:pPr>{st}{ppr}</w:pPr>{runs}</w:p>"


def bullet(text) -> str:
    """A bulleted paragraph. '**label** rest' bolds the label exactly; otherwise a short 'Label: ' lead-in is bolded."""
    m = re.match(r"^\*\*(.+?)\*\*\s*(.*)$", text)
    if m:
        return para(run(m.group(1) + " ", bold=True) + run(m.group(2)), "ListBullet")
    m = LABEL.match(text)
    if m:
        return para(run(m.group(1) + ": ", bold=True) + run(m.group(2)), "ListBullet")
    return para(run(text), "ListBullet")


def _text_width(t, column=False) -> int:
    width = PAGE_W - 2 * t["margin"]
    return width - t["label_w"] - LABEL_GAP if column and t["layout"] == "labels" else width


# ---------- styles, numbering, footer ----------

def _styles(t) -> str:
    a, m, h, hf = t["accent"], t["muted"], t["heading"], t["head_font"]
    fonts = f'<w:rFonts w:ascii="{hf}" w:hAnsi="{hf}" w:cs="{hf}"/>'
    section = {
        "rule": (f'<w:pPr><w:keepNext/><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="2" w:color="{a}"/></w:pBdr>'
                 f'<w:spacing w:before="260" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>'
                 f'<w:rPr>{fonts}<w:b/><w:smallCaps/><w:color w:val="{a}"/><w:spacing w:val="10"/><w:sz w:val="25"/></w:rPr>'),
        "caps": (f'<w:pPr><w:keepNext/><w:spacing w:before="300" w:after="100"/><w:outlineLvl w:val="0"/></w:pPr>'
                 f'<w:rPr><w:b/><w:caps/><w:color w:val="{a}"/><w:spacing w:val="30"/><w:sz w:val="22"/></w:rPr>'),
        "label": (f'<w:pPr><w:keepNext/><w:spacing w:before="0" w:after="0"/><w:outlineLvl w:val="0"/></w:pPr>'
                  f'<w:rPr>{fonts}<w:b/><w:caps/><w:color w:val="{a}"/><w:spacing w:val="20"/><w:sz w:val="18"/></w:rPr>'),
    }[h]
    header_rule = {"rule": f'<w:bottom w:val="single" w:sz="4" w:space="8" w:color="{a}"/>',
                   "caps": f'<w:bottom w:val="single" w:sz="18" w:space="8" w:color="{a}"/>',
                   "label": '<w:bottom w:val="single" w:sz="4" w:space="8" w:color="BFBFBF"/>'}[h]
    jc = '<w:jc w:val="center"/>' if t["align"] == "center" else ""
    body_jc = '<w:jc w:val="both"/>' if t["justify"] else ""
    name_color = "262626" if h == "label" else a
    subtitle_color = a if h == "caps" else m
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {W_NS}>
<w:docDefaults>
 <w:rPrDefault><w:rPr><w:rFonts w:ascii="{t['font']}" w:hAnsi="{t['font']}" w:cs="{t['font']}" w:eastAsia="{t['font']}"/>
  <w:color w:val="262626"/><w:sz w:val="{t['size']}"/><w:szCs w:val="{t['size']}"/><w:lang w:val="en-GB"/></w:rPr></w:rPrDefault>
 <w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault>
</w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="BodyText"><w:name w:val="Body Text"/><w:basedOn w:val="Normal"/><w:qFormat/>
 <w:pPr>{body_jc}<w:spacing w:after="100"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Subtitle"/><w:qFormat/>
 <w:pPr>{jc}<w:keepNext/><w:spacing w:after="20" w:line="240" w:lineRule="auto"/></w:pPr>
 <w:rPr>{fonts}{'' if h == 'caps' else '<w:b/>'}<w:color w:val="{name_color}"/><w:sz w:val="{t['name_size']}"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:qFormat/>
 <w:pPr>{jc}<w:keepNext/><w:spacing w:after="40"/></w:pPr><w:rPr><w:color w:val="{subtitle_color}"/><w:sz w:val="22"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Contact"><w:name w:val="Contact Details"/><w:basedOn w:val="Normal"/><w:qFormat/>
 <w:pPr>{jc}<w:pBdr>{header_rule}</w:pBdr><w:spacing w:after="160"/></w:pPr><w:rPr><w:color w:val="{m}"/><w:sz w:val="19"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>{section}</w:style>
<w:style w:type="paragraph" w:styleId="Employer"><w:name w:val="Employer"/><w:basedOn w:val="Normal"/><w:next w:val="Heading2"/><w:qFormat/>
 <w:pPr><w:keepNext/><w:spacing w:before="160" w:after="20"/></w:pPr><w:rPr><w:sz w:val="{t['size'] + 1}"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="BodyText"/><w:qFormat/>
 <w:pPr><w:keepNext/><w:spacing w:before="100" w:after="40"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="ListBullet"/><w:qFormat/>
 <w:pPr><w:keepNext/><w:spacing w:before="100" w:after="40"/><w:outlineLvl w:val="2"/></w:pPr>
 <w:rPr><w:i/><w:color w:val="{a if h == 'caps' else m}"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/><w:qFormat/>
 <w:pPr><w:numPr><w:numId w:val="1"/></w:numPr><w:spacing w:after="50"/><w:ind w:left="284" w:hanging="284"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Date"><w:name w:val="Date"/><w:basedOn w:val="Normal"/>
 <w:pPr><w:spacing w:before="120" w:after="240"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Subject"><w:name w:val="Subject Line"/><w:basedOn w:val="Normal"/>
 <w:pPr><w:keepNext/><w:spacing w:after="240"/></w:pPr><w:rPr><w:b/>{'' if h == 'rule' else f'<w:color w:val="{a}"/>'}</w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Closing"><w:name w:val="Closing"/><w:basedOn w:val="Normal"/>
 <w:pPr><w:keepNext/><w:spacing w:before="200" w:after="0"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Signature"><w:name w:val="Signature"/><w:basedOn w:val="Normal"/>
 <w:pPr><w:spacing w:before="560" w:after="0"/></w:pPr><w:rPr><w:b/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>
 <w:pPr><w:tabs><w:tab w:val="right" w:pos="{_text_width(t)}"/></w:tabs><w:spacing w:after="0"/></w:pPr>
 <w:rPr><w:color w:val="999999"/><w:sz w:val="16"/></w:rPr></w:style>
<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/>
 <w:tblPr><w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
</w:styles>"""


def _numbering(t) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering {W_NS}>
<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="singleLevel"/>
 <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:suff w:val="tab"/><w:lvlText w:val="{t['bullet']}"/><w:lvlJc w:val="left"/>
  <w:pPr><w:tabs><w:tab w:val="num" w:pos="284"/></w:tabs><w:ind w:left="284" w:hanging="284"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:color w:val="{t['accent']}"/></w:rPr></w:lvl>
</w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
</w:numbering>"""


def _field(code) -> str:
    return (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> {code} </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')


def _footer(text) -> str:
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {W_NS}>'
            + para(run(text) + TAB + run("Page ") + _field("PAGE") + run(" of ") + _field("NUMPAGES"), "Footer")
            + "</w:ftr>")


# ---------- the name / contact header shared by resumes and letters ----------

def _split_header(lines):
    """(name, contact lines, headline lines, remaining lines) from the '# Name' line and those under it."""
    i = next((k for k, line in enumerate(lines) if line.startswith("# ")), None)
    if i is None:
        return "", [], [], lines
    name, contact, headline, j = lines[i][2:].strip(), [], [], i + 1
    while j < len(lines) and lines[j].strip() and not lines[j].startswith("#"):
        (contact if CONTACT.search(lines[j]) else headline).append(lines[j].strip())
        j += 1
    return name, contact, headline, lines[:i] + lines[j:]


def _header(t, name, contact, headline) -> list:
    out = [para(run(name), "Title")] if name else []
    out += [para(run(h), "Subtitle") for h in headline]
    if contact:
        bits = [b.strip() for c in contact for b in re.split(r"\s+[|•·]\s+", c) if b.strip()]
        out.append(para(run(t["sep"].join(bits)), "Contact"))
    return out


# ---------- documents ----------

def _resume_sections(t, lines) -> list:
    """[(heading, [paragraph xml])]; anything before the first '## ' gets the heading ''."""
    lines = [line.strip() for line in lines]
    tab = f'<w:tabs><w:tab w:val="right" w:pos="{_text_width(t, column=True)}"/></w:tabs>'
    sections, heading, cur = [], "", []
    for k, line in enumerate(lines):
        if not line:
            continue
        if line.startswith("## "):
            if cur or heading:
                sections.append((heading, cur))
            heading, cur = line[3:].strip(), []
            continue
        nxt = next((x for x in lines[k + 1:] if x), "")
        if line.startswith("# "):
            cur.append(para(run(line[2:].strip()), "Heading1"))
        elif line[:2] in BULLETS:
            cur.append(bullet(line[2:].strip()))
        elif " • " in line and DATE.search(line.rsplit(" • ", 1)[1]):
            role, dates = line.rsplit(" • ", 1)
            cur.append(para(run(role) + TAB + run(dates, bold=False, color=t["muted"]), "Heading2", tab))
        elif EXPERIENCE.search(heading) and " • " in line:
            first, *rest = [p.strip() for p in line.split(" • ")]
            runs = run(first, bold=True, caps=True, color=None if t["heading"] == "rule" else t["accent"])
            if rest:
                runs += run("   " + rest[0][:1].upper() + rest[0][1:] + "".join(" · " + r for r in rest[1:]),
                            italic=True, color=t["muted"])
            cur.append(para(runs, "Employer"))
        elif len(line) < 70 and not line.endswith((".", ":")) and nxt[:2] in BULLETS:
            cur.append(para(run(line), "Heading3"))
        else:
            cur.append(para(run(line), "BodyText"))
    if cur or heading:
        sections.append((heading, cur))
    return sections


def _sidebar_table(t, sections) -> str:
    """One borderless table row per section: the heading in the left column, its content on the right."""
    text_w, lw = _text_width(t), t["label_w"]
    cw = text_w - lw
    pad = '<w:tcMar><w:top w:w="140" w:type="dxa"/><w:bottom w:w="100" w:type="dxa"/></w:tcMar>'
    rows = []
    for heading, paras in sections:
        if not paras:
            continue
        # The first employer line shouldn't push its row's content below the label.
        first = paras[0].replace('<w:pStyle w:val="Employer"/>', '<w:pStyle w:val="Employer"/><w:spacing w:before="0"/>', 1)
        rows.append("<w:tr>"
                    f'<w:tc><w:tcPr><w:tcW w:w="{lw}" w:type="dxa"/>{pad}</w:tcPr>{para(run(heading), "Heading1")}</w:tc>'
                    f'<w:tc><w:tcPr><w:tcW w:w="{cw}" w:type="dxa"/>{pad}</w:tcPr>{first}{"".join(paras[1:])}</w:tc>'
                    "</w:tr>")
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{text_w}" w:type="dxa"/><w:tblLayout w:type="fixed"/>'
            '<w:tblBorders><w:insideH w:val="single" w:sz="4" w:space="0" w:color="D9D9D9"/></w:tblBorders>'
            f'<w:tblCellMar><w:left w:w="0" w:type="dxa"/><w:right w:w="{LABEL_GAP}" w:type="dxa"/></w:tblCellMar>'
            f'<w:tblLook w:val="0000"/></w:tblPr><w:tblGrid><w:gridCol w:w="{lw}"/><w:gridCol w:w="{cw}"/></w:tblGrid>'
            + "".join(rows) + "</w:tbl>" + para(""))


def build_resume(text: str, template_name: str = DEFAULT) -> bytes:
    t = TEMPLATES[template(template_name)]
    name, contact, headline, rest = _split_header(text.replace("\r\n", "\n").split("\n"))
    out = _header(t, name, contact, headline)
    sections = _resume_sections(t, rest)
    if t["layout"] == "labels":
        out.append(_sidebar_table(t, sections))
    else:
        for heading, paras in sections:
            out += ([para(run(heading), "Heading1")] if heading else []) + paras
    footer = f"{name}  ·  Curriculum Vitae" if name else "Curriculum Vitae"
    return _package(t, "".join(out), f"{name} – CV" if name else "CV", name, footer)


def build_letter(text: str, template_name: str = DEFAULT, date: datetime.date = None) -> bytes:
    t = TEMPLATES[template(template_name)]
    name, contact, _, rest = _split_header(text.replace("\r\n", "\n").split("\n"))
    out = _header(t, name, contact, [])
    indent = f'<w:ind w:left="{t["label_w"] + LABEL_GAP}"/>' if t["layout"] == "labels" else ""
    d = date or datetime.date.today()
    out.append(para(run(f"{d.day} {d:%B %Y}"), "Date", indent))
    body = [line.strip() for line in rest if line.strip()]
    k = 0
    while k < len(body):
        line = body[k]
        if line.lower().startswith("re:"):
            out.append(para(run(line), "Subject", indent))
        elif CLOSING.match(line):
            out.append(para(run(line), "Closing", indent))
            if k + 1 < len(body) and len(body[k + 1]) < 60:
                k += 1
                out.append(para(run(body[k]), "Signature", indent))
        else:
            out.append(para(run(line), "BodyText", indent + '<w:spacing w:after="160"/>'))
        k += 1
    return _package(t, "".join(out), f"{name} – Cover letter" if name else "Cover letter", name)


def build(text: str, template_name: str = DEFAULT) -> bytes:
    """Any other document: '# ' title, '## ' headings, '- ' bullets; consecutive lines join into a paragraph."""
    t = TEMPLATES[template(template_name)]
    out, words, title = [], [], ""

    def flush():
        if words:
            out.append(para(run(" ".join(words)), "BodyText"))
            words.clear()

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            flush()
        elif line.startswith("## "):
            flush()
            out.append(para(run(line[3:]), "Heading1"))
        elif line.startswith("# "):
            flush()
            title = title or line[2:]
            out.append(para(run(line[2:], size=36), "Title", '<w:spacing w:after="160"/>'))
        elif line[:2] in BULLETS:
            flush()
            out.append(bullet(line[2:].strip()))
        else:
            words.append(line)
    flush()
    return _package(t, "".join(out), title, "")


def _package(t, body_xml, title, author, footer=None) -> bytes:
    m = t["margin"]
    footer_ref = '<w:footerReference w:type="default" r:id="rId3"/>' if footer else ""
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W_NS}><w:body>{body_xml}'
                f'<w:sectPr>{footer_ref}<w:pgSz w:w="{PAGE_W}" w:h="{PAGE_H}"/>'
                f'<w:pgMar w:top="{m}" w:right="{m}" w:bottom="{m}" w:left="{m}" w:header="500" w:footer="450" w:gutter="0"/>'
                '</w:sectPr></w:body></w:document>')
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{main}.document.main+xml"/>'
        f'<Override PartName="/word/styles.xml" ContentType="{main}.styles+xml"/>'
        f'<Override PartName="/word/numbering.xml" ContentType="{main}.numbering+xml"/>'
        + (f'<Override PartName="/word/footer1.xml" ContentType="{main}.footer+xml"/>' if footer else "")
        + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '</Types>')
    rel = '<Relationship Id="{}" Type="http://schemas.openxmlformats.org/{}" Target="{}"/>'
    rels = lambda *items: ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                           '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           + "".join(rel.format(*i) for i in items) + "</Relationships>")
    od = "officeDocument/2006/relationships/"
    root_rels = rels(("rId1", od + "officeDocument", "word/document.xml"),
                     ("rId2", "package/2006/relationships/metadata/core-properties", "docProps/core.xml"))
    doc_rels = rels(("rId1", od + "styles", "styles.xml"), ("rId2", od + "numbering", "numbering.xml"),
                    *([("rId3", od + "footer", "footer1.xml")] if footer else []))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(title)}</dc:title><dc:creator>{escape(author)}</dc:creator>'
            f'<cp:lastModifiedBy>{escape(author)}</cp:lastModifiedBy>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified></cp:coreProperties>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", _styles(t))
        z.writestr("word/numbering.xml", _numbering(t))
        z.writestr("docProps/core.xml", core)
        if footer:
            z.writestr("word/footer1.xml", _footer(footer))
    return buf.getvalue()
