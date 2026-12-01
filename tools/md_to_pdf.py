"""Convert the simple markdown used in checkpoint write-ups to PDF."""
import re
import sys
from html import escape

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer


def inline(text):
    text = escape(text, quote=False)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    return re.sub(r"`([^`]+)`", r"<font face='Courier'>\1</font>", text)


def convert(src, dst):
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    body.fontSize, body.leading = 11, 14.5
    story, items, numbered = [], [], False

    def flush():
        nonlocal items
        if items:
            story.append(ListFlowable(
                [ListItem(Paragraph(i, body)) for i in items],
                bulletType="1" if numbered else "bullet", leftIndent=18))
            story.append(Spacer(1, 4))
            items = []

    for line in open(src, encoding="utf-8").read().splitlines():
        line = line.rstrip()
        bullet = line.startswith("- ")
        number = re.match(r"\d+\. ", line)
        if not (bullet or number):
            flush()
        if not line:
            continue
        if line.startswith("# "):
            story.append(Paragraph(inline(line[2:]), styles["Title"]))
        elif line.startswith("## "):
            story.append(Paragraph(inline(line[3:]), styles["Heading2"]))
        elif bullet or number:
            numbered = bool(number)
            items.append(inline(line[2:] if bullet else line.split(". ", 1)[1]))
        else:
            story.append(Paragraph(inline(line), body))
    flush()

    SimpleDocTemplate(dst, pagesize=LETTER, leftMargin=inch, rightMargin=inch,
                      topMargin=inch, bottomMargin=inch).build(story)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
