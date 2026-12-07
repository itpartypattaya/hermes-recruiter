"""A client version as a file: Markdown of a fixed shape → PDF (reportlab) or DOCX (plain OOXML, no library).

The shape (it is built by the program, see recruiter.cv.compose):

    # Имя Фамилия            ← or «Кандидат A»
    Целевая должность
    Город · формат занятости
    ## Раздел
    ### Должность
    Период · Компания
    - пункт

Ported from the tailored-resume skill of the pilot installation. The file carries a neutral title, the brand
as its author (or nothing) and no candidate data in its properties; a heading never stays alone at the bottom
of a PDF page. Fonts: DejaVu Sans, shipped with the package (LICENSE next to them).
"""
from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

from recruiter.cv.brand import Brand

FONTS = Path(__file__).parent / "fonts"
TITLE = "Резюме кандидата"
DARK, GRID_FILL, GRID_LINE = "292929", "F2F5F9", "DDE4EE"
COMPETENCIES = {"ключевые компетенции", "компетенции", "ключевые навыки", "навыки"}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")     # invalid in an XML document


def blocks(markdown: str):
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            yield "space", ""
        elif line.startswith("# "):
            yield "title", line[2:].strip()
        elif line.startswith("## "):
            yield "section", line[3:].strip()
        elif line.startswith("### "):
            yield "subsection", line[4:].strip()
        elif re.match(r"^[-*•]\s+", line):
            yield "bullet", re.sub(r"^[-*•]\s+", "", line)
        else:
            yield "body", line


def clean_inline(text: str) -> str:
    """Markdown emphasis marks out; an underscore inside a word («talent_team@…») stays."""
    return re.sub(r"[*`]|(?<!\w)_+|_+(?!\w)", "", CONTROL.sub("", text)).strip()


def split_header(items):
    """(title, role, metadata lines, the rest of the blocks)."""
    title, role, meta, rest = TITLE, "", [], []
    seen_title = seen_section = False
    for kind, value in items:
        if kind == "title" and not seen_title:
            title, seen_title = clean_inline(value), True
            continue
        if seen_title and not seen_section and kind == "body":
            if not role:
                role = clean_inline(value)
            else:
                meta.append(clean_inline(value))
            continue
        if seen_title and not seen_section and kind == "space":
            seen_section = True
            continue
        if kind == "section":
            seen_section = True
        rest.append((kind, value))
    return title, role, meta, rest


def render(markdown: str, output: Path, brand: Brand | None, title: str = TITLE) -> None:
    """brand None: a cleanup (L0) — no brand at all, page numbers only. title: the file's title property."""
    output = Path(output)
    if output.suffix.lower() == ".pdf":
        render_pdf(markdown, output, brand, title)
    elif output.suffix.lower() == ".docx":
        render_docx(markdown, output, brand, title)
    else:
        raise ValueError("the output must be .pdf or .docx")


def render_pdf(markdown: str, output: Path, brand: Brand | None, title: str = TITLE) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    pdfmetrics.registerFont(TTFont("DejaVu", str(FONTS / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(FONTS / "DejaVuSans-Bold.ttf")))
    b = brand or Brand(color=DARK)
    accent, dark, muted = (colors.HexColor("#" + c) for c in (b.color, DARK, b.muted))
    st = {
        "title": ParagraphStyle("Title", fontName="DejaVu-Bold", fontSize=21, leading=25, textColor=accent,
                                spaceAfter=4),
        "role": ParagraphStyle("Role", fontName="DejaVu", fontSize=11.5, leading=15, textColor=dark, spaceAfter=7),
        "meta": ParagraphStyle("Meta", fontName="DejaVu", fontSize=8.8, leading=12, textColor=muted, spaceAfter=1),
        "section": ParagraphStyle("Section", fontName="DejaVu-Bold", fontSize=13, leading=16, textColor=accent,
                                  spaceBefore=11, spaceAfter=6, keepWithNext=1),
        "subsection": ParagraphStyle("Subsection", fontName="DejaVu-Bold", fontSize=10.5, leading=13.5,
                                     textColor=dark, spaceBefore=7, spaceAfter=1, keepWithNext=1),
        "body": ParagraphStyle("Body", fontName="DejaVu", fontSize=9.3, leading=13.2, textColor=dark, spaceAfter=3),
        "jobmeta": ParagraphStyle("JobMeta", fontName="DejaVu", fontSize=8.5, leading=11, textColor=muted,
                                  spaceAfter=4, keepWithNext=1),
        "bullet": ParagraphStyle("Bullet", fontName="DejaVu", fontSize=9.2, leading=12.8, textColor=dark,
                                 leftIndent=10, firstLineIndent=-7, spaceAfter=1.6),
        "skill": ParagraphStyle("Skill", fontName="DejaVu", fontSize=8.3, leading=10.5, textColor=muted),
    }
    st["label"] = ParagraphStyle("Label", parent=st["body"], keepWithNext=1)
    doc = SimpleDocTemplate(str(output), pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=1.45 * cm, bottomMargin=1.65 * cm, title=title,
                            author=(brand.name if brand else ""), subject="", creator="hermes-recruiter",
                            keywords="")

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("DejaVu", 7.5)
        canvas.setFillColor(muted)
        if brand and brand.footer:
            canvas.drawString(d.leftMargin, 0.72 * cm, brand.footer)
        canvas.drawRightString(A4[0] - d.rightMargin, 0.72 * cm, f"Стр. {d.page}")
        canvas.restoreState()

    heading, role, meta, content = split_header(list(blocks(markdown)))
    head = [Paragraph(html.escape(heading), st["title"])]
    if role:
        head.append(Paragraph(html.escape(role), st["role"]))
    head += [Paragraph(html.escape(line), st["meta"]) for line in meta]
    if brand and brand.contacts:
        head.append(Paragraph(html.escape((brand.name + ": " if brand.name else "") + " · ".join(brand.contacts)),
                              st["meta"]))
    logo = Image(str(brand.logo), width=1.42 * cm, height=1.42 * cm) if brand and brand.logo else Spacer(1, 1)
    header = Table([[head, logo]], colWidths=[doc.width - 1.8 * cm, 1.8 * cm], hAlign="LEFT")
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT")]
                               + [(p, (0, 0), (-1, -1), 0) for p in ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING",
                                                                       "BOTTOMPADDING")]))
    story = [header, Spacer(1, 0.48 * cm)]
    i = 0
    while i < len(content):
        kind, text = content[i]
        text = clean_inline(text)
        if kind == "space":
            i += 1
            continue
        if kind == "section" and text.lower() in COMPETENCIES:
            story.append(Paragraph(html.escape(text), st["section"]))
            skills = []
            i += 1
            while i < len(content) and content[i][0] not in ("section", "subsection", "title"):
                k, value = content[i]
                if k in ("bullet", "body") and clean_inline(value):
                    skills.append(clean_inline(value))
                i += 1
            rows = []
            for n in range(0, len(skills), 3):
                row = [Paragraph(html.escape(x), st["skill"]) for x in skills[n:n + 3]]
                rows.append(row + [""] * (3 - len(row)))
            if rows:
                grid = Table(rows, colWidths=[doc.width / 3] * 3, hAlign="LEFT")
                grid.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#" + GRID_FILL)),
                                          ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#" + GRID_LINE)),
                                          ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
                                         + [(p, (0, 0), (-1, -1), v) for p, v in (("LEFTPADDING", 6),
                                            ("RIGHTPADDING", 6), ("TOPPADDING", 5), ("BOTTOMPADDING", 5))]))
                story.append(grid)
            continue
        safe = html.escape(text)
        if kind == "section":
            story.append(Paragraph(safe, st["section"]))
        elif kind == "subsection":
            story.append(Paragraph(safe, st["subsection"]))
            if i + 1 < len(content) and content[i + 1][0] == "body":
                story.append(Paragraph(html.escape(clean_inline(content[i + 1][1])), st["jobmeta"]))
                i += 1
        elif kind == "bullet":
            story.append(Paragraph("• " + safe, st["bullet"]))
        else:
            story.append(Paragraph(safe, st["label" if text.endswith(":") else "body"]))
        i += 1
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


# ── DOCX ─────────────────────────────────────────────────────────────────────

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _p(text: str, style: str = "Normal", bullet: bool = False) -> str:
    safe = html.escape(clean_inline(text), quote=False)
    num = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if bullet else ""
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{num}</w:pPr>'
            f'<w:r><w:t xml:space="preserve">{safe}</w:t></w:r></w:p>')


def _logo(ext: str) -> str:
    return (f'<w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" '
            f'distR="0"><wp:extent cx="548640" cy="548640"/><wp:docPr id="1" name="logo"/><a:graphic>'
            f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
            f'<pic:nvPicPr><pic:cNvPr id="0" name="logo{ext}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            f'<a:blip r:embed="rIdLogo"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm>'
            f'<a:off x="0" y="0"/><a:ext cx="548640" cy="548640"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
            f'</a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')


def render_docx(markdown: str, output: Path, brand: Brand | None, title: str = TITLE) -> None:
    b = brand or Brand(color=DARK)
    heading, role, meta, content = split_header(list(blocks(markdown)))
    body = [_logo(brand.logo.suffix.lower())] if brand and brand.logo else []
    body.append(_p(heading, "Title"))
    if role:
        body.append(_p(role, "Role"))
    body += [_p(line, "Meta") for line in meta]
    if brand and brand.contacts:
        body.append(_p((brand.name + ": " if brand.name else "") + " · ".join(brand.contacts), "Meta"))
    for kind, text in content:
        if kind != "space":
            style = {"section": "Heading1", "subsection": "Heading2"}.get(kind, "Normal")
            body.append(_p(text, style, bullet=kind == "bullet"))
    footer_text = html.escape(brand.footer, quote=False) if brand and brand.footer else ""
    footer = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr xmlns:w="{NS_W}"><w:p><w:pPr>'
              f'<w:pStyle w:val="Footer"/><w:tabs><w:tab w:val="right" w:pos="9864"/></w:tabs></w:pPr>'
              f'<w:r><w:t xml:space="preserve">{footer_text}</w:t></w:r><w:r><w:tab/></w:r>'
              f'<w:r><w:t xml:space="preserve">Стр. </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
              f'<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="end"/>'
              f'</w:r></w:p></w:ftr>')
    ct_logo = ""
    if brand and brand.logo:
        mime = "image/png" if brand.logo.suffix.lower() == ".png" else "image/jpeg"
        ct_logo = f'<Default Extension="{brand.logo.suffix.lower()[1:]}" ContentType="{mime}"/>'
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{ct_logo}'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.numbering+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.footer+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-'
        'properties+xml"/></Types>')
    rels = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.'
            f'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" '
            f'Target="word/document.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/'
            f'2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
    doc_rels = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.'
                f'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/styles" '
                f'Target="styles.xml"/><Relationship Id="rId3" Type="{REL}/numbering" Target="numbering.xml"/>'
                f'<Relationship Id="rIdFooter" Type="{REL}/footer" Target="footer1.xml"/>'
                + (f'<Relationship Id="rIdLogo" Type="{REL}/image" Target="media/logo{brand.logo.suffix.lower()}"/>'
                   if brand and brand.logo else "") + '</Relationships>')
    styles = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{NS_W}">'
        f'<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:pPr><w:spacing '
        f'w:after="70" w:line="270" w:lineRule="auto"/></w:pPr><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" '
        f'w:cs="Arial"/><w:color w:val="{DARK}"/><w:sz w:val="19"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:rPr>'
        f'<w:b/><w:color w:val="{b.color}"/><w:sz w:val="42"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Role"><w:name w:val="Role"/><w:basedOn w:val="Normal"/><w:rPr>'
        f'<w:sz w:val="24"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Meta"><w:name w:val="Meta"/><w:basedOn w:val="Normal"/><w:rPr>'
        f'<w:color w:val="{b.muted}"/><w:sz w:val="18"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        f'<w:pPr><w:keepNext/><w:spacing w:before="220" w:after="100"/></w:pPr><w:rPr><w:b/><w:color '
        f'w:val="{b.color}"/><w:sz w:val="27"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
        f'<w:pPr><w:keepNext/><w:spacing w:before="140" w:after="20"/></w:pPr><w:rPr><w:b/><w:color '
        f'w:val="{DARK}"/><w:sz w:val="22"/></w:rPr></w:style>'
        f'<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>'
        f'<w:rPr><w:color w:val="{b.muted}"/><w:sz w:val="15"/></w:rPr></w:style></w:styles>')
    numbering = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering xmlns:w="{NS_W}">'
                 '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText '
                 'w:val="•"/><w:pPr><w:ind w:left="360" w:hanging="180"/></w:pPr></w:lvl></w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
    author = html.escape(brand.name if brand else "", quote=False)
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.'
            'openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:title>{html.escape(title, quote=False)}</dc:title><dc:creator>{author}</dc:creator>'
            f'<cp:lastModifiedBy>{author}'
            '</cp:lastModifiedBy></cp:coreProperties>')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{NS_W}" '
                f'xmlns:r="{NS_R}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body>' + "".join(body)
                + '<w:sectPr><w:footerReference w:type="default" r:id="rIdFooter"/><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="850" w:right="1021" w:bottom="850" w:left="1021" w:footer="400"/></w:sectPr>'
                '</w:body></w:document>')
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", styles)
        z.writestr("word/numbering.xml", numbering)
        z.writestr("word/footer1.xml", footer)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        if brand and brand.logo:
            z.write(brand.logo, f"word/media/logo{brand.logo.suffix.lower()}")
