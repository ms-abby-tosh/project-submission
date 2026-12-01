"""Convert the final report's markdown to PDF and DOCX.

    python tools/report_md.py final_report/Final_Report.md

Supports what the report uses: # / ## / ### headings, paragraphs, - bullets,
1. numbered lists, | tables |, ![caption](image.png), ``` code blocks ```,
**bold**, *italic*, `code`, and a line '<!-- pagebreak -->'.
(The checkpoint converters, md_to_pdf.py / md_to_docx.py, are unchanged.)
"""

import re
import sys
from html import escape
from pathlib import Path


def blocks(text: str):
    """Yield (kind, payload) blocks from the markdown."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line:
            i += 1
            continue
        if line.strip() == "<!-- pagebreak -->":
            yield "pagebreak", None
        elif line.startswith("```"):
            code = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            yield "code", "\n".join(code)
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            yield "table", rows
            continue
        elif m := re.fullmatch(r"!\[(.*)\]\((.+)\)", line):
            yield "image", (m[1], m[2])
        elif line.startswith("### "):
            yield "h3", line[4:]
        elif line.startswith("## "):
            yield "h2", line[3:]
        elif line.startswith("# "):
            yield "h1", line[2:]
        elif line.startswith("- ") or re.match(r"\d+\. ", line):
            numbered = bool(re.match(r"\d+\. ", line))
            items = []
            while i < len(lines) and (lines[i].startswith("- ") or re.match(r"\d+\. ", lines[i])
                                      or (lines[i].startswith("  ") and items)):
                ln = lines[i].rstrip()
                if ln.startswith("  ") and items:
                    items[-1] += " " + ln.strip()
                else:
                    items.append(ln[2:] if ln.startswith("- ") else ln.split(". ", 1)[1])
                i += 1
            yield ("ol" if numbered else "ul"), items
            continue
        else:
            para = [line]
            i += 1
            while i < len(lines) and lines[i].strip() and not re.match(
                    r"(#|- |\d+\. |\||!\[|```|<!--)", lines[i]):
                para.append(lines[i].strip())
                i += 1
            yield "p", " ".join(para)
            continue
        i += 1


INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`)")


# ---------- PDF ----------

def to_pdf(src: Path, dst: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (Image, ListFlowable, ListItem, PageBreak, Paragraph,
                                    Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle)

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=10.5, leading=14, spaceAfter=5)
    cell = ParagraphStyle("c", parent=body, fontSize=8.5, leading=10.5, spaceAfter=0)
    head = ParagraphStyle("hc", parent=cell, fontName="Helvetica-Bold")
    cap = ParagraphStyle("cap", parent=body, fontSize=9, textColor=colors.HexColor("#555555"),
                         alignment=TA_CENTER, fontName="Helvetica-Oblique")
    code = ParagraphStyle("code", parent=body, fontName="Courier", fontSize=8, leading=10)
    h1, h2, h3 = ss["Title"], ss["Heading2"], ParagraphStyle("h3", parent=ss["Heading3"],
                                                              fontSize=11.5)

    def inline(t):
        out = []
        for part in INLINE.split(t):
            if part.startswith("**") and part.endswith("**"):
                out.append(f"<b>{escape(part[2:-2], False)}</b>")
            elif part.startswith("`") and part.endswith("`"):
                out.append(f"<font face='Courier'>{escape(part[1:-1], False)}</font>")
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                out.append(f"<i>{escape(part[1:-1], False)}</i>")
            else:
                out.append(escape(part, False))
        return "".join(out)

    width = LETTER[0] - 1.8 * inch
    story = []
    for kind, val in blocks(src.read_text(encoding="utf-8")):
        if kind == "h1":
            story.append(Paragraph(inline(val), h1))
        elif kind == "h2":
            story.append(Paragraph(inline(val), h2))
        elif kind == "h3":
            story.append(Paragraph(inline(val), h3))
        elif kind == "p":
            story.append(Paragraph(inline(val), body))
        elif kind in ("ul", "ol"):
            story.append(ListFlowable([ListItem(Paragraph(inline(x), body)) for x in val],
                                      bulletType="1" if kind == "ol" else "bullet",
                                      leftIndent=16))
        elif kind == "code":
            story.append(Preformatted(val, code))
        elif kind == "pagebreak":
            story.append(PageBreak())
        elif kind == "image":
            caption, path = val
            from PIL import Image as PILImage
            p = (src.parent / path).resolve()
            w, h = PILImage.open(p).size
            iw = width
            story += [Spacer(1, 4), Image(str(p), iw, iw * h / w), Paragraph(inline(caption), cap),
                      Spacer(1, 6)]
        elif kind == "table":
            n = len(val[0])
            data = [[Paragraph(inline(c), head if r == 0 else cell) for c in row + [""] * (n - len(row))]
                    for r, row in enumerate(val)]
            t = Table(data, colWidths=[width / n] * n, repeatRows=1)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f0fb")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#bbbbbb")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            story += [t, Spacer(1, 8)]
    SimpleDocTemplate(str(dst), pagesize=LETTER, leftMargin=0.9 * inch, rightMargin=0.9 * inch,
                      topMargin=0.85 * inch, bottomMargin=0.85 * inch).build(story)


# ---------- DOCX ----------

def to_docx(src: Path, dst: Path) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.shared import Inches, Pt

    doc = Document()
    doc.styles["Normal"].font.size = Pt(10.5)

    def add_inline(par, t, size=None, bold=False):
        for part in INLINE.split(t):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                r = par.add_run(part[2:-2])
                r.bold = True
            elif part.startswith("`") and part.endswith("`"):
                r = par.add_run(part[1:-1])
                r.font.name = "Courier New"
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                r = par.add_run(part[1:-1])
                r.italic = True
            else:
                r = par.add_run(part)
            if size:
                r.font.size = Pt(size)
            if bold:
                r.bold = True

    for kind, val in blocks(src.read_text(encoding="utf-8")):
        if kind == "h1":
            add_inline(doc.add_heading(level=0), val)
        elif kind == "h2":
            add_inline(doc.add_heading(level=1), val)
        elif kind == "h3":
            add_inline(doc.add_heading(level=2), val)
        elif kind == "p":
            add_inline(doc.add_paragraph(), val)
        elif kind in ("ul", "ol"):
            for x in val:
                add_inline(doc.add_paragraph(style="List Number" if kind == "ol" else
                                             "List Bullet"), x)
        elif kind == "code":
            p = doc.add_paragraph()
            r = p.add_run(val)
            r.font.name, r.font.size = "Courier New", Pt(8)
        elif kind == "pagebreak":
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        elif kind == "image":
            caption, path = val
            doc.add_picture(str((src.parent / path).resolve()), width=Inches(6.4))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            c = doc.add_paragraph()
            c.alignment = WD_ALIGN_PARAGRAPH.CENTER
            add_inline(c, caption, size=9)
            for r in c.runs:
                r.italic = True
        elif kind == "table":
            n = len(val[0])
            t = doc.add_table(rows=len(val), cols=n)
            t.style = "Light Grid Accent 1"
            for ri, row in enumerate(val):
                for ci in range(n):
                    par = t.cell(ri, ci).paragraphs[0]
                    add_inline(par, row[ci] if ci < len(row) else "", size=8.5, bold=ri == 0)
            doc.add_paragraph()
    doc.save(str(dst))


if __name__ == "__main__":
    src = Path(sys.argv[1])
    to_pdf(src, src.with_suffix(".pdf"))
    to_docx(src, src.with_suffix(".docx"))
    print("wrote", src.with_suffix(".pdf"), "and", src.with_suffix(".docx"))
