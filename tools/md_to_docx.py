"""Convert the simple markdown used in checkpoint write-ups to DOCX."""
import re
import sys

from docx import Document
from docx.shared import Pt


def add_inline(paragraph, text):
    for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text):
        if part.startswith("**") and part.endswith("**"):
            paragraph.add_run(part[2:-2]).bold = True
        elif part.startswith("`") and part.endswith("`"):
            paragraph.add_run(part[1:-1]).font.name = "Courier New"
        elif part:
            paragraph.add_run(part)


def convert(src, dst):
    doc = Document()
    doc.styles["Normal"].font.size = Pt(11)
    for line in open(src, encoding="utf-8").read().splitlines():
        line = line.rstrip()
        if not line:
            continue
        if line.startswith("# "):
            add_inline(doc.add_heading(level=0), line[2:])
        elif line.startswith("## "):
            add_inline(doc.add_heading(level=1), line[3:])
        elif line.startswith("- "):
            add_inline(doc.add_paragraph(style="List Bullet"), line[2:])
        elif re.match(r"\d+\. ", line):
            add_inline(doc.add_paragraph(style="List Number"), line.split(". ", 1)[1])
        else:
            add_inline(doc.add_paragraph(), line)
    doc.save(dst)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
