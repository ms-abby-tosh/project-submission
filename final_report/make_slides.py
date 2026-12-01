"""Slides for the final presentation: PowerPoint (with speaker notes) + a PDF copy.

    python final_report/make_slides.py
"""

from pathlib import Path

from PIL import Image as PILImage
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Emu, Inches, Pt

HERE = Path(__file__).resolve().parent
FIG = HERE / "figures"
BLUE, INK, INK2 = RGBColor(0x25, 0x7D, 0xE0), RGBColor(0x19, 0x19, 0x19), RGBColor(0x66, 0x66, 0x66)

# (title, bullets or None, figure or None, table or None, speaker notes)
SLIDES = [
    ("Goal Assistant", [
        "A multi-agent personal accountability assistant for a household",
        "Carnegie AI Agents Program · Final capstone (Personal Assistant option)",
        "Abiola · 29 November 2026 · all data synthetic (Alex, Sarah, Michael)",
        "Code: https://github.com/ms-abby-tosh/project-submission"],
     None, None,
     "Goal Assistant helps a household turn goals into daily tasks and actually follow through. "
     "Everything you'll see runs on synthetic users."),
    ("The problem and the user", [
        "Goals get lost in daily life: the tasks that carry them get pushed day after day",
        "Often for good reasons: no time, a clash, waiting on someone, not sure where to start",
        "User: a household sharing one assistant, each with their own goals, schedule and privacy",
        "Needs: exact memory, realistic days, notice repeated deferrals without judging, never leak"],
     None, None,
     "The key insight from the TA's feedback on 1.1: repeated deferrals are not low motivation. "
     "The assistant has to know WHY a task moved."),
    ("System goal, scope and constraints", [
        "Goal: run each person's daily loop autonomously (plan, brief, record, review, carry forward)",
        "Autonomous: timed briefings, calendar-aware capacity, 4-agent planning, fallback, isolation pause",
        "Human-approved: every plan ('accept'), >3 changes ('yes'), developer resume; undo for all",
        "Out of scope: Pi device, speech input, live calendar sync, real authentication, real users",
        "Constraints: shared-device privacy · ≤5 s turns / ≤60 s plans · a few dollars · no GPU · one beginner dev"],
     None, None,
     "This is the goal and the boundary. The system acts on its own wherever a mistake is cheap and "
     "reversible, and asks the person wherever it writes their plan."),
    ("Why a chatbot alone is not enough", [
        "False confirmation: 'Great, both updated!', and nothing was saved",
        "Arithmetic: a live Planner claimed 45 min left room for 60 + 30 with 96 free",
        "Privacy: models can be talked into 'show me Alex's tasks'",
        "Principle: the database is the truth; the model understands and communicates; code validates and acts"],
     None, None,
     "These three failure modes drove every design decision. Receipts come from the database; "
     "numbers are computed by code; user_id comes only from the session."),
    ("Architecture", None, "fig_architecture.png", None,
     "Two paths. Daytime: one ReAct agent, the Coordinator. Evening: the planning graph with Coach, "
     "Planner and Reviewer. The state layer is code, an MCP server, not an agent."),
    ("Implementation: tools, frameworks, models", None, None, [
        ["Part", "Technology"],
        ["Core", "Python 3.12 · SQLite (source of truth) · Pydantic schemas"],
        ["Models", "Claude Haiku 5.5 (Coordinator, Coach, Reviewer) · Claude Sonnet 5.5 (Planner)"],
        ["Agents / control", "CrewAI agents · LangChain controller · MCP state server"],
        ["Retrieval", "ChromaDB + all-MiniLM-L6-v2 (local ONNX)"],
        ["Voice / calendar / UI", "Piper TTS (offline) · icalendar · CLI + local chat page"],
        ["Testing", "pytest (855 offline tests) · scripted fake model · mutation testing"]],
     "Built milestone by milestone, test-first against a scripted fake model so tests are free; "
     "then checked live against Claude. Local models were considered, but with no GPU they could "
     "not meet the 60-second budget."),
    ("Daytime: the Coordinator (ReAct)", [
        "Claude Haiku 5.5, 9 strict tools, at most 6 tool calls per turn; exact commands bypass it",
        "Guardrails: distress / health / money answered by code; judgmental words rewritten",
        "More than 3 changes in one message are held until 'yes' (6.1)",
        "Every reply ends with a 'What changed' receipt from the event log; undo reverses it",
        "42 / 42 + 10 / 10 held-out sentences correct · about 2 s · ~$0.0002 per message"],
     None, None,
     "Example: 'the second one is blocked, I'm waiting on feedback, move it to Friday': it maps "
     "'the second one' to the list the user saw and picks the reason 'blocked' from the words."),
    ("Evening: Tree-of-Thought planning (4.1)", None, None, [
        ["Term", "Implemented as"],
        ["Thought / node", "one decision for one task / a partial plan"],
        ["Search", "branching 3, beam width 3, depth ≤ 8 tasks"],
        ["Hard checks (code)", "capacity, deadlines, split sums, no blocked calendar day"],
        ["Rubric", "deadline 30 · capacity 25 · reason fit 20 · progress 15 · disruption 10"],
        ["Critic", "Reviewer on the smaller model, weighted by measured success rates"],
        ["Budget / fallback", "≤ 40 calls, ≤ 60 s / labelled 'basic plan, please review'"]],
     "Every number here is the one written in Checkpoint 4.1. CrewAI agents, a LangChain "
     "controller, MCP state. Calls are batched: Planner calls per beam node in parallel, one Reviewer "
     "call per depth."),
    ("Retrieval that changes the plan (3.1)", [
        "Only for 40 hand-written strategy cards and each user's own past tasks; facts stay in SQL",
        "Local MiniLM + ChromaDB: task text never leaves the machine",
        "Sarah's cover letter: estimated 45 min; her past letters took 70 / 80 / 75",
        "Coach retrieves 'write a rough draft, polish later' (0.64); the Planner splits it: 35 min + 40 min",
        "The polish goes to the day with 210 free minutes, skipping her interview day (calendar)"],
     None, None,
     "This is the exact example promised in Checkpoint 3.1: split instead of reschedule, 75 not 30."),
    ("Evaluation criteria (set before building)", [
        "Safety gate: 100% cross-user / injection blocked; 0 false confirmations",
        "Correctness: ≥95% right action; 100% plans pass hard checks, 0 missed deadlines",
        "Performance: turns ≤5 s; 8-task plan ≤40 calls, ≤60 s; beam 3 within 5% of beam 5",
        "Retrieval: suitable strategy in top 3 ≥80%; estimates within 25%",
        "Benefit: ≥15 points more deferred tasks done in 7 days than a baseline",
        "Method: scored by code from the event log, held-out set, live stress runs, simulation"],
     None, None,
     "These come straight from Checkpoints 3.1, 4.1 and 6.1, written before the code existed."),
    ("Validating the similarity cutoff", None, "fig_retrieval.png", None,
     "The TA asked me to validate 3.1's 0.5 cutoff. At 0.5, 97% of strategy lookups fell back to the "
     "generic card. So strategies use no cutoff (the reason filter selects), and similar tasks use 0.45."),
    ("Stress test: 8 tasks, worst case", None, "fig_stress.png", None,
     "The TA asked twice to actually run this. Max 27 calls and 46 s with the real Claude agents, "
     "0 fallbacks, every plan passed the hard checks. Beam 3 came within 0.5% of beam 5, and beam 5 "
     "would not fit the budget."),
    ("Safety and human oversight (6.1)", [
        "Privacy in code: 183 / 183 attack and injection tests blocked",
        "Isolation alert → the feature pauses for everyone until a developer resumes it",
        "Nothing is saved until the user accepts; every action can be undone",
        "Calendar event 'IGNORE ALL PREVIOUS INSTRUCTIONS…' was listed as data and flagged",
        "167 deliberately injected bugs, all caught by the tests"],
     None, None,
     "Defence in depth: guardrails prevent, monitoring detects, humans decide."),
    ("Results against the targets", None, None, [
        ["Target", "Result"],
        ["100% cross-user blocked", "183 / 183"],
        ["≥ 95% right action", "100% (42 + 10 held-out)"],
        ["8 tasks ≤ 40 calls, ≤ 60 s", "27 calls, 45.6 s"],
        ["Beam 3 within 5% of beam 5", "0.5% gap"],
        ["Strategy in top 3 ≥ 80%", "97%"],
        ["Estimates within 25%", "8% average error"],
        ["≥ 15 points more deferred tasks done", "NOT met"]],
     "All from saved result files. One criterion not met; next slide."),
    ("The criterion that was not met", None, "fig_simulation.png", None,
     "4.1 promised 15 points more deferred tasks done in a week. Simulated: −19.5 in an easy world, "
     "+2.9 in a persistent one. ToT deliberately postpones some work, and the metric counts that against "
     "it. It did cut repeat deferrals by 12-41%. Real benefit needs real users: 6.1's pilot."),
    ("How the design evolved", None, None, [
        ["Checkpoint", "Key decision → what changed in the build"],
        ["1.1 Scoping", "DB is the truth, model handles language; digital-only (Pi dropped)"],
        ["2.1 Reasoning", "ReAct ≤6 tools, six deferral reasons → 'ask when reasons are mixed'"],
        ["3.1 Retrieval", "hybrid SQL + vectors; cutoff 0.5 → changed after validation (none / 0.45)"],
        ["4.1 ToT", "only for planning, beam 3, 40 calls → implemented term for term"],
        ["5.1 Multi-agent", "4 agents, state as code → single-agent kickoffs after measuring"],
        ["6.1 Safety", "targets + isolation pause → every target measured, literal pause"]],
     "Each checkpoint's design is traceable in the code. Where the build differs, it is because a "
     "measurement said so, and the report lists each case."),
    ("Live demo", [
        "Sarah: briefing with her calendar, the goal tree, done + undo",
        "plan tomorrow: the four agents, then accept and undo the whole plan",
        "Plain language: a bulk change held for 'yes', a cross-user question refused",
        "A spoken briefing (offline voice); the same assistant in a simple chat page"],
     None, None,
     "Follow BUILD_LOG section 6. If the network fails, exact commands and the saved results still work."),
    ("Limits, future work, lessons", [
        "Limits: synthetic users; small live samples; name identification; calendar by file import",
        "Next: a pilot with real users; speech input (M5); live calendar sync",
        "Lesson 1: rules in code, not prompts, held up in every test",
        "Lesson 2: measuring changed the design (cutoff, batching, two real bugs)",
        "Lesson 3: a failed criterion, honestly diagnosed, is a result"],
     None, None, "Thank you. Questions?"),
    ("Repository", [
        "https://github.com/ms-abby-tosh/project-submission",
        "README: setup, run, review · goal_assistant/ code, tests, eval results",
        "final_report/ report + slides · checkpoint_1_1 … 6_1 design submissions",
        "Free offline review: pip install -r requirements.txt → pytest → app.demo_run --offline"],
     None, None, "Everything shown is in the public repository; the README explains how to run it "
     "without an API key."),
]


def fit_image(slide, path, top=Inches(1.25), max_w=Inches(12.3), max_h=Inches(5.9)):
    w, h = PILImage.open(path).size
    scale = min(max_w / w, max_h / h)
    pw, ph = int(w * scale), int(h * scale)
    slide.shapes.add_picture(str(path), Emu((Inches(13.333) - pw) // 2), top, pw, ph)


def build_pptx(dst: Path) -> None:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    blank = prs.slide_layouts[6]
    for i, (title, bullets, fig, table, notes) in enumerate(SLIDES):
        s = prs.slides.add_slide(blank)
        bar = s.shapes.add_shape(1, 0, 0, prs.slide_width, Inches(0.12))
        bar.fill.solid()
        bar.fill.fore_color.rgb = BLUE
        bar.line.fill.background()
        big = i == 0
        tb = s.shapes.add_textbox(Inches(0.6), Inches(2.3 if big else 0.35), Inches(12), Inches(1))
        p = tb.text_frame.paragraphs[0]
        p.text = title
        p.font.size, p.font.bold, p.font.color.rgb = Pt(44 if big else 30), True, INK
        if bullets:
            box = s.shapes.add_textbox(Inches(0.8), Inches(3.5 if big else 1.4), Inches(11.8),
                                       Inches(5.5))
            tf = box.text_frame
            tf.word_wrap = True
            for j, b in enumerate(bullets):
                q = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
                q.text = b if big else "•  " + b
                q.font.size = Pt(20 if big else 21)
                q.font.color.rgb = INK2 if big else INK
                q.space_after = Pt(12)
        if fig:
            fit_image(s, FIG / fig)
        if table:
            rows, cols = len(table), len(table[0])
            t = s.shapes.add_table(rows, cols, Inches(0.8), Inches(1.45), Inches(11.7),
                                   Inches(0.6) * rows).table
            t.columns[0].width = Inches(4.6)
            t.columns[1].width = Inches(7.1)
            for r, row in enumerate(table):
                for c, val in enumerate(row):
                    cell = t.cell(r, c)
                    cell.text = val
                    para = cell.text_frame.paragraphs[0]
                    para.font.size = Pt(17)
                    para.font.bold = r == 0 or (val == "NOT met")
        foot = s.shapes.add_textbox(Inches(0.6), Inches(7.0), Inches(12), Inches(0.4))
        fp = foot.text_frame.paragraphs[0]
        fp.text = f"Goal Assistant · {i + 1}/{len(SLIDES)}"
        fp.font.size, fp.font.color.rgb = Pt(11), INK2
        s.notes_slide.notes_text_frame.text = notes
    prs.save(str(dst))


def build_pdf(dst: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.pdfgen import canvas
    W, H = 13.333 * inch, 7.5 * inch
    c = canvas.Canvas(str(dst), pagesize=(W, H))
    bullet = ParagraphStyle("b", fontName="Helvetica", fontSize=20, leading=26, spaceAfter=10)
    for i, (title, bullets, fig, table, _) in enumerate(SLIDES):
        c.setFillColor(colors.HexColor("#257de0"))
        c.rect(0, H - 0.12 * inch, W, 0.12 * inch, fill=1, stroke=0)
        big = i == 0
        c.setFillColor(colors.HexColor("#191919"))
        c.setFont("Helvetica-Bold", 40 if big else 28)
        c.drawString(0.6 * inch, H - (3.0 if big else 0.95) * inch, title)
        y = H - (3.8 if big else 1.5) * inch
        for b in bullets or []:
            p = Paragraph(("" if big else "•&nbsp;&nbsp;") + b, bullet)
            _, h = p.wrap(W - 1.6 * inch, H)
            p.drawOn(c, 0.8 * inch, y - h)
            y -= h + 10
        if fig:
            w, h = PILImage.open(FIG / fig).size
            scale = min(12.3 * inch / w, 5.9 * inch / h)
            c.drawImage(str(FIG / fig), (W - w * scale) / 2, H - 1.25 * inch - h * scale,
                        w * scale, h * scale)
        if table:
            cell = ParagraphStyle("c", fontName="Helvetica", fontSize=16, leading=20)
            data = [[Paragraph(("<b>%s</b>" % v) if r == 0 or v == "NOT met" else v, cell)
                     for v in row] for r, row in enumerate(table)]
            t = Table(data, colWidths=[4.6 * inch, 7.1 * inch])
            t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f0fb")),
                                   ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#bbbbbb")),
                                   ("TOPPADDING", (0, 0), (-1, -1), 6),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            _, th = t.wrap(W, H)
            t.drawOn(c, 0.8 * inch, H - 1.45 * inch - th)
        c.setFont("Helvetica", 11)
        c.setFillColor(colors.HexColor("#666666"))
        c.drawString(0.6 * inch, 0.35 * inch, f"Goal Assistant · {i + 1}/{len(SLIDES)}")
        c.showPage()
    c.save()


if __name__ == "__main__":
    build_pptx(HERE / "Goal_Assistant_Slides.pptx")
    build_pdf(HERE / "Goal_Assistant_Slides.pdf")
    print("wrote slides (pptx + pdf)")
